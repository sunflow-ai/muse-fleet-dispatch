"""Tests for the two-watermark split in verify-relay.py (2026-11-23).

Root cause fixed: last_user_seq only advances when a user message is
verified, so an idle user channel (one machine: no side-chat user message
for ~20h, user talks via the panel) left the scan target stale while
deliveries pushed the newest seq on -- forcing an unbounded re-scan of
already-checked history every round (2026-11-22: ~24k seq gap;
2026-11-23: same gap regrown). last_scanned_seq now tracks "scanned
through" separately and advances with every completed contiguous scan.

All state paths are monkeypatched to tmp_path: live state is NEVER
touched (the module computes STATE_DIR from __file__ by default).
"""
import importlib.util
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

FLOW_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load(name):
    path = os.path.join(FLOW_DIR, "verify-relay.py")
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def vr(tmp_path, monkeypatch):
    mod = _load("vr_scanned_%s" % id(tmp_path))
    monkeypatch.setattr(mod, "STATE_DIR", str(tmp_path))
    monkeypatch.setattr(mod, "WATCH_FILE",
                        os.path.join(str(tmp_path), "relay-watch.json"))
    return mod


def test_first_mark_scanned_exempt_from_floor_check(vr):
    # No previous value: the one-time backfill is accepted whatever floor.
    r = vr.mark_scanned("agent-alpha", 349946, 335756)
    assert r["advanced"] is True
    assert r["last_scanned_seq"] == 349946
    entry = vr.load_watch()["agent-alpha"]
    assert entry["last_scanned_seq"] == 349946
    assert entry["last_scan_floor"] == 335756
    assert entry["last_scan_at"]  # ISO timestamp recorded
    assert "last_user_seq" not in entry  # untouched


def test_mark_scanned_monotonic_noop(vr):
    vr.mark_scanned("agent-alpha", 100, 50)
    r = vr.mark_scanned("agent-alpha", 90, 40)
    assert r["advanced"] is False
    assert r["last_scanned_seq"] == 100
    assert vr.load_watch()["agent-alpha"]["last_scanned_seq"] == 100


def test_mark_scanned_equal_seq_noop(vr):
    vr.mark_scanned("agent-alpha", 100, 50)
    r = vr.mark_scanned("agent-alpha", 100, 90)
    assert r["advanced"] is False
    assert r["last_scanned_seq"] == 100
    assert vr.load_watch()["agent-alpha"]["last_scanned_seq"] == 100


def test_mark_scanned_rejects_floor_above_seq(vr):
    # A scan's smallest seq cannot exceed its largest; reject (and write
    # nothing) even on the first-mark path, where the floor check is exempt.
    with pytest.raises(ValueError, match="floor 500 is above newest seq 100"):
        vr.mark_scanned("agent-alpha", 100, 500)
    assert vr.load_watch() == {}


def test_mark_scanned_refuses_hole(vr):
    vr.mark_scanned("agent-alpha", 100, 50)
    with pytest.raises(ValueError, match="unscanned hole"):
        vr.mark_scanned("agent-alpha", 200, 150)
    # File untouched by the refusal.
    assert vr.load_watch()["agent-alpha"]["last_scanned_seq"] == 100


def test_mark_scanned_allows_contiguous(vr):
    vr.mark_scanned("agent-alpha", 100, 50)
    # floor == old value: scan reached exactly the previous watermark.
    r = vr.mark_scanned("agent-alpha", 200, 100)
    assert r["advanced"] is True
    # floor < old value: scan reached below it.
    r = vr.mark_scanned("agent-alpha", 300, 150)
    assert r["advanced"] is True
    assert vr.load_watch()["agent-alpha"]["last_scanned_seq"] == 300


def test_mark_scanned_preserves_user_watermark_and_others(vr):
    vr.save_watch({
        "agent-alpha": {"last_user_seq": 335756, "last_scanned_seq": 100},
        "agent-gamma": {"last_user_seq": 349685, "last_scanned_seq": 200},
    })
    vr.mark_scanned("agent-alpha", 349946, 100)
    watch = vr.load_watch()
    assert watch["agent-alpha"]["last_user_seq"] == 335756
    assert watch["agent-alpha"]["last_scanned_seq"] == 349946
    assert watch["agent-gamma"] == {"last_user_seq": 349685,
                                "last_scanned_seq": 200}


def test_input_run_preserves_scanned_fields(vr, tmp_path, monkeypatch):
    """End-to-end main() with a stubbed DOM fetch: verifying a user
    message must advance last_user_seq WITHOUT clobbering
    last_scanned_seq (the old code rewrote the whole entry dict)."""
    vr.save_watch({"agent-alpha": {"last_user_seq": 335756,
                               "last_scanned_seq": 349946}})
    now_ms = int(time.time() * 1000)
    inp = {"agent-alpha": [{"seq": 349947, "text": "hello",
                        "ts": now_ms - 300_000}]}
    input_path = os.path.join(str(tmp_path), "in.json")
    with open(input_path, "w", encoding="utf-8") as f:
        json.dump(inp, f)
    monkeypatch.setattr(
        vr, "fetch_histories",
        lambda machines: {"agent-alpha": [{"role": "user", "text": "你：hello"}]})
    monkeypatch.setattr(sys, "argv",
                        ["verify-relay.py", "--input", input_path])
    assert vr.main() == 0
    entry = vr.load_watch()["agent-alpha"]
    assert entry["last_user_seq"] == 349947
    assert entry["last_scanned_seq"] == 349946


def test_cli_mark_scanned_requires_floor(vr, monkeypatch):
    monkeypatch.setattr(sys, "argv",
                        ["verify-relay.py", "--mark-scanned", "agent-alpha", "100"])
    with pytest.raises(SystemExit):
        vr.main()


def test_cli_input_and_mark_scanned_mutually_exclusive(vr, monkeypatch):
    # Giving both used to silently ignore --input (mark branch wins).
    monkeypatch.setattr(sys, "argv",
                        ["verify-relay.py", "--input", "x.json",
                         "--mark-scanned", "agent-alpha", "100",
                         "--floor", "1"])
    with pytest.raises(SystemExit):
        vr.main()


def test_cli_mark_scanned_non_integer_seq(vr, monkeypatch, capsys):
    # A non-integer SEQ used to raise an uncaught traceback (exit 1).
    monkeypatch.setattr(sys, "argv",
                        ["verify-relay.py", "--mark-scanned", "agent-alpha", "abc",
                         "--floor", "1"])
    assert vr.main() == 2
    assert "integer" in capsys.readouterr().out


def test_concurrent_input_runs_preserve_scanned(vr, tmp_path, monkeypatch):
    """Two overlapping --input runs (cron timeout > cadence makes this
    real): the user watermark must end at the max of the two runs and
    last_scanned_seq must survive untouched by both. main() takes an
    explicit argv so the two threads do not share sys.argv."""
    vr.save_watch({"agent-alpha": {"last_user_seq": 100,
                               "last_scanned_seq": 999}})
    now_ms = int(time.time() * 1000)
    paths = []
    for name, seq, text in (("a", 150, "aaa"), ("b", 180, "bbb")):
        p = os.path.join(str(tmp_path), "in_%s.json" % name)
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"agent-alpha": [{"seq": seq, "text": text,
                                    "ts": now_ms - 300_000}]}, f)
        paths.append(p)
    monkeypatch.setattr(
        vr, "fetch_histories",
        lambda machines: {"agent-alpha": [{"role": "user", "text": "你：aaa"},
                                      {"role": "user", "text": "你：bbb"}]})
    with ThreadPoolExecutor(max_workers=2) as ex:
        results = list(ex.map(
            lambda p: vr.main(["--input", p]), paths))
    assert results == [0, 0]
    entry = vr.load_watch()["agent-alpha"]
    assert entry["last_user_seq"] == 180
    assert entry["last_scanned_seq"] == 999


def test_concurrent_mark_and_merge_lose_nothing(vr):
    """Lost-update regression: with save_watch() alone, two overlapping
    runs (one marking scanned, one merging verified user marks) could
    each load the pre-update file and the second save would drop the
    first run's advance. locked_watch() makes load+modify+save atomic,
    so both advances must survive."""
    vr.save_watch({"agent-alpha": {"last_user_seq": 0, "last_scanned_seq": 0}})

    def mark_many():
        for i in range(20):
            vr.mark_scanned("agent-alpha", 1000 + i, 0)

    def merge_many():
        for i in range(20):
            with vr.locked_watch() as w:
                e = w.get("agent-alpha", {})
                e["last_user_seq"] = max(e.get("last_user_seq", 0), 500 + i)
                w["agent-alpha"] = e

    with ThreadPoolExecutor(max_workers=2) as ex:
        list(ex.map(lambda f: f(), [mark_many, merge_many]))
    entry = vr.load_watch()["agent-alpha"]
    assert entry["last_scanned_seq"] == 1019
    assert entry["last_user_seq"] == 519
