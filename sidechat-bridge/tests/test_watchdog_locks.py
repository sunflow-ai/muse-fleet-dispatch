"""Tests for the locked watermark saves in fixed verify-relay.py /
verify-replies.py (F8).

The old save_watch/save_json wrote through a SHARED tmp path with no
lock, so two overlapping watchdog runs could interleave writes and
corrupt relay-watch.json / reply-watch.json (load then crashes the run).
The fix serializes tmp-write + rename under a per-file lock.

All state paths are monkeypatched to tmp_path: live state is NEVER
touched (the modules compute STATE_DIR from __file__ by default).
"""
import importlib.util
import json
import os
from concurrent.futures import ThreadPoolExecutor

FLOW_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load(name, filename):
    path = os.path.join(FLOW_DIR, filename)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_verify_relay_save_watch_roundtrip_and_lock(tmp_path, monkeypatch):
    vr = _load("vr_fix", "verify-relay.py")
    monkeypatch.setattr(vr, "STATE_DIR", str(tmp_path))
    monkeypatch.setattr(vr, "WATCH_FILE",
                        os.path.join(str(tmp_path), "relay-watch.json"))
    watch = {"agent-alpha": {"last_user_seq": 123}}
    vr.save_watch(watch)
    assert vr.load_watch() == watch
    assert os.path.exists(os.path.join(str(tmp_path), "relay-watch.json.lock"))


def test_verify_relay_concurrent_saves_never_corrupt(tmp_path, monkeypatch):
    vr = _load("vr_fix2", "verify-relay.py")
    monkeypatch.setattr(vr, "STATE_DIR", str(tmp_path))
    monkeypatch.setattr(vr, "WATCH_FILE",
                        os.path.join(str(tmp_path), "relay-watch.json"))
    variants = [{"m": {"last_user_seq": i}} for i in range(8)]

    def save_n(n):
        for _ in range(20):
            vr.save_watch(variants[n % len(variants)])

    with ThreadPoolExecutor(max_workers=8) as ex:
        list(ex.map(save_n, range(8)))
    # The file must be valid JSON holding exactly one of the variants
    # (never an interleaved mix of two writers).
    final = vr.load_watch()
    assert final in variants


def test_verify_replies_save_json_roundtrip_and_lock(tmp_path, monkeypatch):
    vre = _load("vre_fix", "verify-replies.py")
    monkeypatch.setattr(vre, "STATE_DIR", str(tmp_path))
    p = os.path.join(str(tmp_path), "reply-watch.json")
    vre.save_json(p, {"agent-beta": {"last_assistant_seq": 456}})
    assert vre.load_json(p, {}) == {"agent-beta": {"last_assistant_seq": 456}}
    assert os.path.exists(p + ".lock")


def test_verify_replies_concurrent_saves_never_corrupt(tmp_path, monkeypatch):
    vre = _load("vre_fix2", "verify-replies.py")
    monkeypatch.setattr(vre, "STATE_DIR", str(tmp_path))
    p = os.path.join(str(tmp_path), "reply-watch.json")
    variants = [{"m": {"last_assistant_seq": i}} for i in range(8)]

    def save_n(n):
        for _ in range(20):
            vre.save_json(p, variants[n % len(variants)])

    with ThreadPoolExecutor(max_workers=8) as ex:
        list(ex.map(save_n, range(8)))
    assert vre.load_json(p, {}) in variants
