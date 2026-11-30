"""Tests for daemon bearer-token headers in bridge remote scripts (fix-02).

The embedded ON_252_SCRIPT / BASE_SNIPPET programs read the token from the
252 token file ~/.config/web-auto/token (ssh sessions don't carry env vars)
and send `Authorization: Bearer <token>`; without the file they send no
header (graceful degradation while daemons are fail-open).
"""
import io
import json
import urllib.request

import ctl
import history
import reconcile
import send


class FakeResp:
    def __init__(self, payload=b'{"success": true, "messages": []}'):
        self._payload = payload

    def __enter__(self):
        return io.BytesIO(self._payload)

    def __exit__(self, *exc):
        return False


def _capture(monkeypatch, tmp_path, token=None, sse=False):
    """Point HOME at tmp_path (optionally with a token file); capture Requests."""
    if token is not None:
        d = tmp_path / ".config" / "web-auto"
        d.mkdir(parents=True)
        (d / "token").write_text(token + "\n")
    monkeypatch.setenv("HOME", str(tmp_path))
    seen = []

    def fake_urlopen(req, timeout=None):
        seen.append(req)
        if sse and req.full_url.endswith("/api/chat"):
            return FakeResp(b'data: {"type": "done", "full_text": "hi"}\n')
        return FakeResp()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    return seen


def _auth_of(req):
    if isinstance(req, urllib.request.Request):
        return req.get_header("Authorization")
    return None


def _run_all_four_get_paths():
    """Exec all four embedded scripts' read paths (send without its main())."""
    script = reconcile.ON_252_SCRIPT.replace("__REQUESTS_JSON__", "[]")
    ns = {}
    exec(compile(script, "reconcile-script", "exec"), ns)
    ns["fetch"]("agent-alpha", None, 5)
    # history (fetches at exec: top-level code)
    hscript = (history.ON_252_SCRIPT.replace("__BASE__", repr("http://127.0.0.1:8920"))
               .replace("__MACHINE__", repr("agent-alpha")).replace("__LIMIT__", "10"))
    exec(compile(hscript, "history-script", "exec"), {})
    # ctl api (single point for all commands)
    cscript = ctl.BASE_SNIPPET.replace("__BASE__", repr("http://127.0.0.1:8920"))
    ns3 = {}
    exec(compile(cscript, "ctl-snippet", "exec"), ns3)
    ns3["api"]("GET", "/api/status?machine_id=agent-alpha")
    # send get_messages (strip the trailing module-level main() call)
    sscript = send.ON_252_SCRIPT.replace("__BASE__", repr("http://127.0.0.1:8920"))
    sscript = sscript.replace("__BODY_JSON__", "{}").replace("__TIMEOUT__", "30")
    sscript = sscript.replace("\nmain()\n", "\n")
    ns4 = {}
    exec(compile(sscript, "send-script", "exec"), ns4)
    ns4["get_messages"]("agent-alpha")


def test_token_header_sent_when_file_present(monkeypatch, tmp_path):
    seen = _capture(monkeypatch, tmp_path, token="tok-test-123")
    _run_all_four_get_paths()
    assert len(seen) == 4
    for req in seen:
        assert _auth_of(req) == "Bearer tok-test-123"


def test_no_header_when_file_absent(monkeypatch, tmp_path):
    seen = _capture(monkeypatch, tmp_path, token=None)
    _run_all_four_get_paths()
    assert len(seen) == 4
    for req in seen:
        assert _auth_of(req) is None


def test_send_main_posts_with_bearer(monkeypatch, tmp_path, capsys):
    """Full send path: POST /api/chat + history GET both carry the token."""
    seen = _capture(monkeypatch, tmp_path, token="tok-test-123", sse=True)
    sscript = send.ON_252_SCRIPT.replace("__BASE__", repr("http://127.0.0.1:8920"))
    body = {"machine_id": "agent-alpha", "text": "hi", "client_msg_id": "c1"}
    sscript = sscript.replace("__BODY_JSON__", json.dumps(body)).replace("__TIMEOUT__", "30")
    exec(compile(sscript, "send-script-main", "exec"), {})
    out = capsys.readouterr().out
    assert "ZZMARK" in out
    result = json.loads(out.strip().splitlines()[-1])
    assert result["outcome"] == "done"
    assert result["full_text"] == "hi"
    assert len(seen) == 2
    assert seen[0].full_url.endswith("/api/chat")
    assert seen[0].get_method() == "POST"
    assert _auth_of(seen[0]) == "Bearer tok-test-123"
    assert seen[1].full_url.endswith("/api/messages?machine_id=agent-alpha&limit=10")
    assert _auth_of(seen[1]) == "Bearer tok-test-123"
