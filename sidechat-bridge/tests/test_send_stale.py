"""Tests for the send.py stale-full_text cross-check (F5).

The daemon's done event can carry the PREVIOUS turn's reply when a turn
produces no stream content (mesee_client/client.py 30s/timeout fallbacks
grab the latest assistant message with no turn check; 2026-11-15 one machine
got an old report this way). send.py must reject a stream full_text that
is identical to the pre-prompt reply instead of reporting "delivered".
All ssh is monkeypatched; no live daemon is touched.
"""
import json

import common
import pytest
import send as send_mod

CID = "sc-test-cid-0001"
OLD_TEXT = "old report: this week we shipped three things"
NEW_TEXT = "fresh reply: here is what I found"


def _history(*msgs, generating=False, version="v1"):
    return {"success": True, "generating": generating, "version": version,
            "messages": list(msgs)}


def _user(cid=CID, text="user question"):
    return {"id": "u-" + cid, "role": "user", "text": "你：" + text,
            "client_msg_id": cid}


def _asst(mid, text):
    return {"id": mid, "role": "assistant", "text": text, "buttons": []}


def test_pre_prompt_text_found():
    h = _history(_asst("assistant-msg-old", OLD_TEXT),
                 _user(),
                 _asst("s-" + CID, "streaming..."))
    assert send_mod.find_pre_prompt_assistant_text(h, CID) == OLD_TEXT


def test_pre_prompt_text_none_without_prior_reply():
    h = _history(_user())
    assert send_mod.find_pre_prompt_assistant_text(h, CID) is None
    h2 = _history(_asst("assistant-msg-old", OLD_TEXT))
    assert send_mod.find_pre_prompt_assistant_text(h2, CID) is None


def test_pre_prompt_skips_synthetic_bubbles():
    h = _history(_asst("assistant-msg-old", OLD_TEXT),
                 {"id": "s-x", "role": "assistant", "text": "synthetic"},
                 _user())
    assert send_mod.find_pre_prompt_assistant_text(h, CID) == OLD_TEXT


def _run_main(monkeypatch, payload, argv_extra=()):
    """Run send.main() with a fake run_on_252 returning `payload`."""
    def fake_run(script, timeout=120):
        return True, json.dumps(payload), "", ""

    monkeypatch.setattr(common, "run_on_252", fake_run)
    monkeypatch.setattr("sys.argv", ["send.py", "--machine", "agent-alpha",
                                     "--text", "user question",
                                     "--client-msg-id", CID,
                                     "--timeout", "60", *argv_extra])
    import io
    import contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = send_mod.main()
    return rc, json.loads(buf.getvalue())


def test_stale_stream_full_text_rejected(monkeypatch):
    """One machine, 2026-11-15 repro: stream done with the OLD report text,
    history shows our user message but no reply after it -> status empty
    (NOT delivered), error says 发出了 so the relay still acks."""
    payload = {"outcome": "done", "error": None,
               "full_text": OLD_TEXT, "buttons": [], "images": [],
               "files": [],
               "history": _history(_asst("assistant-msg-old", OLD_TEXT),
                                   _user())}
    rc, out = _run_main(monkeypatch, payload)
    assert rc == 1
    assert out["status"] == "empty"
    assert "发出了" in out["error"]
    assert "stale" in out["error"]
    assert out["full_text"] == ""  # never hand the stale text to a caller
    assert out["reply_id"] is None


def test_fresh_stream_full_text_accepted(monkeypatch):
    """Same shape, but the stream text is genuinely new (DOM lag): the
    stream-trust branch still delivers."""
    payload = {"outcome": "done", "error": None,
               "full_text": NEW_TEXT, "buttons": [], "images": [],
               "files": [],
               "history": _history(_asst("assistant-msg-old", OLD_TEXT),
                                   _user())}
    rc, out = _run_main(monkeypatch, payload)
    assert rc == 0
    assert out["status"] == "delivered"
    assert out["full_text"] == NEW_TEXT


def test_dom_reply_still_wins_over_stale_stream(monkeypatch):
    """When history DOES have a reply after our message, the DOM verdict
    stands even if the stream's full_text happens to equal old text."""
    payload = {"outcome": "done", "error": None,
               "full_text": OLD_TEXT, "buttons": [], "images": [],
               "files": [],
               "history": _history(_asst("assistant-msg-old", OLD_TEXT),
                                   _user(),
                                   _asst("assistant-msg-new", NEW_TEXT))}
    rc, out = _run_main(monkeypatch, payload)
    assert rc == 0
    assert out["status"] == "delivered"
    assert out["full_text"] == NEW_TEXT
    assert out["reply_id"] == "assistant-msg-new"
    assert out["last_msg_id"] == "assistant-msg-new"


def test_whitespace_only_difference_still_stale(monkeypatch):
    """Normalization is whitespace-insensitive: the daemon's copy may
    differ in line breaks from the DOM's."""
    payload = {"outcome": "done", "error": None,
               "full_text": "old   report:\nthis week we shipped three things",
               "buttons": [], "images": [], "files": [],
               "history": _history(_asst("assistant-msg-old", OLD_TEXT),
                                   _user())}
    rc, out = _run_main(monkeypatch, payload)
    assert out["status"] == "empty"


def test_buttons_only_done_still_delivered(monkeypatch):
    """No text to compare (buttons-only reply): unchanged behavior --
    delivered, since staleness cannot be established by text."""
    payload = {"outcome": "done", "error": None,
               "full_text": "", "buttons": ["yes", "no"], "images": [],
               "files": [],
               "history": _history(_asst("assistant-msg-old", OLD_TEXT),
                                   _user())}
    rc, out = _run_main(monkeypatch, payload)
    assert rc == 0
    assert out["status"] == "delivered"
    assert out["buttons"] == ["yes", "no"]
