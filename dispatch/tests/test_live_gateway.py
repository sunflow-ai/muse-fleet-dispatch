# -*- coding: utf-8 -*-
import pytest
from dispatch.server import live_gateway

def test_live_gateway_normalize_mid():
    assert live_gateway.normalize_mid("agent-alpha") == "agent-alpha"
    assert live_gateway.normalize_mid(None) == "agent-alpha"
    assert live_gateway.normalize_mid("agent-zeta") == "agent-zeta"
    assert live_gateway.normalize_mid("hark") == "hark"
    assert live_gateway.normalize_mid("") == "agent-alpha"

def test_live_gateway_target_url():
    url = live_gateway.get_daemon_url("/api/messages?machine_id=agent-alpha")
    assert url == "http://127.0.0.1:8920/api/messages?machine_id=agent-alpha"
    # Migrated machines route to their InstaBox tunnel ports.
    assert live_gateway.get_daemon_url("/api/messages", "agent-gamma") == "http://198.51.100.11:8920/api/messages"
    assert live_gateway.get_daemon_url("/api/messages", "agent-delta") == "http://198.51.100.11:8920/api/messages"
    assert live_gateway.get_daemon_url("/api/messages", "hark") == "http://198.51.100.12:8920/api/messages"
    assert live_gateway.get_daemon_url("/api/messages", "HARK") == "http://198.51.100.12:8920/api/messages"
    assert live_gateway.get_daemon_url("/api/messages", "agent-zeta") == "http://198.51.100.13:8920/api/messages"
    assert live_gateway.get_daemon_url("/api/messages", "agent-epsilon") == "http://198.51.100.13:8920/api/messages"
    assert live_gateway.get_daemon_url("/api/messages") == "http://127.0.0.1:8920/api/messages"

def test_live_gateway_route_matching():
    matched, mid, action = live_gateway.match_live_route("/live/agent-alpha/history")
    assert matched is True
    assert mid == "agent-alpha"
    assert action == "history"

    matched, mid, action = live_gateway.match_live_route("/live/agent-gamma/stream")
    assert matched is True
    assert mid == "agent-gamma"
    assert action == "stream"

    matched, mid, action = live_gateway.match_live_route("/other/path")
    assert matched is False
    assert mid == ""
    assert action == ""

from unittest.mock import MagicMock, patch

def test_live_gateway_history_zero_sql_invariants():
    from dispatch.server import live_gateway
    mock_h = MagicMock()
    fake_json = b'{"success": true, "machine_id": "agent-alpha", "messages": [{"id": "1", "role": "user", "text": "hi"}]}'
    mock_resp = MagicMock()
    mock_resp.read.return_value = fake_json
    mock_resp.__enter__.return_value = mock_resp

    with patch("urllib.request.urlopen", return_value=mock_resp), \
         patch("dispatch.server.db._db") as mock_db:
        live_gateway.handle_history(mock_h, "agent-alpha")
        # Invariant: Must NOT query or update database
        mock_db.assert_not_called()
        # Verify response was written
        mock_h.wfile.write.assert_called_once()

def test_routes_handle_rest_live_get():
    from dispatch.server import routes
    mock_h = MagicMock()
    mock_h.path = "/api/v1/dispatch/live/agent-alpha/history"
    mock_h.headers = {"X-WB-Key": "test"}

    with patch("dispatch.server.routes._actor", return_value=("admin", None)), \
         patch("dispatch.server.live_gateway.handle_history") as mock_hist:
        routes.handle_rest(mock_h, "GET", "/api/v1/dispatch/live/agent-alpha/history")
        mock_hist.assert_called_once_with(mock_h, "agent-alpha")

def test_routes_handle_rest_live_unauthed_returns_401():
    from dispatch.server import routes
    mock_h = MagicMock()
    mock_h.path = "/api/v1/dispatch/live/agent-alpha/history"
    mock_h.headers = {}

    with patch("dispatch.server.routes._actor", return_value=("none", None)):
        routes.handle_rest(mock_h, "GET", "/api/v1/dispatch/live/agent-alpha/history")
        # Should call D._err with 401
        mock_h.send_response.assert_called_with(401)


# ---- 直通附件：id -> 服务器路径（2026-11-14） ----
import hashlib as _hl
import json as _json
import os as _os
import time as _time


def _ready_file(name="报告.pdf", data=b"%PDF-1.4 test"):
    from dispatch.server import db as D, files as F
    sha = _hl.sha256(data).hexdigest()
    blob = F._blob(sha)
    _os.makedirs(_os.path.dirname(blob), exist_ok=True)
    with open(blob, "wb") as f:
        f.write(data)
    fid = "f_" + sha[:16]
    c = D._db()
    c.execute("INSERT INTO files(id, turn_id, sha256, size, name, mime, kind, status, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
              (fid, "t_x", sha, len(data), name, "application/pdf", "pdf", "ready", _time.time()))
    c.commit()
    c.close()
    return fid, data


def test_live_paths_resolves_ready_file_with_original_name():
    from dispatch.server import files as F
    fid, data = _ready_file()
    paths = F.live_paths([fid, {"id": fid}])
    assert len(paths) == 1
    assert paths[0].endswith(_os.path.join("live", fid, "报告.pdf"))
    assert open(paths[0], "rb").read() == data


def test_live_paths_rejects_raw_path_unknown_and_too_many():
    from dispatch.server import files as F
    with pytest.raises(ValueError):
        F.live_paths(["/etc/passwd"])
    with pytest.raises(LookupError):
        F.live_paths(["f_" + "0" * 16])
    with pytest.raises(ValueError):
        F.live_paths(["f_%016x" % i for i in range(11)])
    with pytest.raises(ValueError):
        F.live_paths("f_" + "0" * 16)


def test_handle_input_passes_resolved_paths_to_daemon():
    fid, _ = _ready_file(name="notes.md", data=b"# hi\n")
    h = MagicMock()
    resp = MagicMock()
    resp.__iter__.return_value = iter([b'data: {"type":"done"}\n'])
    with patch("dispatch.server.live_gateway.urllib.request.urlopen", return_value=resp) as uo:
        live_gateway.handle_input(h, "agent-gamma", {"text": "看附件", "attachments": [fid]})
    chat = [c for c in uo.call_args_list if c.args[0].full_url.endswith("/api/chat")][0]
    sent = _json.loads(chat.args[0].data)
    assert len(sent["attachments"]) == 1 and sent["attachments"][0].endswith("notes.md")
    h.send_response.assert_called_with(200)


def test_handle_input_rejects_bad_attachment_without_calling_daemon():
    h = MagicMock()
    with patch("dispatch.server.live_gateway.urllib.request.urlopen") as uo:
        live_gateway.handle_input(h, "agent-gamma", {"text": "x", "attachments": ["/tmp/evil"]})
    uo.assert_not_called()
    h.send_response.assert_called_with(400)
