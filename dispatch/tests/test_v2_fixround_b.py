# -*- coding: utf-8 -*-
"""fixround-b gateway tests: handle_interrupt success logging (P0-1) and
accurate _post_chat failure wording (tried routes, not "all routes").

All daemon interaction is stubbed (mocked urlopen); no live browser, no
real sends, no real network.
"""
import io
import json
import logging

import pytest

from dispatch.server import live_gateway, routing


class FakeHandler:
    """Minimal BaseHTTPRequestHandler stand-in with a real byte buffer."""

    def __init__(self, headers=None, path="/live/agent-gamma/input",
                 client_address=("203.0.113.7", 54321)):
        self.headers = dict(headers or {})
        self.path = path
        self.client_address = client_address
        self.wfile = io.BytesIO()
        self.status = None
        self.sent_headers = []
        self.close_connection = False

    def send_response(self, code):
        self.status = code

    def send_header(self, k, v):
        self.sent_headers.append((k, v))

    def end_headers(self):
        pass

    def body_json(self):
        return json.loads(self.wfile.getvalue().decode("utf-8"))


class FakeJsonResp:
    def __init__(self, obj):
        self._body = json.dumps(obj).encode("utf-8")
        self.headers = {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, *a):
        return self._body

    def close(self):
        pass


class FakeDaemon:
    """Minimal stub: /api/interrupt answers, /api/chat raises chat_error."""

    def __init__(self):
        self.calls = []
        self.chat_error = None
        self.interrupt_resp = {"interrupted": True}

    def urlopen(self, req, timeout=None):
        method = req.get_method()
        url = req.full_url
        self.calls.append((method, url, timeout))
        if url.endswith("/api/interrupt") and method == "POST":
            return FakeJsonResp(self.interrupt_resp)
        if url.endswith("/api/chat") and method == "POST":
            if self.chat_error is not None:
                raise self.chat_error
            raise AssertionError("unexpected chat POST without chat_error")
        raise AssertionError(f"unexpected daemon call: {method} {url}")

    def chat_posts(self):
        return [c for c in self.calls
                if c[0] == "POST" and c[1].endswith("/api/chat")]


def _patch_daemon(monkeypatch, daemon):
    monkeypatch.setattr(live_gateway, "_urlopen", daemon.urlopen)


# --- P0-1: handle_interrupt success logging --------------------------------

def test_handle_interrupt_logs_success_with_caller_info(monkeypatch, caplog):
    daemon = FakeDaemon()
    _patch_daemon(monkeypatch, daemon)
    h = FakeHandler(headers={"User-Agent": "Mozilla/5.0 (TestBrowser)"})
    with caplog.at_level(logging.INFO, logger="live_gateway"):
        live_gateway.handle_interrupt(h, "agent-gamma")
    assert h.status == 200
    assert h.body_json() == {"ok": True, "machine_id": "agent-gamma",
                             "interrupted": True}
    lines = [r.message for r in caplog.records if "interrupt ok" in r.message]
    assert len(lines) == 1
    assert "[agent-gamma]" in lines[0]
    assert "203.0.113.7" in lines[0]
    assert "Mozilla/5.0 (TestBrowser)" in lines[0]
    assert "interrupted=True" in lines[0]
    assert "ms" in lines[0]


def test_handle_interrupt_logs_without_caller_info(monkeypatch, caplog):
    daemon = FakeDaemon()
    _patch_daemon(monkeypatch, daemon)
    h = FakeHandler(headers={})
    h.client_address = None  # handler without a peer address
    with caplog.at_level(logging.INFO, logger="live_gateway"):
        live_gateway.handle_interrupt(h, "agent-gamma")
    assert h.status == 200
    lines = [r.message for r in caplog.records if "interrupt ok" in r.message]
    assert len(lines) == 1
    assert "from=? ua=?" in lines[0]


def test_handle_interrupt_failure_still_502(monkeypatch, caplog):
    def _boom(req, timeout=None):
        raise ConnectionRefusedError("down")

    monkeypatch.setattr(live_gateway, "_urlopen", _boom)
    h = FakeHandler()
    with caplog.at_level(logging.INFO, logger="live_gateway"):
        live_gateway.handle_interrupt(h, "agent-gamma")
    assert h.status == 502
    assert h.body_json()["ok"] is False
    assert not [r for r in caplog.records if "interrupt ok" in r.message]


# --- _post_chat failure wording: tried routes, not "all routes" -----------

def test_chat_post_timeout_logs_tried_primary_only(monkeypatch, caplog):
    # 2026-11-17 09:42:03 hark: primary timed out, fallback never tried,
    # yet the log claimed "all routes". Timeout stops the retry by design;
    # the log must say so.
    daemon = FakeDaemon()
    daemon.chat_error = TimeoutError("timed out")
    _patch_daemon(monkeypatch, daemon)
    h = FakeHandler(path="/live/agent-gamma/input")
    with caplog.at_level(logging.INFO, logger="live_gateway"):
        live_gateway.handle_input(h, "agent-gamma", {"text": "hi"})
    assert h.status == 502
    assert len(daemon.chat_posts()) == 1  # timeout: no fallback retry
    errs = [r.message for r in caplog.records if r.levelname == "ERROR"]
    assert len(errs) == 1
    assert "tried: primary http://198.51.100.11:8920" in errs[0]
    assert "not attempted: fallback http://127.0.0.1:8921" in errs[0]
    assert "failed on all routes" not in errs[0]


def test_chat_post_connect_failure_logs_all_routes(monkeypatch, caplog):
    daemon = FakeDaemon()
    daemon.chat_error = ConnectionRefusedError("refused")
    _patch_daemon(monkeypatch, daemon)
    h = FakeHandler(path="/live/agent-gamma/input")
    with caplog.at_level(logging.INFO, logger="live_gateway"):
        live_gateway.handle_input(h, "agent-gamma", {"text": "hi"})
    assert h.status == 502
    assert len(daemon.chat_posts()) == 2  # primary, then fallback
    errs = [r.message for r in caplog.records if r.levelname == "ERROR"]
    assert len(errs) == 1
    assert errs[0].endswith(
        "chat POST failed on all routes "
        "(tried: primary http://198.51.100.11:8920, "
        "fallback http://127.0.0.1:8921)")


def test_post_chat_tried_param_records_attempts(monkeypatch):
    daemon = FakeDaemon()
    daemon.chat_error = TimeoutError("timed out")
    _patch_daemon(monkeypatch, daemon)
    tried = []
    resp, base = live_gateway._post_chat(
        "agent-gamma", b"{}", "tr_0123456789abcdef", tried=tried)
    assert resp is None and base is None
    assert tried == ["http://198.51.100.11:8920"]

    daemon.chat_error = ConnectionRefusedError("refused")
    tried = []
    resp, base = live_gateway._post_chat(
        "agent-gamma", b"{}", "tr_0123456789abcdef", tried=tried)
    assert resp is None and base is None
    assert tried == ["http://198.51.100.11:8920", "http://127.0.0.1:8921"]
