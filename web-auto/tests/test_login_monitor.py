"""Tests for login-monitor.py fix-02 bearer headers.

check_account() must send `Authorization: Bearer <token>` from the controller
token file (~/.config/web-auto/token) when present, send no header when
absent (graceful degradation while daemons are fail-open), and map HTTP
401 to kind "unauthorized" (distinct from other HTTP errors).
"""
import importlib.util
import io
import os
import urllib.error
import urllib.request

_HERE = os.path.dirname(os.path.abspath(__file__))
_SPEC = importlib.util.spec_from_file_location(
    "login_monitor", os.path.join(_HERE, "..", "login-monitor.py"))
login_monitor = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(login_monitor)


class FakeResp:
    def __init__(self, payload):
        self._payload = payload

    def __enter__(self):
        return io.BytesIO(self._payload)

    def __exit__(self, *exc):
        return False


def _set_home(monkeypatch, tmp_path, token=None):
    if token is not None:
        d = tmp_path / ".config" / "web-auto"
        d.mkdir(parents=True)
        (d / "token").write_text(token + "\n")
    monkeypatch.setenv("HOME", str(tmp_path))


def test_daemon_headers_with_token(monkeypatch, tmp_path):
    _set_home(monkeypatch, tmp_path, token="tok-test-123")
    assert login_monitor.daemon_headers() == {"Authorization": "Bearer tok-test-123"}


def test_daemon_headers_without_token(monkeypatch, tmp_path):
    _set_home(monkeypatch, tmp_path, token=None)
    assert login_monitor.daemon_headers() == {}


def test_check_account_sends_bearer(monkeypatch, tmp_path):
    _set_home(monkeypatch, tmp_path, token="tok-test-123")
    seen = []

    def fake_urlopen(req, timeout=None):
        seen.append(req)
        return FakeResp(b'{"success": true, "logged_in": true, "busy": false}')

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    ok, detail = login_monitor.check_account(8920, "agent-alpha")
    assert ok is True
    assert detail["kind"] == "ok"
    assert len(seen) == 1
    assert seen[0].get_header("Authorization") == "Bearer tok-test-123"


def test_check_account_no_header_without_token(monkeypatch, tmp_path):
    _set_home(monkeypatch, tmp_path, token=None)
    seen = []

    def fake_urlopen(req, timeout=None):
        seen.append(req)
        return FakeResp(b'{"success": true, "logged_in": true, "busy": false}')

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    ok, _ = login_monitor.check_account(8920, "agent-alpha")
    assert ok is True
    assert seen[0].get_header("Authorization") is None


def test_check_account_401_is_unauthorized(monkeypatch, tmp_path):
    _set_home(monkeypatch, tmp_path, token=None)

    def fake_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    ok, detail = login_monitor.check_account(8920, "agent-alpha")
    assert ok is False
    assert detail["kind"] == "unauthorized"
    assert detail["status"] == 401


def test_check_account_other_http_error_unchanged(monkeypatch, tmp_path):
    _set_home(monkeypatch, tmp_path, token=None)

    def fake_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 500, "Boom", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    ok, detail = login_monitor.check_account(8920, "agent-alpha")
    assert ok is False
    assert detail["kind"] == "http_error"
    assert detail["status"] == 500
