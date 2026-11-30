"""Tests for ctl.py click verification + send fallback (Fix 2).

All daemon/history/send layers are mocked — NEVER a live click, NEVER a real
ssh call. cmd_click is driven via argparse.Namespace; its stdout JSON is
captured with capsys. The real verify-relay.normalize() is used (imported
by ctl), so the matching logic under test is the production one.
"""
import argparse
import json

import ctl

TEXT = "检查待完成工作"


def _click_args(text=TEXT, wait=0):
    return argparse.Namespace(machine="agent-alpha", text=text,
                              client_msg_id=None, wait=wait)


def _click_ok(last0="msg-before"):
    return {"status": "ok", "http": 200,
            "result": {"success": True, "clicked": TEXT, "machine_id": "agent-alpha"},
            "client_msg_id": "sc-test", "reply": None, "version": None,
            "last_msg_id": None, "last0": last0}


def _shrink_poll(monkeypatch):
    # Real poll logic, tiny window (no-bubble cases must not wait 15s).
    monkeypatch.setattr(ctl, "VERIFY_TIMEOUT_SEC", 0.05)
    monkeypatch.setattr(ctl, "VERIFY_INTERVAL_SEC", 0.01)


def _emitted(capsys):
    return json.loads(capsys.readouterr().out.strip())


def _must_not_run(name):
    def _raise(*a, **k):
        raise AssertionError("%s must not run" % name)
    return _raise


def test_click_verified_no_fallback(monkeypatch, capsys):
    monkeypatch.setattr(ctl, "run_script", lambda *a, **k: _click_ok())
    # DOM bubble with prefix + emoji chrome: normalize must still match.
    monkeypatch.setattr(ctl, "fetch_history", lambda m: [
        {"id": "msg-before", "role": "assistant", "text": "old reply"},
        {"id": "user-uuid-1", "role": "user", "text": "你：检查待完成工作👍"},
    ])
    calls = []
    monkeypatch.setattr(ctl, "send_fallback",
                        lambda *a, **k: calls.append(1) or {"status": "failed"})
    _shrink_poll(monkeypatch)
    ctl.cmd_click(_click_args())
    out = _emitted(capsys)
    assert out["status"] == "ok"
    assert "fallback" not in out
    assert "last0" not in out  # internal anchor, not part of the output shape
    assert calls == []  # no fallback when the bubble appears


def test_click_no_bubble_send_fallback_delivers(monkeypatch, capsys):
    monkeypatch.setattr(ctl, "run_script", lambda *a, **k: _click_ok())
    monkeypatch.setattr(ctl, "fetch_history", lambda m: [
        {"id": "msg-before", "role": "assistant", "text": "old reply"},
    ])
    sent = []

    def fake_send(machine, text, timeout=None):
        sent.append((machine, text))
        return {"status": "delivered", "full_text": "reply", "version": "v2",
                "last_msg_id": "assistant-msg-2"}

    monkeypatch.setattr(ctl, "send_fallback", fake_send)
    _shrink_poll(monkeypatch)
    ctl.cmd_click(_click_args())
    out = _emitted(capsys)
    assert out["status"] == "ok"
    assert out["fallback"] == "send"
    assert sent == [("agent-alpha", TEXT)]  # fallback sends the button text


def test_click_no_bubble_send_fallback_fails(monkeypatch, capsys):
    monkeypatch.setattr(ctl, "run_script", lambda *a, **k: _click_ok())
    monkeypatch.setattr(ctl, "fetch_history", lambda m: [
        {"id": "msg-before", "role": "assistant", "text": "old reply"},
    ])
    monkeypatch.setattr(ctl, "send_fallback",
                        lambda *a, **k: {"status": "failed", "error": "boom"})
    _shrink_poll(monkeypatch)
    ctl.cmd_click(_click_args())
    out = _emitted(capsys)
    assert out["status"] == "failed"
    assert out["fallback"] == "send-failed"
    assert "boom" in out["error"]


def test_click_daemon_404_failed(monkeypatch, capsys):
    def fake_run(*a, **k):
        return {"status": "failed", "http": 404,
                "result": {"error": "未找到按钮: " + TEXT},
                "client_msg_id": "sc-test", "reply": None, "version": None,
                "last_msg_id": None, "last0": "msg-before"}

    monkeypatch.setattr(ctl, "run_script", fake_run)
    monkeypatch.setattr(ctl, "fetch_history", _must_not_run("poll"))
    monkeypatch.setattr(ctl, "send_fallback", _must_not_run("fallback"))
    ctl.cmd_click(_click_args())
    out = _emitted(capsys)
    assert out["status"] == "failed"
    assert out["http"] == 404
    assert "fallback" not in out
    assert "last0" not in out


def test_wait_still_waits_after_verified_click(monkeypatch, capsys):
    calls = []

    def fake_run(script, timeout=120, **k):
        calls.append(script)
        if len(calls) == 1:
            return _click_ok()
        return {"status": "ok",
                "reply": {"id": "assistant-msg-9", "role": "assistant",
                          "text": "done"},
                "version": "v9", "last_msg_id": "assistant-msg-9"}

    monkeypatch.setattr(ctl, "run_script", fake_run)
    monkeypatch.setattr(ctl, "fetch_history", lambda m: [
        {"id": "msg-before", "role": "assistant", "text": "old reply"},
        {"id": "user-uuid-1", "role": "user", "text": "你：检查待完成工作"},
    ])
    _shrink_poll(monkeypatch)
    ctl.cmd_click(_click_args(wait=30))
    out = _emitted(capsys)
    assert out["status"] == "ok"
    assert out["reply"]["id"] == "assistant-msg-9"
    assert out["version"] == "v9"
    assert out["last_msg_id"] == "assistant-msg-9"
    assert "fallback" not in out
    assert len(calls) == 2  # click script, then wait script


def test_synthetic_bubble_does_not_verify(monkeypatch, capsys):
    """Regression test for the 18:29 incident shape: the daemon may show a
    synthetic s-<cid> user bubble even when the web UI produced nothing.
    It must NOT count as verification."""
    monkeypatch.setattr(ctl, "run_script", lambda *a, **k: _click_ok())
    monkeypatch.setattr(ctl, "fetch_history", lambda m: [
        {"id": "msg-before", "role": "assistant", "text": "old reply"},
        {"id": "s-sc-test", "role": "user", "text": "你：检查待完成工作"},
    ])
    monkeypatch.setattr(ctl, "send_fallback",
                        lambda *a, **k: {"status": "delivered"})
    _shrink_poll(monkeypatch)
    ctl.cmd_click(_click_args())
    out = _emitted(capsys)
    assert out["status"] == "ok"
    assert out["fallback"] == "send"


def test_old_identical_bubble_does_not_verify(monkeypatch, capsys):
    """A matching user message from BEFORE the click must not verify it."""
    monkeypatch.setattr(ctl, "run_script", lambda *a, **k: _click_ok())
    monkeypatch.setattr(ctl, "fetch_history", lambda m: [
        {"id": "user-old", "role": "user", "text": "你：检查待完成工作"},
        {"id": "msg-before", "role": "assistant", "text": "old reply"},
    ])
    monkeypatch.setattr(ctl, "send_fallback",
                        lambda *a, **k: {"status": "delivered"})
    _shrink_poll(monkeypatch)
    ctl.cmd_click(_click_args())
    out = _emitted(capsys)
    assert out["fallback"] == "send"


def test_transport_failure_reported(monkeypatch, capsys):
    monkeypatch.setattr(ctl, "run_script",
                        lambda *a, **k: {"status": "failed",
                                         "error": "remote script produced no marker"})
    monkeypatch.setattr(ctl, "fetch_history", _must_not_run("poll"))
    monkeypatch.setattr(ctl, "send_fallback", _must_not_run("fallback"))
    ctl.cmd_click(_click_args())
    out = _emitted(capsys)
    assert out["status"] == "failed"
    assert "no marker" in out["error"]


def test_poll_tolerates_fetch_errors(monkeypatch):
    """Transient history-fetch failures must not crash the poll or
    false-positive; the poll keeps trying until the deadline."""
    monkeypatch.setattr(ctl, "fetch_history",
                        lambda m: (_ for _ in ()).throw(RuntimeError("ssh down")))
    assert ctl.poll_for_bubble("agent-alpha", TEXT, after_id="msg-before",
                               timeout=0.05, interval=0.01) is False
