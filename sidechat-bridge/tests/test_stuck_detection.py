"""Tests for the time-based stuck detection in fixed reconcile.py (F1/F4).

Reproduces the 2026-11-16 agent-alpha false positives: generating for 6+
rounds with a CHANGING version (live long generation) must NOT be stuck;
a FROZEN version while generating IS stuck. All ssh is monkeypatched;
all cursors live in a tmp_path sandbox (common.STATE_DIR patched).
"""
import json

import common
import pytest
import reconcile

T0 = 1794837000.0  # fixed epoch for deterministic "now"


def _cursor(monkeypatch, tmp_path, machine="agent-alpha", **fields):
    monkeypatch.setattr(common, "STATE_DIR", str(tmp_path))
    cur = common.default_cursor()
    cur.update(fields)
    with common.locked_cursor(machine) as c:
        c.update(cur)
    return cur


def _check_response(machine, generating, version, msgs, changed=True):
    return {machine: {"success": True, "generating": generating,
                      "version": version, "changed": changed,
                      "messages": msgs}}


def _run_check(monkeypatch, tmp_path, response, now, machine=None, capsys=None):
    """Run cmd_check with a fake run_on_252 returning `response`."""
    monkeypatch.setattr(common, "STATE_DIR", str(tmp_path))

    def fake_run(script, timeout=120):
        return True, json.dumps(response), "", ""

    monkeypatch.setattr(common, "run_on_252", fake_run)
    if capsys is not None:
        rc = reconcile.cmd_check(machine=machine, now=now)
        out = json.loads(capsys.readouterr().out)
        return rc, out
    import io
    import contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = reconcile.cmd_check(machine=machine, now=now)
    return rc, json.loads(buf.getvalue())


# --- pure bookkeeping ---

def test_long_generation_with_changing_version_never_stuck():
    """One machine, 2026-11-16 21:33/21:47 repro: 8 rounds generating, version
    changes every round (tokens streaming) -> never stuck. The OLD code
    flagged stuck at round 6; both real incidents delivered 30s later."""
    cur = common.default_cursor()
    for r in range(8):
        stuck, reason, stalled, elapsed = reconcile.update_generating_bookkeeping(
            cur, True, "v%d" % r, T0 + 30 * r)
        assert stuck is False, "round %d wrongly stuck" % r
        assert reason is None
    assert cur["generating_rounds"] == 8  # rounds still counted, just not decisive


def test_frozen_version_while_generating_is_stuck():
    cur = common.default_cursor()
    stuck_at = None
    for r in range(10):
        stuck, reason, stalled, _ = reconcile.update_generating_bookkeeping(
            cur, True, "same-version", T0 + 30 * r)
        if stuck and stuck_at is None:
            stuck_at = r
            assert reason == "stalled"
            assert stalled >= reconcile.STALL_SECS
    # version froze at t=0; STALL_SECS=180 -> stuck at the t=180 round (r=6)
    assert stuck_at == 6


def test_version_resuming_clears_stall():
    cur = common.default_cursor()
    for r in range(5):
        stuck, _, _, _ = reconcile.update_generating_bookkeeping(
            cur, True, "frozen", T0 + 30 * r)
        assert not stuck
    # version moves again at t=150: stall clock resets, no stuck
    stuck, _, stalled, _ = reconcile.update_generating_bookkeeping(
        cur, True, "moved", T0 + 150)
    assert not stuck
    assert stalled == 0.0
    # ...and it takes another full STALL_SECS of frozen version to stick
    stuck, _, _, _ = reconcile.update_generating_bookkeeping(
        cur, True, "moved", T0 + 150 + 150)
    assert not stuck


def test_absolute_cap_catches_endless_dribbling_generation():
    """Version keeps changing (tokens flowing) but the generation never
    ends: the absolute cap still reports stuck after 20 minutes."""
    cur = common.default_cursor()
    stuck_at = None
    for r in range(50):
        stuck, reason, _, elapsed = reconcile.update_generating_bookkeeping(
            cur, True, "v%d" % r, T0 + 30 * r)
        if stuck and stuck_at is None:
            stuck_at = r
            assert reason == "absolute"
            assert elapsed >= reconcile.STUCK_ABSOLUTE_SECS
    assert stuck_at == 40  # 40 * 30s = 1200s


def test_generating_false_resets_bookkeeping():
    cur = common.default_cursor()
    reconcile.update_generating_bookkeeping(cur, True, "v1", T0)
    reconcile.update_generating_bookkeeping(cur, True, "v1", T0 + 30)
    assert cur["generating_rounds"] == 2
    stuck, _, _, _ = reconcile.update_generating_bookkeeping(cur, False, "v2", T0 + 60)
    assert not stuck
    assert cur["generating_rounds"] == 0
    assert cur["generating_since"] is None
    assert cur["last_gen_version"] is None
    assert cur["gen_version_since"] is None
    assert cur["last_seen_generating"] is False


def test_old_cursor_without_new_fields_is_tolerated():
    """Cursors written by the old code lack generating_since etc.; the
    new code must not KeyError on them."""
    cur = {"version": "v0", "last_msg_id": "m0", "generating_rounds": 3}
    stuck, _, _, _ = reconcile.update_generating_bookkeeping(cur, True, "v1", T0)
    assert not stuck
    assert cur["generating_since"] == T0
    assert cur["gen_version_since"] == T0


# --- cmd_check integration (fake ssh) ---

def test_check_long_generation_no_stuck_then_delivers(monkeypatch, tmp_path):
    """End-to-end repro through cmd_check: 7 generating rounds
    with changing versions -> no stuck; round 8 generating=false with a
    new reply -> delivered with batch_id."""
    _cursor(monkeypatch, tmp_path, last_msg_id="assistant-msg-old",
            version="v-old")
    msgs_gen = [{"id": "assistant-msg-old", "role": "assistant", "text": "old"},
                {"id": "u-sc-1", "role": "user", "text": "hello"},
                {"id": "s-sc-1", "role": "assistant", "text": "partial..."}]
    for r in range(7):
        rc, out = _run_check(
            monkeypatch, tmp_path,
            _check_response("agent-alpha", True, "gen-v%d" % r, msgs_gen),
            T0 + 30 * r, machine="agent-alpha")
        assert rc == 0
        assert out["stuck"] == [], "round %d wrongly stuck" % r
        assert out["machines"]["agent-alpha"]["generating_rounds"] == r + 1
    msgs_done = [{"id": "assistant-msg-old", "role": "assistant", "text": "old"},
                 {"id": "u-sc-1", "role": "user", "text": "hello"},
                 {"id": "assistant-msg-new", "role": "assistant", "text": "done reply"}]
    rc, out = _run_check(
        monkeypatch, tmp_path,
        _check_response("agent-alpha", False, "done-v", msgs_done),
        T0 + 30 * 7, machine="agent-alpha")
    assert rc == 0
    assert out["stuck"] == []
    e = out["machines"]["agent-alpha"]
    assert [m["id"] for m in e["new_messages"]] == ["assistant-msg-new"]
    assert e["batch_id"] == "assistant-msg-new"
    assert e["generating_rounds"] == 0


def test_check_frozen_version_reports_stuck(monkeypatch, tmp_path):
    _cursor(monkeypatch, tmp_path, last_msg_id="assistant-msg-old",
            version="v-old")
    msgs = [{"id": "assistant-msg-old", "role": "assistant", "text": "old"}]
    stuck_round = None
    for r in range(8):
        rc, out = _run_check(
            monkeypatch, tmp_path,
            _check_response("agent-alpha", True, "frozen-v", msgs),
            T0 + 30 * r, machine="agent-alpha")
        assert rc == 0
        if out["stuck"] and stuck_round is None:
            stuck_round = r
            assert out["machines"]["agent-alpha"]["stuck_reason"] == "stalled"
    assert stuck_round == 6


def test_check_machine_option_filters_requests(monkeypatch, tmp_path):
    """--machine polls only that machine (F4): the remote script must
    contain exactly one REQUESTS entry."""
    monkeypatch.setattr(common, "STATE_DIR", str(tmp_path))
    seen = {}

    def fake_run(script, timeout=120):
        seen["script"] = script
        return True, json.dumps({"agent-alpha": {"success": True,
                                              "generating": False,
                                              "version": "v",
                                              "changed": False,
                                              "messages": []}}), "", ""

    monkeypatch.setattr(common, "run_on_252", fake_run)
    import io, contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = reconcile.cmd_check(machine="agent-alpha", now=T0)
    assert rc == 0
    out = json.loads(buf.getvalue())
    assert list(out["machines"]) == ["agent-alpha"]
    # REQUESTS (the actual fetch list) has exactly one entry; BASES still
    # lists every machine's daemon, which is fine.
    req_line = [ln for ln in seen["script"].split("\n")
                if ln.strip().startswith("REQUESTS =")][0]
    assert req_line.count("machine_id") == 1
    assert "agent-alpha" in req_line
    assert "agent-beta" not in req_line
    assert "agent-gamma" not in req_line
    # and the default path still polls all five
    with pytest.raises(ValueError):
        reconcile.cmd_check(machine="no-such-machine", now=T0)


def test_check_per_machine_error_isolated(monkeypatch, tmp_path):
    """One machine's fetch failing must not take down the others (F4)."""
    _cursor(monkeypatch, tmp_path, machine="agent-beta",
            last_msg_id="assistant-msg-old", version="v-old")
    resp = {
        "agent-beta": {"success": True, "generating": False, "version": "v2",
                    "changed": True,
                    "messages": [{"id": "assistant-msg-old", "role": "assistant",
                                  "text": "old"},
                                 {"id": "assistant-msg-new", "role": "assistant",
                                  "text": "new"}]},
        "agent-gamma": {"success": False, "error": "HTTP 502"},
        "agent-delta": {"success": False, "error": "timed out"},
        "agent-epsilon": {"success": True, "generating": False,
                          "version": "v", "changed": False, "messages": []},
        "agent-alpha": {"success": True, "generating": False,
                     "version": "v", "changed": False, "messages": []},
    }
    rc, out = _run_check(monkeypatch, tmp_path, resp, T0)
    assert rc == 0
    assert out["machines"]["agent-gamma"]["error"] == "HTTP 502"
    assert out["machines"]["agent-delta"]["error"] == "timed out"
    assert [m["id"] for m in out["machines"]["agent-beta"]["new_messages"]] == [
        "assistant-msg-new"]
    assert out["machines"]["agent-beta"]["batch_id"] == "assistant-msg-new"


def test_remote_script_fetches_in_parallel():
    """The on-252 script must use a thread pool (F4), not a sequential
    loop: worst case ~15s instead of 5x15s=75s past the hook's 60s kill."""
    assert "ThreadPoolExecutor" in reconcile.ON_252_SCRIPT
    assert "ex.map(" in reconcile.ON_252_SCRIPT
    assert "timeout=15" in reconcile.ON_252_SCRIPT
    # no sequential per-machine loop remains
    assert "for req in REQUESTS:" not in reconcile.ON_252_SCRIPT
    # fetch() keeps the (machine, since_version, limit) signature the live
    # test_daemon_routing test relies on when it execs this script.
    assert "def fetch(machine, since_version, limit):" in reconcile.ON_252_SCRIPT


def test_gap_path_sets_batch_id(monkeypatch, tmp_path):
    """Cursor rotated out of the window: gap_possible batch still gets a
    batch_id (the last of the tail)."""
    _cursor(monkeypatch, tmp_path, last_msg_id="assistant-msg-gone",
            version="v-old")
    msgs = [{"id": "assistant-msg-a", "role": "assistant", "text": "a"},
            {"id": "assistant-msg-b", "role": "assistant", "text": "b"}]
    rc, out = _run_check(
        monkeypatch, tmp_path,
        _check_response("agent-alpha", False, "v2", msgs), T0, machine="agent-alpha")
    assert rc == 0
    e = out["machines"]["agent-alpha"]
    assert e["gap_possible"] is True
    assert e["batch_id"] == "assistant-msg-b"
