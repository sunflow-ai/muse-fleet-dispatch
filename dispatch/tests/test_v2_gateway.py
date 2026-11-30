# -*- coding: utf-8 -*-
"""v2 gateway tests (lane B): failover router, stream resume, bounded
timeouts, trace propagation, poll-failure signal.

All daemon interaction is stubbed (mocked urlopen / fake probe); no live
browser, no real sends, no real network.
"""
import io
import json
import re
import socket
import threading
import time
import urllib.error
import urllib.request

import pytest

from dispatch.server import live_gateway, routing, web_daemon


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

class FakeClock:
    def __init__(self, start=1000000.0):
        self.now = start

    def __call__(self):
        return self.now

    def advance(self, secs):
        self.now += secs


def make_router(tmp_path, clock=None):
    """Fresh Router with a tmp routes.json and no prober thread."""
    return routing.Router(probe=lambda base: routing.ProbeResult(True),
                          clock=clock or FakeClock(),
                          routes_path=str(tmp_path / "routes.json"),
                          auto_probe=False)


class FakeHandler:
    """Minimal BaseHTTPRequestHandler stand-in with a real byte buffer."""

    def __init__(self, headers=None, path="/live/agent-alpha/history"):
        self.headers = dict(headers or {})
        self.path = path
        self.wfile = io.BytesIO()
        self.status = None
        self.send_response_calls = []
        self.sent_headers = []
        self.close_connection = False

    def send_response(self, code):
        self.status = code
        self.send_response_calls.append(code)

    def send_header(self, k, v):
        self.sent_headers.append((k, v))

    def end_headers(self):
        pass

    def body_bytes(self):
        return self.wfile.getvalue()

    def body_json(self):
        return json.loads(self.body_bytes().decode("utf-8"))


class FakeStreamResp:
    """Streaming daemon response: yields scripted SSE lines, then EOF
    (or raises `exc` mid-iteration to simulate a broken connection)."""

    def __init__(self, lines, exc=None):
        self._lines = list(lines)
        self._exc = exc
        self.closed = False

    def __iter__(self):
        for ln in self._lines:
            yield ln
        if self._exc is not None:
            raise self._exc

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def close(self):
        self.closed = True


class FakeJsonResp:
    def __init__(self, obj, headers=None):
        self._body = json.dumps(obj).encode("utf-8")
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, *a):
        return self._body

    def close(self):
        pass


def sse_line(obj):
    return ("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode("utf-8")


# ---------------------------------------------------------------------------
# Router: route table + failover policy (frozen, v2-design.md section 2.5.1)
# ---------------------------------------------------------------------------

def test_router_defaults_to_primary(tmp_path):
    r = make_router(tmp_path)
    assert r.get_daemon_base("agent-gamma") == "http://198.51.100.11:8920"
    assert r.get_daemon_base("agent-delta") == "http://198.51.100.11:8920"
    assert r.get_daemon_base("hark") == "http://198.51.100.12:8920"
    assert r.get_daemon_base("agent-zeta") == "http://198.51.100.13:8920"
    assert r.get_daemon_base("agent-epsilon") == "http://198.51.100.13:8920"
    assert r.get_daemon_base("agent-alpha") == "http://127.0.0.1:8920"
    assert r.get_daemon_base("agent-beta") == "http://127.0.0.1:8920"
    assert r.get_daemon_base("unknown-machine") == "http://127.0.0.1:8920"
    assert r.routes_for("agent-zeta") == ("http://198.51.100.13:8920",
                                       "http://127.0.0.1:8923")
    assert r.routes_for("agent-alpha") == ("http://127.0.0.1:8920", None)


def test_router_switches_after_two_probe_failures(tmp_path):
    r = make_router(tmp_path)
    r.record_probe("agent-zeta", "primary", False)
    assert r.current_route("agent-zeta") == "primary"
    assert r.get_daemon_base("agent-zeta") == "http://198.51.100.13:8920"
    r.record_probe("agent-zeta", "primary", False)
    assert r.current_route("agent-zeta") == "fallback"
    assert r.get_daemon_base("agent-zeta") == "http://127.0.0.1:8923"


def test_router_switches_on_probe_plus_request_failure(tmp_path):
    r = make_router(tmp_path)
    r.record_probe("hark", "primary", False)
    assert r.current_route("hark") == "primary"
    r.record_request("hark", "http://198.51.100.12:8920", False)
    assert r.current_route("hark") == "fallback"


def test_router_no_switch_on_request_failures_alone(tmp_path):
    # Frozen policy: a switch needs probe failures (2 probes, or 1 probe +
    # 1 request). Request failures alone never switch.
    r = make_router(tmp_path)
    r.record_request("hark", "http://198.51.100.12:8920", False)
    r.record_request("hark", "http://198.51.100.12:8920", False)
    r.record_request("hark", "http://198.51.100.12:8920", False)
    assert r.current_route("hark") == "primary"


def test_router_success_resets_failure_count(tmp_path):
    r = make_router(tmp_path)
    r.record_probe("agent-zeta", "primary", False)
    r.record_request("agent-zeta", "http://198.51.100.13:8920", True)
    r.record_probe("agent-zeta", "primary", False)
    assert r.current_route("agent-zeta") == "primary"  # only 1 consecutive now


def test_router_switchback_needs_three_probes_and_60s(tmp_path):
    clock = FakeClock()
    r = make_router(tmp_path, clock=clock)
    r.record_probe("agent-zeta", "primary", False)
    r.record_probe("agent-zeta", "primary", False)
    assert r.current_route("agent-zeta") == "fallback"
    # 3 healthy probes but <60s since the switch: no switch-back.
    r.record_probe("agent-zeta", "primary", True)
    r.record_probe("agent-zeta", "primary", True)
    r.record_probe("agent-zeta", "primary", True)
    assert r.current_route("agent-zeta") == "fallback"
    # 60s pass; the next healthy probe completes the switch-back.
    clock.advance(61)
    r.record_probe("agent-zeta", "primary", True)
    assert r.current_route("agent-zeta") == "primary"


def test_router_max_one_switch_per_60s(tmp_path):
    clock = FakeClock()
    r = make_router(tmp_path, clock=clock)
    r.record_probe("agent-zeta", "primary", False)
    r.record_probe("agent-zeta", "primary", False)
    assert r.current_route("agent-zeta") == "fallback"
    # Primary recovers instantly, but the 60s min-interval blocks the
    # switch-back even with 3 healthy probes.
    clock.advance(30)
    r.record_probe("agent-zeta", "primary", True)
    r.record_probe("agent-zeta", "primary", True)
    r.record_probe("agent-zeta", "primary", True)
    assert r.current_route("agent-zeta") == "fallback"


def test_router_flap_latch(tmp_path):
    clock = FakeClock()
    r = make_router(tmp_path, clock=clock)
    # Switch 1 (t=0): primary -> fallback.
    r.record_probe("agent-zeta", "primary", False)
    r.record_probe("agent-zeta", "primary", False)
    assert r.current_route("agent-zeta") == "fallback"
    # Switch 2 (t=61): fallback -> primary.
    clock.advance(61)
    for _ in range(3):
        r.record_probe("agent-zeta", "primary", True)
    assert r.current_route("agent-zeta") == "primary"
    # Switch 3 (t=122): primary -> fallback. 3 switches in 10 min: latch.
    clock.advance(61)
    r.record_probe("agent-zeta", "primary", False)
    r.record_probe("agent-zeta", "primary", False)
    assert r.current_route("agent-zeta") == "fallback"
    snap = r.route_health_snapshot("agent-zeta")["agent-zeta"]
    assert snap["flapping"] is True
    # Latched: further switch signals are ignored for 30 min.
    clock.advance(61)
    for _ in range(3):
        r.record_probe("agent-zeta", "primary", True)
    assert r.current_route("agent-zeta") == "fallback"
    # After 30 min the latch auto-clears and switching resumes.
    clock.advance(1800)
    r.record_probe("agent-zeta", "primary", True)
    assert r.current_route("agent-zeta") == "primary"
    snap = r.route_health_snapshot("agent-zeta")["agent-zeta"]
    assert snap["flapping"] is False


def test_router_epoch_guard_disables_failover(tmp_path):
    r = make_router(tmp_path)
    r.record_probe("agent-zeta", "primary", True, epoch="epoch-A")
    r.record_probe("agent-zeta", "fallback", True, epoch="epoch-B")
    snap = r.route_health_snapshot("agent-zeta")["agent-zeta"]
    assert snap["split_brain"] is True
    assert r.current_route("agent-zeta") == "primary"
    # Failover disabled: even 2 probe failures do not switch.
    r.record_probe("agent-zeta", "primary", False)
    r.record_probe("agent-zeta", "primary", False)
    assert r.current_route("agent-zeta") == "primary"
    # Epochs agree again: the guard clears and the accumulated failures
    # switch the route on the next evaluation.
    r.record_probe("agent-zeta", "fallback", True, epoch="epoch-A")
    snap = r.route_health_snapshot("agent-zeta")["agent-zeta"]
    assert snap["split_brain"] is False
    assert r.current_route("agent-zeta") == "fallback"


def test_router_epoch_guard_forces_primary_when_on_fallback(tmp_path):
    clock = FakeClock()
    r = make_router(tmp_path, clock=clock)
    r.record_probe("agent-zeta", "primary", False)
    r.record_probe("agent-zeta", "primary", False)
    assert r.current_route("agent-zeta") == "fallback"
    clock.advance(61)
    r.record_probe("agent-zeta", "primary", True, epoch="epoch-A")
    r.record_probe("agent-zeta", "fallback", True, epoch="epoch-B")
    assert r.current_route("agent-zeta") == "primary"
    snap = r.route_health_snapshot("agent-zeta")["agent-zeta"]
    assert snap["split_brain"] is True


def test_router_both_down_returns_primary(tmp_path):
    r = make_router(tmp_path)
    r.record_probe("agent-zeta", "primary", False)
    r.record_probe("agent-zeta", "fallback", False)
    # Both routes probed down: best effort on primary, fails visibly.
    assert r.get_daemon_base("agent-zeta") == "http://198.51.100.13:8920"


def test_router_local_machine_never_switches(tmp_path):
    r = make_router(tmp_path)
    for _ in range(5):
        r.record_probe("agent-alpha", "primary", False)
        r.record_request("agent-alpha", "http://127.0.0.1:8920", False)
    assert r.current_route("agent-alpha") == "primary"
    assert r.get_daemon_base("agent-alpha") == "http://127.0.0.1:8920"
    assert r.other_base("agent-alpha") is None


def test_routes_json_frozen_shape(tmp_path):
    r = make_router(tmp_path)
    r.record_probe("agent-zeta", "primary", False)
    r.record_probe("agent-zeta", "primary", False)  # switch -> writes file
    payload = json.loads((tmp_path / "routes.json").read_text())
    assert "agent-zeta" in payload and "agent-alpha" in payload
    entry = payload["agent-zeta"]
    assert entry["current"] == "fallback"
    assert entry["primary"] == "http://198.51.100.13:8920"
    assert entry["fallback"] == "http://127.0.0.1:8923"
    assert entry["primary_epoch"] is None
    assert entry["fallback_epoch"] is None
    assert entry["flapping"] is False
    assert isinstance(entry["updated_at"], float)
    # Local machine: fallback == primary (same daemon, one route).
    assert payload["agent-alpha"]["current"] == "primary"
    assert payload["agent-alpha"]["fallback"] == "http://127.0.0.1:8920"


# ---------------------------------------------------------------------------
# Probe: /api/health first, /api/status fallback (pre-A1 compat)
# ---------------------------------------------------------------------------

def test_probe_uses_health_when_available(monkeypatch):
    calls = []

    def fake_urlopen(req, timeout=None):
        calls.append(req.full_url)
        assert timeout == routing.HEALTH_PROBE_TIMEOUT
        return FakeJsonResp({"ok": True, "epoch": "e1", "build": "b1"})

    monkeypatch.setattr(routing, "_urlopen", fake_urlopen)
    res = routing._probe_route("http://127.0.0.1:8920")
    assert res.ok is True and res.epoch == "e1" and res.build == "b1"
    assert calls == ["http://127.0.0.1:8920/api/health"]


def test_probe_falls_back_to_status_on_404(monkeypatch):
    calls = []

    def fake_urlopen(req, timeout=None):
        calls.append(req.full_url)
        if req.full_url.endswith("/api/health"):
            raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)
        return FakeJsonResp({"success": True, "logged_in": True})

    monkeypatch.setattr(routing, "_urlopen", fake_urlopen)
    res = routing._probe_route("http://127.0.0.1:8920")
    assert res.ok is True and res.epoch is None  # no epoch pre-A1
    assert calls == ["http://127.0.0.1:8920/api/health",
                     "http://127.0.0.1:8920/api/status"]


def test_probe_timeout_is_down_without_status_attempt(monkeypatch):
    calls = []

    def fake_urlopen(req, timeout=None):
        calls.append(req.full_url)
        raise TimeoutError("timed out")

    monkeypatch.setattr(routing, "_urlopen", fake_urlopen)
    res = routing._probe_route("http://127.0.0.1:8920")
    assert res.ok is False
    assert calls == ["http://127.0.0.1:8920/api/health"]


def test_probe_health_500_is_down(monkeypatch):
    def fake_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 500, "Error", {}, None)

    monkeypatch.setattr(routing, "_urlopen", fake_urlopen)
    assert routing._probe_route("http://127.0.0.1:8920").ok is False


# ---------------------------------------------------------------------------
# Tracing + connect-failure classification
# ---------------------------------------------------------------------------

def test_trace_id_format_and_stability():
    assert re.fullmatch(r"tr_[0-9a-f]{16}", routing.new_trace_id())
    assert re.fullmatch(r"tr_[0-9a-f]{16}", routing.new_trace_id())
    assert routing.new_trace_id() != routing.new_trace_id()
    assert routing.trace_id_for_turn("trn_abc") == routing.trace_id_for_turn("trn_abc")
    assert re.fullmatch(r"tr_[0-9a-f]{16}", routing.trace_id_for_turn("trn_abc"))
    assert routing.trace_id_for_turn("trn_abc") != routing.trace_id_for_turn("trn_def")


def test_tfmt():
    assert routing.tfmt("tr_0123456789abcdef", "agent-zeta", "hello") == \
        "[tr_0123456789abcdef] [agent-zeta] hello"


def test_is_connect_failure_classification():
    assert routing.is_connect_failure(ConnectionRefusedError()) is True
    assert routing.is_connect_failure(
        urllib.error.URLError(ConnectionRefusedError())) is True
    assert routing.is_connect_failure(socket.gaierror("dns")) is True
    assert routing.is_connect_failure(TimeoutError()) is False
    assert routing.is_connect_failure(
        urllib.error.URLError(TimeoutError())) is False
    assert routing.is_connect_failure(ConnectionResetError()) is False
    http_err = urllib.error.HTTPError("http://x/", 503, "Busy", {}, None)
    assert routing.is_connect_failure(http_err) is False


# ---------------------------------------------------------------------------
# Poll-failure signal (section 2.7.2)
# ---------------------------------------------------------------------------

def test_poll_state_counts_to_five(tmp_path):
    r = make_router(tmp_path)
    for i in range(1, 5):
        r.record_poll_result("agent-zeta", False)
        st = r.poll_state("agent-zeta")
        assert st["consecutive_failures"] == i
        assert st["poll_down"] is False
    r.record_poll_result("agent-zeta", False)
    st = r.poll_state("agent-zeta")
    assert st["consecutive_failures"] == 5
    assert st["poll_down"] is True
    assert st["last_failure_at"] is not None
    r.record_poll_result("agent-zeta", True)
    st = r.poll_state("agent-zeta")
    assert st["consecutive_failures"] == 0
    assert st["poll_down"] is False
    assert st["last_success_at"] is not None


# ---------------------------------------------------------------------------
# Live gateway: stream resume, bounded timeouts, tracing
# ---------------------------------------------------------------------------

def _req_header(req, name):
    for k, v in req.headers.items():
        if k.lower() == name.lower():
            return v
    return None


class FakeDaemon:
    """Routes fake urlopen calls by URL. Configure per test."""

    def __init__(self):
        self.calls = []  # (method, url, timeout, req)
        self.chat_lines = []
        self.chat_exc = None
        self.chat_error = None  # exception raised by the chat POST
        self.chat_resp = None  # explicit response object for /api/chat
        self.turn_state = None  # (status, data) | "404" | "fail"
        self.reattach_lines = None  # None -> 404; list -> stream
        self.reattach_error = None  # exception raised by the re-attach GET
        self.history = None  # dict | "fail"
        self.click_resp = None
        self.click_error = None
        self.fail_bases = set()  # base URLs that refuse connections

    def urlopen(self, req, timeout=None):
        method = req.get_method()
        url = req.full_url
        self.calls.append((method, url, timeout, req))
        for base in self.fail_bases:
            if url.startswith(base):
                raise ConnectionRefusedError(f"refused {base}")
        if url.endswith("/api/chat") and method == "POST":
            if self.chat_error is not None:
                raise self.chat_error
            if self.chat_resp is not None:
                return self.chat_resp
            return FakeStreamResp(self.chat_lines, exc=self.chat_exc)
        if "/api/chat/stream/" in url:
            if self.reattach_error is not None:
                raise self.reattach_error
            if self.reattach_lines is None:
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
            return FakeStreamResp(self.reattach_lines)
        if "/api/chat/" in url and method == "GET":
            if self.turn_state is None or self.turn_state == "404":
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
            if self.turn_state == "fail":
                raise ConnectionRefusedError("down")
            _status, data = self.turn_state
            return FakeJsonResp(data)
        if "/api/messages" in url:
            if self.history is None or self.history == "fail":
                raise ConnectionRefusedError("down")
            return FakeJsonResp(self.history)
        if url.endswith("/api/click") and method == "POST":
            if self.click_error is not None:
                raise self.click_error
            return FakeJsonResp(self.click_resp or {"success": True, "clicked": "x"})
        if "/api/status" in url:
            return FakeJsonResp({"success": True, "logged_in": True})
        raise AssertionError(f"unexpected daemon call: {method} {url}")

    def chat_posts(self):
        return [c for c in self.calls if c[0] == "POST" and c[1].endswith("/api/chat")]


def patch_daemon(monkeypatch, daemon):
    monkeypatch.setattr(live_gateway, "_urlopen", daemon.urlopen)
    monkeypatch.setattr(routing, "_urlopen", daemon.urlopen)
    monkeypatch.setattr(web_daemon, "_urlopen", daemon.urlopen)


def test_timeout_table_frozen_values():
    assert routing.CHAT_CONNECT_TIMEOUT == 5
    assert routing.HISTORY_TIMEOUT == 12
    assert routing.STATUS_TIMEOUT == 6
    assert routing.STATUS_TIMEOUT_TURNS == 2
    assert routing.CLICK_TIMEOUT == 45
    assert routing.INTERRUPT_TIMEOUT == 3
    assert routing.HEALTH_PROBE_TIMEOUT == 6
    assert routing.HEALTH_PROBE_INTERVAL == 10
    assert routing.TURN_STATE_TIMEOUT == 5
    assert routing.GATEWAY_HEARTBEAT_SEC == 15
    assert routing.GATEWAY_WATCHDOG_SEC == 60
    assert routing.GENERATION_CAP_SEC == 900


def test_handle_input_forwards_done_cleanly(monkeypatch):
    daemon = FakeDaemon()
    daemon.chat_lines = [
        sse_line({"type": "status", "status": "typing"}),
        sse_line({"type": "delta", "text": "hello"}),
        sse_line({"type": "done", "full_text": "hello"}),
    ]
    patch_daemon(monkeypatch, daemon)
    h = FakeHandler(headers={"X-Trace-Id": "tr_0123456789abcdef"},
                    path="/live/agent-alpha/input")
    live_gateway.handle_input(h, "agent-alpha", {"text": "hi", "client_msg_id": "cid-1"})
    body = h.body_bytes()
    assert h.send_response_calls == [200]
    assert b'"status": "queued"' in body
    assert b'"type": "done"' in body
    assert b"gateway_error" not in body
    assert body.endswith(b"0\r\n\r\n")
    assert len(daemon.chat_posts()) == 1
    _m, _u, timeout, req = daemon.chat_posts()[0]
    assert timeout == 5  # bounded connect, never None
    assert _req_header(req, "X-Trace-Id") == "tr_0123456789abcdef"
    payload = json.loads(req.data.decode("utf-8"))
    assert payload["trace_id"] == "tr_0123456789abcdef"
    assert payload["client_msg_id"] == "cid-1"


def test_handle_input_generates_trace_id_when_absent(monkeypatch):
    daemon = FakeDaemon()
    daemon.chat_lines = [sse_line({"type": "done", "full_text": "x"})]
    patch_daemon(monkeypatch, daemon)
    h = FakeHandler(path="/live/agent-alpha/input")
    live_gateway.handle_input(h, "agent-alpha", {"text": "hi"})
    body = h.body_bytes().decode("utf-8")
    m = re.search(r'"trace_id": "(tr_[0-9a-f]{16})"', body)
    assert m, "gateway must generate a well-formed trace id"
    payload = json.loads(daemon.chat_posts()[0][3].data.decode("utf-8"))
    assert payload["trace_id"] == m.group(1)
    assert re.fullmatch(r"live-u-\d+-[0-9a-f]{4}", payload["client_msg_id"])


def test_handle_input_interrupted_is_terminal(monkeypatch):
    daemon = FakeDaemon()
    daemon.chat_lines = [
        sse_line({"type": "delta", "text": "partial"}),
        sse_line({"type": "interrupted", "message": "stream interrupted"}),
    ]
    patch_daemon(monkeypatch, daemon)
    h = FakeHandler(path="/live/agent-alpha/input")
    live_gateway.handle_input(h, "agent-alpha", {"text": "hi", "client_msg_id": "cid-2"})
    body = h.body_bytes()
    assert b'"type": "interrupted"' in body
    assert b"gateway_error" not in body
    # No turn-state query: interrupted is terminal, nothing to resolve.
    assert not [c for c in daemon.calls
                if c[0] == "GET" and "/api/chat/cid-2" in c[1]]


def test_handle_input_bare_eof_emits_gateway_error(monkeypatch):
    daemon = FakeDaemon()
    daemon.chat_lines = [sse_line({"type": "delta", "text": "partial"})]
    daemon.turn_state = "404"  # pre-A1 daemon: no turn-state endpoint
    daemon.history = {"success": True, "changed": True, "version": "v1",
                      "generating": False,
                      "messages": [{"id": "u1", "role": "user", "text": "hi"}]}
    patch_daemon(monkeypatch, daemon)
    h = FakeHandler(path="/live/agent-alpha/input")
    live_gateway.handle_input(h, "agent-alpha", {"text": "hi", "client_msg_id": "cid-3"})
    body = h.body_bytes()
    assert b"gateway_error" in body
    assert b"daemon_stream_lost" in body
    # The partial text must NEVER be presented as a completed reply.
    assert b'"type": "done"' not in body


def test_handle_input_bare_eof_resolves_via_turn_state_done(monkeypatch):
    daemon = FakeDaemon()
    daemon.chat_lines = [sse_line({"type": "delta", "text": "partial"})]
    daemon.turn_state = (200, {"client_msg_id": "cid-4", "state": "done",
                               "text": "full reply", "buttons": [],
                               "reply_seq": 42, "truncated": False})
    patch_daemon(monkeypatch, daemon)
    h = FakeHandler(path="/live/agent-alpha/input")
    live_gateway.handle_input(h, "agent-alpha", {"text": "hi", "client_msg_id": "cid-4"})
    body = h.body_bytes()
    assert b'"type": "done"' in body
    assert b"full reply" in body
    assert b'"reply_seq": 42' in body
    assert b"gateway_error" not in body


def test_handle_input_bare_eof_resolves_via_turn_state_interrupted(monkeypatch):
    daemon = FakeDaemon()
    daemon.chat_lines = [sse_line({"type": "delta", "text": "partial"})]
    daemon.turn_state = (200, {"client_msg_id": "cid-5", "state": "interrupted",
                               "text": "partial"})
    patch_daemon(monkeypatch, daemon)
    h = FakeHandler(path="/live/agent-alpha/input")
    live_gateway.handle_input(h, "agent-alpha", {"text": "hi", "client_msg_id": "cid-5"})
    body = h.body_bytes()
    assert b'"type": "interrupted"' in body
    assert b"gateway_error" not in body


def test_handle_input_reattaches_when_turn_active(monkeypatch):
    daemon = FakeDaemon()
    daemon.chat_lines = [sse_line({"type": "delta", "text": "first half "})]
    daemon.turn_state = (200, {"client_msg_id": "cid-6", "state": "streaming",
                               "text": "first half "})
    daemon.reattach_lines = [
        sse_line({"type": "status", "status": "resumed", "text_so_far": "first half "}),
        sse_line({"type": "delta", "text": "second half"}),
        sse_line({"type": "done", "full_text": "first half second half"}),
    ]
    patch_daemon(monkeypatch, daemon)
    h = FakeHandler(path="/live/agent-alpha/input")
    live_gateway.handle_input(h, "agent-alpha", {"text": "hi", "client_msg_id": "cid-6"})
    body = h.body_bytes()
    assert b'"type": "done"' in body
    assert b"first half second half" in body
    assert b"gateway_error" not in body
    assert [c for c in daemon.calls if "/api/chat/stream/cid-6" in c[1]]


def test_handle_input_backfills_when_turn_state_absent(monkeypatch):
    daemon = FakeDaemon()
    daemon.chat_lines = [sse_line({"type": "delta", "text": "partial"})]
    daemon.turn_state = "404"
    daemon.history = {"success": True, "changed": True, "version": "v1",
                      "generating": False,
                      "messages": [{"id": "u1", "role": "user", "text": "hi"},
                                   {"id": "a1", "role": "assistant",
                                    "text": "the full reply"}]}
    patch_daemon(monkeypatch, daemon)
    h = FakeHandler(path="/live/agent-alpha/input")
    live_gateway.handle_input(h, "agent-alpha", {"text": "hi", "client_msg_id": "cid-7"})
    body = h.body_bytes()
    assert b'"type": "done"' in body
    assert b"the full reply" in body
    assert b'"backfilled": true' in body
    assert b"gateway_error" not in body


def test_handle_input_backfill_ignores_partial_when_generating(monkeypatch):
    daemon = FakeDaemon()
    daemon.chat_lines = [sse_line({"type": "delta", "text": "partial"})]
    daemon.turn_state = "404"
    daemon.history = {"success": True, "changed": True, "version": "v1",
                      "generating": True,  # still streaming: not complete
                      "messages": [{"id": "u1", "role": "user", "text": "hi"},
                                   {"id": "a1", "role": "assistant",
                                    "text": "partial reply"}]}
    patch_daemon(monkeypatch, daemon)
    h = FakeHandler(path="/live/agent-alpha/input")
    live_gateway.handle_input(h, "agent-alpha", {"text": "hi", "client_msg_id": "cid-8"})
    body = h.body_bytes()
    assert b'"type": "done"' not in body
    assert b"gateway_error" in body


def test_handle_input_midstream_error_no_double_response(monkeypatch):
    # N2: a mid-stream non-BrokenPipe exception must NOT produce a second
    # HTTP response written into the chunked body.
    daemon = FakeDaemon()
    daemon.chat_lines = [sse_line({"type": "delta", "text": "partial"})]
    daemon.chat_exc = ConnectionResetError("connection reset by peer")
    daemon.turn_state = "404"
    daemon.history = "fail"
    patch_daemon(monkeypatch, daemon)
    h = FakeHandler(path="/live/agent-alpha/input")
    live_gateway.handle_input(h, "agent-alpha", {"text": "hi", "client_msg_id": "cid-9"})
    assert h.send_response_calls == [200]  # exactly one response, no 502
    body = h.body_bytes()
    assert b"gateway_error" in body
    assert b"daemon_unreachable" in body


def test_handle_input_watchdog_stalls(monkeypatch):
    stop = threading.Event()

    class BlockingStreamResp:
        def __iter__(self):
            stop.wait(timeout=30)
            if False:
                yield b""
            return

        def close(self):
            pass

    daemon = FakeDaemon()
    daemon.chat_resp = BlockingStreamResp()
    daemon.turn_state = "404"
    daemon.history = "fail"
    patch_daemon(monkeypatch, daemon)
    monkeypatch.setattr(routing, "GATEWAY_WATCHDOG_SEC", 0.3)
    h = FakeHandler(path="/live/agent-alpha/input")
    try:
        live_gateway.handle_input(h, "agent-alpha",
                                  {"text": "hi", "client_msg_id": "cid-10"})
    finally:
        stop.set()
    body = h.body_bytes()
    assert b"gateway_error" in body
    assert b"daemon_stalled" in body


def test_handle_input_retries_connect_failure_on_fallback(monkeypatch):
    daemon = FakeDaemon()
    daemon.chat_error = ConnectionRefusedError("refused")
    patch_daemon(monkeypatch, daemon)
    h = FakeHandler(path="/live/agent-gamma/input")
    live_gateway.handle_input(h, "agent-gamma", {"text": "hi"})
    assert h.status == 502
    posts = daemon.chat_posts()
    assert len(posts) == 2  # primary, then fallback
    assert posts[0][1].startswith("http://198.51.100.11:8920/api/chat")
    assert posts[1][1].startswith("http://127.0.0.1:8921/api/chat")
    assert posts[0][2] == 5 and posts[1][2] == 5  # bounded connect


def test_handle_input_timeout_is_not_retried(monkeypatch):
    # A timeout may mean the daemon already received the POST (cold start):
    # retrying would double-send on a pre-A1 daemon. Fail fast instead.
    daemon = FakeDaemon()
    daemon.chat_error = TimeoutError("timed out")
    patch_daemon(monkeypatch, daemon)
    h = FakeHandler(path="/live/agent-gamma/input")
    live_gateway.handle_input(h, "agent-gamma", {"text": "hi"})
    assert h.status == 502
    assert len(daemon.chat_posts()) == 1


def test_handle_input_daemon_http_error_passthrough(monkeypatch):
    daemon = FakeDaemon()

    def raising_urlopen(req, timeout=None):
        daemon.calls.append((req.get_method(), req.full_url, timeout, req))
        raise urllib.error.HTTPError(req.full_url, 423, "Locked", {}, None)

    patch_daemon(monkeypatch, daemon)
    monkeypatch.setattr(live_gateway, "_urlopen", raising_urlopen)
    h = FakeHandler(path="/live/agent-alpha/input")
    live_gateway.handle_input(h, "agent-alpha", {"text": "hi"})
    assert h.status == 423
    assert h.body_json()["ok"] is False


def test_handle_history_fallback_retry(monkeypatch):
    daemon = FakeDaemon()
    daemon.fail_bases = {"http://198.51.100.13:8920"}
    daemon.history = {"success": True, "changed": True, "version": "v9",
                      "generating": False,
                      "messages": [{"id": "1", "role": "user", "text": "hi"}]}
    patch_daemon(monkeypatch, daemon)
    h = FakeHandler(path="/live/agent-zeta/history")
    live_gateway.handle_history(h, "agent-zeta")
    assert h.status == 200
    assert h.body_json()["messages"][0]["text"] == "hi"
    msg_calls = [c for c in daemon.calls if "/api/messages" in c[1]]
    assert len(msg_calls) == 2  # primary failed, fallback served
    assert msg_calls[0][2] == 12 and msg_calls[1][2] == 12


def test_poll_failure_signal_counts_to_five(monkeypatch):
    daemon = FakeDaemon()
    daemon.history = "fail"
    patch_daemon(monkeypatch, daemon)
    last = None
    for i in range(1, 6):
        h = FakeHandler(path="/live/agent-zeta/history")
        live_gateway.handle_history(h, "agent-zeta")
        assert h.status == 502
        last = h.body_json()
        assert last["consecutive_failures"] == i
        assert last["poll_down"] is (i >= 5)
    assert last["poll_down"] is True
    # A success resets the count.
    daemon.history = {"success": True, "changed": False, "version": "v1",
                      "generating": False}
    h = FakeHandler(path="/live/agent-zeta/history")
    live_gateway.handle_history(h, "agent-zeta")
    assert h.status == 200
    daemon.history = "fail"
    h = FakeHandler(path="/live/agent-zeta/history")
    live_gateway.handle_history(h, "agent-zeta")
    assert h.body_json()["consecutive_failures"] == 1
    assert h.body_json()["poll_down"] is False


def test_handle_click_timeout_45_and_verified_passthrough(monkeypatch):
    daemon = FakeDaemon()
    daemon.click_resp = {"success": True, "clicked": "OK", "verified": True,
                         "dom_msg_id": "d1", "approval_button": False}
    patch_daemon(monkeypatch, daemon)
    h = FakeHandler(path="/live/agent-alpha/click")
    live_gateway.handle_click(h, "agent-alpha", {"text": "OK"})
    assert h.status == 200
    body = h.body_json()
    assert body["verified"] is True
    assert body["dom_msg_id"] == "d1"
    assert "fallback" not in body
    click_calls = [c for c in daemon.calls if c[1].endswith("/api/click")]
    assert len(click_calls) == 1
    assert click_calls[0][2] == 45  # frozen click timeout
    assert daemon.chat_posts() == []  # verified: no fallback send


def test_handle_click_fallback_on_unverified(monkeypatch):
    daemon = FakeDaemon()
    daemon.click_resp = {"success": True, "clicked": "Yes", "verified": False,
                         "approval_button": False}
    daemon.chat_lines = [sse_line({"type": "status", "status": "sent"})]
    patch_daemon(monkeypatch, daemon)
    h = FakeHandler(path="/live/agent-alpha/click")
    live_gateway.handle_click(h, "agent-alpha", {"text": "Yes"})
    assert h.status == 200
    assert h.body_json()["fallback"] == "send"
    posts = daemon.chat_posts()
    assert len(posts) == 1
    chat_payload = json.loads(posts[0][3].data.decode("utf-8"))
    assert chat_payload["text"] == "Yes"
    assert chat_payload["interrupt"] is False
    click_calls = [c for c in daemon.calls if c[1].endswith("/api/click")]
    click_payload = json.loads(click_calls[0][3].data.decode("utf-8"))
    assert chat_payload["client_msg_id"] == click_payload["client_msg_id"]


def test_handle_click_no_fallback_for_approval(monkeypatch):
    daemon = FakeDaemon()
    daemon.click_resp = {"success": True, "clicked": "Allow", "verified": None,
                         "approval_button": True}
    patch_daemon(monkeypatch, daemon)
    h = FakeHandler(path="/live/agent-alpha/click")
    live_gateway.handle_click(h, "agent-alpha", {"text": "Allow"})
    assert h.status == 200
    assert "fallback" not in h.body_json()
    assert daemon.chat_posts() == []


def test_chat_state_proxy(monkeypatch):
    daemon = FakeDaemon()
    daemon.turn_state = (200, {"client_msg_id": "cid-11", "state": "done",
                               "text": "reply"})
    patch_daemon(monkeypatch, daemon)
    h = FakeHandler(path="/live/agent-zeta/chat/cid-11")
    live_gateway.route(h, "GET", "/live/agent-zeta/chat/cid-11")
    assert h.status == 200
    assert h.body_json()["state"] == "done"
    daemon.turn_state = "404"
    # Backfill finds no matching user message -> still a clean 404.
    daemon.history = {"success": True, "changed": False, "version": "v1",
                      "generating": False, "messages": []}
    h = FakeHandler(path="/live/agent-zeta/chat/cid-unknown")
    live_gateway.route(h, "GET", "/live/agent-zeta/chat/cid-unknown")
    assert h.status == 404


# ---------------------------------------------------------------------------
# Routes + turns gateway (web_daemon)
# ---------------------------------------------------------------------------

def test_daemon_status_includes_route_health(monkeypatch):
    from dispatch.server import routes

    monkeypatch.setattr(routes, "_actor", lambda h: ("admin", None))
    monkeypatch.setattr(web_daemon, "get_daemon_status",
                        lambda mid: {"success": True, "logged_in": True,
                                     "busy": False})
    h = FakeHandler(path="/api/v1/dispatch/daemon/status?machine_id=agent-zeta")
    routes.handle_rest(h, "GET", "/api/v1/dispatch/daemon/status")
    assert h.status == 200
    body = h.body_json()
    assert body["success"] is True and body["logged_in"] is True
    assert body["route_health"]["agent-zeta"]["current"] == "primary"
    assert body["route_health"]["agent-zeta"]["primary"].startswith(
        "http://198.51.100.13:8920")
    assert body["route_health"]["agent-zeta"]["fallback"] == "http://127.0.0.1:8923"
    assert body["poll_state"]["agent-zeta"]["consecutive_failures"] == 0
    assert body["poll_state"]["agent-zeta"]["poll_down"] is False


def _insert_turn(turn_id, mid="agent-alpha", prompt="Hi"):
    from dispatch.server import db as D
    with D._LOCK:
        c = D._db()
        c.execute(
            "INSERT OR REPLACE INTO machines"
            "(id, display_name, token_hash, created_at, revoked)"
            " VALUES(?, ?, 'fake', 12345, 0)", (mid, mid))
        c.execute(
            "INSERT OR REPLACE INTO turns"
            "(id, machine_id, title, prompt, status, created_at, thread_id, kind)"
            " VALUES(?, ?, 'T', ?, 'running', 12345, 'th_x', 'task')",
            (turn_id, mid, prompt))
        c.commit()


def _turn_status(turn_id):
    from dispatch.server import db as D
    with D._LOCK:
        c = D._db()
        row = c.execute("SELECT status FROM turns WHERE id=?",
                        (turn_id,)).fetchone()
        return row[0] if row else None


def _turn_events(turn_id, kind):
    from dispatch.server import db as D
    with D._LOCK:
        c = D._db()
        rows = c.execute(
            "SELECT text FROM events WHERE turn_id=? AND kind=?",
            (turn_id, kind)).fetchall()
        return [r[0] for r in rows]


def _wait_for_turn(turn_id, wanted, timeout=10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _turn_status(turn_id) in wanted:
            return _turn_status(turn_id)
        time.sleep(0.05)
    return _turn_status(turn_id)


def test_dispatch_sends_client_msg_id_and_trace(monkeypatch):
    daemon = FakeDaemon()
    daemon.chat_lines = [
        sse_line({"type": "delta", "text": "hello"}),
        sse_line({"type": "done", "full_text": "hello"}),
    ]
    patch_daemon(monkeypatch, daemon)
    _insert_turn("trn_v2a")
    web_daemon.dispatch_chat_streaming("trn_v2a", "agent-alpha", "hi", "th_x")
    assert _wait_for_turn("trn_v2a", {"done"}) == "done"
    posts = daemon.chat_posts()
    assert len(posts) == 1
    _m, _u, timeout, req = posts[0]
    assert timeout == 5
    payload = json.loads(req.data.decode("utf-8"))
    assert payload["client_msg_id"] == "trn_v2a"  # C14: turn id IS the cid
    assert re.fullmatch(r"tr_[0-9a-f]{16}", payload["trace_id"])
    assert _req_header(req, "X-Trace-Id") == payload["trace_id"]


def test_dispatch_interrupted_settles_cancelled(monkeypatch):
    daemon = FakeDaemon()
    daemon.chat_lines = [
        sse_line({"type": "delta", "text": "partial"}),
        sse_line({"type": "interrupted", "message": "stream interrupted"}),
    ]
    patch_daemon(monkeypatch, daemon)
    _insert_turn("trn_v2b")
    web_daemon.dispatch_chat_streaming("trn_v2b", "agent-alpha", "hi", "th_x")
    assert _wait_for_turn("trn_v2b", {"cancelled"}) == "cancelled"
    outputs = _turn_events("trn_v2b", "output")
    assert outputs and outputs[0] == "partial"
    systems = _turn_events("trn_v2b", "system")
    assert any("已打断" in (t or "") for t in systems)


def test_dispatch_eof_settles_via_turn_state(monkeypatch):
    daemon = FakeDaemon()
    daemon.chat_lines = [sse_line({"type": "delta", "text": "part"})]
    patch_daemon(monkeypatch, daemon)
    monkeypatch.setattr(
        routing, "get_turn_state",
        lambda mid, cid, trace_id=None, timeout=5:
            (200, {"state": "done", "text": "complete reply",
                   "buttons": [], "reply_seq": 7}))
    _insert_turn("trn_v2c")
    web_daemon.dispatch_chat_streaming("trn_v2c", "agent-alpha", "hi", "th_x")
    assert _wait_for_turn("trn_v2c", {"done", "failed"}) == "done"
    outputs = _turn_events("trn_v2c", "output")
    assert outputs and outputs[0] == "complete reply"


def test_dispatch_eof_falls_back_to_heuristic(monkeypatch):
    daemon = FakeDaemon()
    daemon.chat_lines = [sse_line({"type": "delta", "text": "part"})]
    patch_daemon(monkeypatch, daemon)
    monkeypatch.setattr(
        routing, "get_turn_state",
        lambda mid, cid, trace_id=None, timeout=5: (404, None))
    _insert_turn("trn_v2d")
    web_daemon.dispatch_chat_streaming("trn_v2d", "agent-alpha", "hi", "th_x")
    assert _wait_for_turn("trn_v2d", {"done", "failed"}) == "done"
    outputs = _turn_events("trn_v2d", "output")
    assert outputs and outputs[0] == "part"


def test_dispatch_empty_eof_fails(monkeypatch):
    daemon = FakeDaemon()
    daemon.chat_lines = []  # EOF with zero content
    patch_daemon(monkeypatch, daemon)
    monkeypatch.setattr(
        routing, "get_turn_state",
        lambda mid, cid, trace_id=None, timeout=5: (404, None))
    _insert_turn("trn_v2e")
    web_daemon.dispatch_chat_streaming("trn_v2e", "agent-alpha", "hi", "th_x")
    assert _wait_for_turn("trn_v2e", {"done", "failed"}) == "failed"


def test_click_button_timeout_45(monkeypatch):
    daemon = FakeDaemon()
    daemon.click_resp = {"success": True, "clicked": "OK"}
    patch_daemon(monkeypatch, daemon)
    out = web_daemon.click_button("OK", "agent-alpha")
    assert out["success"] is True
    click_calls = [c for c in daemon.calls if c[1].endswith("/api/click")]
    assert len(click_calls) == 1
    assert click_calls[0][2] == 45  # was 15 (N1); now the frozen value


# ---------------------------------------------------------------------------
# Resume proxies: turn-state + re-attach stream (lane C change request)
# ---------------------------------------------------------------------------

def _hist(messages, generating=False):
    return {"success": True, "changed": True, "version": "v1",
            "generating": generating, "messages": messages}


def test_chat_state_proxy_backfills_when_daemon_404s(monkeypatch):
    # A1 daemon restarted: in-memory turns lost (404), but the log still
    # carries client_msg_id, so the gateway answers from backfill.
    daemon = FakeDaemon()
    daemon.turn_state = "404"
    daemon.history = _hist([
        {"id": "u1", "seq": 11, "role": "user", "text": "hello",
         "client_msg_id": "cid-20"},
        {"id": "a1", "seq": 12, "role": "assistant", "text": "the reply",
         "buttons": [{"label": "OK"}]},
    ])
    patch_daemon(monkeypatch, daemon)
    h = FakeHandler(path="/live/agent-zeta/chat/cid-20")
    live_gateway.route(h, "GET", "/live/agent-zeta/chat/cid-20")
    assert h.status == 200
    body = h.body_json()
    assert body["ok"] is True
    assert body["state"] == "done"
    assert body["text"] == "the reply"
    assert body["backfilled"] is True
    assert body["reply_seq"] == 12
    assert body["seq"] == 11
    assert body["buttons"] == [{"label": "OK"}]
    assert body["client_msg_id"] == "cid-20"
    assert body["machine_id"] == "agent-zeta"


def test_chat_state_proxy_backfill_streaming_when_generating(monkeypatch):
    daemon = FakeDaemon()
    daemon.turn_state = "404"
    daemon.history = _hist([
        {"id": "u1", "seq": 11, "role": "user", "text": "hello",
         "client_msg_id": "cid-21"},
        {"id": "a1", "seq": None, "role": "assistant", "text": "partial…"},
    ], generating=True)
    patch_daemon(monkeypatch, daemon)
    h = FakeHandler(path="/live/agent-zeta/chat/cid-21")
    live_gateway.route(h, "GET", "/live/agent-zeta/chat/cid-21")
    assert h.status == 200
    body = h.body_json()
    assert body["state"] == "streaming"  # partial: never rendered as done
    assert body["text"] == "partial…"
    assert body["backfilled"] is True


def test_chat_state_proxy_404_when_no_backfill_match(monkeypatch):
    # The log has a reply, but for a DIFFERENT cid: the gateway must not
    # attribute it to the queried turn.
    daemon = FakeDaemon()
    daemon.turn_state = "404"
    daemon.history = _hist([
        {"id": "u1", "seq": 11, "role": "user", "text": "other",
         "client_msg_id": "cid-other"},
        {"id": "a1", "seq": 12, "role": "assistant", "text": "other reply"},
    ])
    patch_daemon(monkeypatch, daemon)
    h = FakeHandler(path="/live/agent-zeta/chat/cid-22")
    live_gateway.route(h, "GET", "/live/agent-zeta/chat/cid-22")
    assert h.status == 404
    assert h.body_json()["error"] == "unknown client_msg_id"
    # The panel reads `detail` from error bodies (daemon §2.3.2 shape).
    assert h.body_json()["detail"] == "unknown client_msg_id"


def test_chat_state_proxy_backfill_by_text_param(monkeypatch):
    # Pre-A1 log: no client_msg_id in messages; the panel passes ?text=
    # so the gateway can still identify the turn by normalized text.
    daemon = FakeDaemon()
    daemon.turn_state = "404"
    daemon.history = _hist([
        {"id": "u1", "role": "user", "text": "hello there"},
        {"id": "a1", "role": "assistant", "text": "the reply"},
    ])
    patch_daemon(monkeypatch, daemon)
    h = FakeHandler(path="/live/agent-zeta/chat/cid-23?text=hello%20there")
    live_gateway.route(h, "GET", "/live/agent-zeta/chat/cid-23")
    assert h.status == 200
    body = h.body_json()
    assert body["state"] == "done"
    assert body["text"] == "the reply"
    assert body["backfilled"] is True


def test_chat_state_proxy_502_when_daemon_down(monkeypatch):
    daemon = FakeDaemon()
    daemon.turn_state = "fail"  # transport failure on all routes
    patch_daemon(monkeypatch, daemon)
    h = FakeHandler(path="/live/agent-alpha/chat/cid-24")
    live_gateway.route(h, "GET", "/live/agent-alpha/chat/cid-24")
    assert h.status == 502


def test_backfill_prefers_cid_over_text(monkeypatch):
    # Same user text sent twice; the queried cid belongs to the EARLIER
    # send. cid matching must win over last-text-match.
    daemon = FakeDaemon()
    daemon.turn_state = "404"
    daemon.history = _hist([
        {"id": "u1", "seq": 11, "role": "user", "text": "same text",
         "client_msg_id": "cid-early"},
        {"id": "a1", "seq": 12, "role": "assistant", "text": "early reply"},
        {"id": "u2", "seq": 13, "role": "user", "text": "same text",
         "client_msg_id": "cid-late"},
        {"id": "a2", "seq": 14, "role": "assistant", "text": "late reply"},
    ])
    patch_daemon(monkeypatch, daemon)
    h = FakeHandler(path="/live/agent-zeta/chat/cid-early")
    live_gateway.route(h, "GET", "/live/agent-zeta/chat/cid-early")
    assert h.status == 200
    assert h.body_json()["text"] == "early reply"


def test_chat_stream_proxy_forwards_reattach(monkeypatch):
    daemon = FakeDaemon()
    daemon.reattach_lines = [
        sse_line({"type": "status", "status": "resumed",
                  "text_so_far": "first half "}),
        sse_line({"type": "delta", "text": "second half"}),
        sse_line({"type": "done", "full_text": "first half second half"}),
    ]
    patch_daemon(monkeypatch, daemon)
    h = FakeHandler(path="/live/agent-alpha/chat/cid-25/stream")
    live_gateway.route(h, "GET", "/live/agent-alpha/chat/cid-25/stream")
    assert h.send_response_calls == [200]
    body = h.body_bytes()
    assert b'"status": "resumed"' in body
    assert b"first half second half" in body
    assert b'"type": "done"' in body
    assert b"gateway_error" not in body
    assert body.endswith(b"0\r\n\r\n")
    assert [c for c in daemon.calls if "/api/chat/stream/cid-25" in c[1]]


def test_chat_stream_proxy_backfills_on_daemon_404(monkeypatch):
    daemon = FakeDaemon()
    daemon.reattach_lines = None  # pre-A1: no re-attach endpoint
    daemon.history = _hist([
        {"id": "u1", "seq": 11, "role": "user", "text": "hello",
         "client_msg_id": "cid-26"},
        {"id": "a1", "seq": 12, "role": "assistant", "text": "the reply"},
    ])
    patch_daemon(monkeypatch, daemon)
    h = FakeHandler(path="/live/agent-alpha/chat/cid-26/stream")
    live_gateway.route(h, "GET", "/live/agent-alpha/chat/cid-26/stream")
    assert h.send_response_calls == [200]
    body = h.body_bytes()
    assert b'"type": "done"' in body
    assert b"the reply" in body
    assert b'"backfilled": true' in body
    assert b"gateway_error" not in body
    assert body.endswith(b"0\r\n\r\n")


def test_chat_stream_proxy_404_when_no_backfill(monkeypatch):
    daemon = FakeDaemon()
    daemon.reattach_lines = None
    daemon.history = _hist([])
    patch_daemon(monkeypatch, daemon)
    h = FakeHandler(path="/live/agent-alpha/chat/cid-27/stream")
    live_gateway.route(h, "GET", "/live/agent-alpha/chat/cid-27/stream")
    assert h.status == 404
    assert h.body_json()["error"] == "unknown client_msg_id"


def test_chat_stream_proxy_502_when_daemon_down(monkeypatch):
    daemon = FakeDaemon()
    daemon.reattach_error = ConnectionRefusedError("refused")
    patch_daemon(monkeypatch, daemon)
    h = FakeHandler(path="/live/agent-alpha/chat/cid-28/stream")
    live_gateway.route(h, "GET", "/live/agent-alpha/chat/cid-28/stream")
    assert h.status == 502


def test_chat_stream_proxy_bare_eof_emits_gateway_error(monkeypatch):
    # The re-attached leg dies without a terminal event: the proxy must
    # NOT fake a done; it resolves (turn-state 404, backfill empty) and
    # emits gateway_error so the panel runs its own resume flow.
    daemon = FakeDaemon()
    daemon.reattach_lines = [sse_line({"type": "delta", "text": "partial"})]
    daemon.turn_state = "404"
    daemon.history = _hist([])
    patch_daemon(monkeypatch, daemon)
    h = FakeHandler(path="/live/agent-alpha/chat/cid-29/stream")
    live_gateway.route(h, "GET", "/live/agent-alpha/chat/cid-29/stream")
    assert h.send_response_calls == [200]
    body = h.body_bytes()
    assert b"gateway_error" in body
    assert b"daemon_stream_lost" in body
    assert b'"type": "done"' not in body
