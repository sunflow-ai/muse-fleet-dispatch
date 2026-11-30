"""Tests for per-machine daemon routing.

Machines are configured in machines.json (see machines.example.json):
agent-gamma -> 198.51.100.11:8920 and agent-delta -> 198.51.100.12:8920
are served by remote daemons; agent-epsilon (extra machine, no side
chat) -> 198.51.100.13:8920; every other machine stays on the local
daemon (127.0.0.1:8920). All layers mocked — NEVER a real ssh call.
"""
import io
import json
import urllib.request

import common
import ctl
import history
import reconcile
import send


def test_daemon_base_mapping():
    assert common.daemon_base("agent-gamma") == "http://198.51.100.11:8920"
    assert common.daemon_base("agent-delta") == "http://198.51.100.12:8920"
    assert common.daemon_base("agent-epsilon") == "http://198.51.100.13:8920"
    for m in ("agent-alpha", "agent-beta"):
        assert common.daemon_base(m) == "http://127.0.0.1:8920"
    # Unknown machine falls back to the default daemon, never crashes.
    assert common.daemon_base("nope") == "http://127.0.0.1:8920"


def test_reconcile_script_routes_per_machine(monkeypatch):
    # The shared poll script (also used by verify-relay/verify-replies)
    # must route each machine to its own daemon.
    script = reconcile.ON_252_SCRIPT.replace("__REQUESTS_JSON__", "[]")
    assert "__BASES_JSON__" not in script
    assert "'agent-gamma': 'http://198.51.100.11:8920'" in script
    assert "'agent-delta': 'http://198.51.100.12:8920'" in script
    assert "'agent-epsilon': 'http://198.51.100.13:8920'" in script

    seen_urls = []

    class FakeResp:
        def __enter__(self):
            return io.BytesIO(b'{"success": true, "messages": []}')

        def __exit__(self, *exc):
            return False

    def fake_urlopen(url, timeout=None):
        # fetch() builds a Request (fix-02 bearer headers); unwrap to the URL.
        if isinstance(url, urllib.request.Request):
            seen_urls.append(url.full_url)
        else:
            seen_urls.append(url)
        return FakeResp()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    ns = {}
    exec(compile(script, "reconcile-script", "exec"), ns)
    ns["fetch"]("agent-gamma", None, 5)
    ns["fetch"]("agent-delta", None, 5)
    ns["fetch"]("agent-epsilon", None, 5)
    ns["fetch"]("agent-alpha", None, 5)
    assert seen_urls[0].startswith("http://198.51.100.11:8920/api/messages?machine_id=agent-gamma")
    assert seen_urls[1].startswith("http://198.51.100.12:8920/api/messages?machine_id=agent-delta")
    assert seen_urls[2].startswith("http://198.51.100.13:8920/api/messages?machine_id=agent-epsilon")
    assert seen_urls[3].startswith("http://127.0.0.1:8920/api/messages?machine_id=agent-alpha")


def test_send_script_uses_routed_base():
    assert "__BASE__" in send.ON_252_SCRIPT
    assert "127.0.0.1:8920" not in send.ON_252_SCRIPT
    script = send.ON_252_SCRIPT.replace(
        "__BASE__", repr(common.daemon_base("agent-gamma")))
    assert 'BASE = \'http://198.51.100.11:8920\'' in script


def test_history_script_uses_routed_base():
    assert "__BASE__" in history.ON_252_SCRIPT
    assert "127.0.0.1:8920" not in history.ON_252_SCRIPT
    script = history.ON_252_SCRIPT.replace(
        "__BASE__", repr(common.daemon_base("agent-beta")))
    assert 'BASE = \'http://127.0.0.1:8920\'' in script


def test_ctl_run_script_substitutes_base(monkeypatch):
    captured = {}

    def fake_run_on_252(script, timeout=120):
        captured["script"] = script
        return True, json.dumps({"status": "ok"}), "", ""

    monkeypatch.setattr(common, "run_on_252", fake_run_on_252)
    ctl.run_script("BASE = __BASE__", machine="agent-gamma")
    assert "http://198.51.100.11:8920" in captured["script"]
    ctl.run_script("BASE = __BASE__", machine="agent-delta")
    assert "http://198.51.100.12:8920" in captured["script"]
    ctl.run_script("BASE = __BASE__", machine="agent-epsilon")
    assert "http://198.51.100.13:8920" in captured["script"]
    # No machine: default daemon (old behaviour preserved).
    ctl.run_script("BASE = __BASE__")
    assert "http://127.0.0.1:8920" in captured["script"]
    assert "__BASE__" not in captured["script"]
