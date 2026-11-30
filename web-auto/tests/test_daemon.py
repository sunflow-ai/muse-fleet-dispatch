# -*- coding: utf-8 -*-
"""Daemon 接口与流式契约单元测试"""
import json
import pytest
from unittest.mock import MagicMock, patch
from fastapi.testclient import TestClient

import os
import sys

CUR_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CUR_DIR not in sys.path:
    sys.path.insert(0, CUR_DIR)

from daemon import app, client
try:
    from web_client.models import SessionState, Message
except ImportError:
    from mesee_client.models import SessionState, Message


def test_status_endpoint():
    mock_client = MagicMock()
    mock_client.get_session_state.return_value = SessionState(
        logged_in=True,
        has_input=True,
        url="https://example.com/",
        title="Mesee",
    )
    mock_client.is_locked = False
    mock_client.lock_reason = ""
    mock_client.is_rate_limited = False

    with patch("daemon.client", mock_client):
        tc = TestClient(app)
        res = tc.get("/api/status")
        assert res.status_code == 200
        data = res.json()
        assert data["success"] is True
        assert data["logged_in"] is True
        assert data["url"] == "https://example.com/"


def test_screenshot_endpoint():
    mock_client = MagicMock()
    mock_client.page.screenshot.return_value = b"\xff\xd8\xff\xe0\x00\x10JFIF"
    mock_client.session._page.is_closed.return_value = False

    with patch("daemon.client", mock_client):
        tc = TestClient(app)
        res = tc.get("/api/screenshot")
        assert res.status_code == 200
        assert res.headers["content-type"] == "image/jpeg"
        assert res.content.startswith(b"\xff\xd8")


def test_click_endpoint_success():
    mock_client = MagicMock()
    mock_client.click_action.return_value = True

    with patch("daemon.client", mock_client):
        tc = TestClient(app)
        res = tc.post("/api/click", json={"text": "确认"})
        assert res.status_code == 200
        assert res.json()["success"] is True
        assert res.json()["clicked"] == "确认"


def test_click_endpoint_not_found():
    mock_client = MagicMock()
    mock_client.click_action.return_value = False

    with patch("daemon.client", mock_client):
        tc = TestClient(app)
        res = tc.post("/api/click", json={"text": "不存在的按钮"})
        assert res.status_code == 404


def test_download_endpoint():
    mock_client = MagicMock()
    mock_client.download_media.return_value = "/tmp/downloaded_image.png"

    with patch("daemon.client", mock_client):
        tc = TestClient(app)
        res = tc.post("/api/download", json={"url": "https://example.com/test.png", "output_path": "/tmp/downloaded_image.png"})
        assert res.status_code == 200
        assert res.json()["success"] is True
        assert res.json()["saved_path"] == "/tmp/downloaded_image.png"


def test_download_endpoint_path_traversal_blocked():
    mock_client = MagicMock()

    with patch("daemon.client", mock_client):
        tc = TestClient(app)
        res = tc.post("/api/download", json={"url": "https://example.com/test.png", "output_path": "/etc/cron.d/malicious"})
        assert res.status_code == 400
        assert "Disallowed" in res.json()["detail"]


def test_messages_with_media():
    mock_client = MagicMock()
    msg = Message(
        id="msg-1",
        role="assistant",
        text="Here is your report",
        images=[{"src": "https://example.com/img.png", "alt": "Chart"}],
        files=[{"name": "report.pdf", "url": "https://example.com/report.pdf"}],
    )
    mock_client.get_messages.return_value = [msg]

    with patch("daemon.client", mock_client):
        tc = TestClient(app)
        res = tc.get("/api/messages?limit=1")
        assert res.status_code == 200
        data = res.json()
        assert data["success"] is True
        assert len(data["messages"]) == 1
        m0 = data["messages"][0]
        assert len(m0["images"]) == 1
        assert m0["images"][0]["src"] == "https://example.com/img.png"
        assert len(m0["files"]) == 1
        assert m0["files"][0]["name"] == "report.pdf"


def test_status_endpoint_reports_uptime_and_idle():
    mock_client = MagicMock()
    mock_client.get_session_state.return_value = SessionState(
        logged_in=True,
        has_input=True,
        url="https://example.com/",
        title="Mesee",
    )
    mock_client.is_locked = False
    mock_client.lock_reason = ""
    mock_client.is_rate_limited = False

    with patch("daemon.client", mock_client):
        tc = TestClient(app)
        res = tc.get("/api/status")
        assert res.status_code == 200
        data = res.json()
        assert "uptime_sec" in data
        assert "idle_sec" in data


def test_recycle_endpoint():
    mock_client = MagicMock()
    with patch("daemon.clients", {"agent-alpha": mock_client}):
        tc = TestClient(app)
        res = tc.post("/api/recycle", json={"account": "agent-alpha", "reason": "test_recycle"})
        assert res.status_code == 200
        data = res.json()
        assert data["success"] is True
        assert data["account"] == "agent-alpha"
        mock_client.close.assert_called_once()


def test_accounts_endpoint_ssot():
    from daemon import _load_machines_config, _get_machine_config, _get_configured_account_ids
    cfg = _load_machines_config()
    assert isinstance(cfg, dict)
    assert "machines" in cfg
    machine_ids = [m["id"] for m in cfg["machines"]]
    assert "hark" in machine_ids
    assert "agent-alpha" in machine_ids
    
    hark_cfg = _get_machine_config("hark")
    assert hark_cfg is not None
    assert hark_cfg.get("platform") == "hark"
    assert hark_cfg.get("cookie_file") == "cookies/hark.txt"
    
    accs = _get_configured_account_ids()
    assert "hark" in accs
    assert "agent-alpha" in accs
    
    tc = TestClient(app)
    res = tc.get("/api/accounts")
    assert res.status_code == 200
    data = res.json()
    assert data["success"] is True
    acc_ids = [a["id"] for a in data["accounts"]]
    assert "hark" in acc_ids
    assert "agent-alpha" in acc_ids


def test_warmup_accounts_skips_migrated():
    """WEB_AUTO_SKIP_WARMUP 语义：已迁移的 5 台跳过，agent-alpha/agent-beta 仍预热。"""
    from daemon import _warmup_accounts

    configured = ["agent-alpha", "agent-zeta", "hark", "agent-gamma",
                  "agent-epsilon", "agent-beta", "agent-delta"]
    skip = {"agent-zeta", "agent-epsilon", "hark", "agent-gamma", "agent-delta"}
    assert _warmup_accounts(configured, skip) == ["agent-alpha", "agent-beta"]


def test_warmup_accounts_empty_skip_keeps_all(monkeypatch):
    """跳过集为空时行为与旧版一致：全部预热。"""
    import daemon
    from daemon import _warmup_accounts

    monkeypatch.setattr(daemon, "SKIP_WARMUP_ACCOUNTS", frozenset())
    configured = ["agent-alpha", "agent-zeta", "agent-beta"]
    assert _warmup_accounts(configured) == configured
    assert _warmup_accounts(configured, set()) == configured


def test_warmup_accounts_case_insensitive_and_order():
    """比较大小写不敏感，返回顺序与输入一致。"""
    from daemon import _warmup_accounts

    assert _warmup_accounts(["AgentAlpha", "AGENT-ZETA", "agent-beta"], {"agent-zeta"}) == [
        "AgentAlpha",
        "agent-beta",
    ]
