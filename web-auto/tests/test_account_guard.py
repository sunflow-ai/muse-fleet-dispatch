# -*- coding: utf-8 -*-
"""按需拉起防护回归测试：WEB_AUTO_SKIP_WARMUP 名单内的账号，controller daemon 任何
路径都不得初始化浏览器（2026-11-17 09:43 实证：/api/status 点名 hark 就在
controller 上拉起了 hark 浏览器，GPU 89% 空转）。用户原则「原创拉了就不能重复拉」。

防护分三层（见 daemon.py）：
  1. get_client 是唯一 choke point：创建前查名单，跳过账号抛
     AccountMigratedError，绝不构造 MeseeClient；
  2. 各 handler 前置检查：提前返回 409 + account_migrated，不进初始化；
  3. app 级异常 handler 兜底：漏掉检查的路径也不会变成 500/假成功。
"""
import asyncio
import json
import os
import sys
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

CUR_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CUR_DIR not in sys.path:
    sys.path.insert(0, CUR_DIR)

import daemon  # noqa: E402
from daemon import app  # noqa: E402

try:
    from web_client.models import SessionState
except ImportError:
    from mesee_client.models import SessionState

SKIP5 = frozenset({"hark", "agent-zeta", "agent-epsilon", "agent-gamma", "agent-delta"})


@pytest.fixture(autouse=True)
def _clean_daemon_state():
    """每测试前后清空模块级可变状态（clients 缓存、状态缓存、活动时间戳）。"""
    daemon.clients.clear()
    daemon._STATUS_CACHE.clear()
    daemon._account_birth_time.clear()
    daemon._account_last_active.clear()
    yield
    daemon.clients.clear()
    daemon._STATUS_CACHE.clear()
    daemon._account_birth_time.clear()
    daemon._account_last_active.clear()


def _skip(monkeypatch, skip_set):
    monkeypatch.setattr(daemon, "SKIP_WARMUP_ACCOUNTS", frozenset(skip_set))


def _fake_mesee_cls():
    """MeseeClient 构造器替身：返回一个可用的 mock 客户端，并记录构造次数。"""
    fake_client = MagicMock()
    fake_client.page.is_closed.return_value = False
    fake_cls = MagicMock(return_value=fake_client)
    return fake_cls, fake_client


def _patch_init(monkeypatch):
    """让 get_client 走到构造那一步时不依赖真实 machines.json/cookie 文件。"""
    monkeypatch.setattr(
        daemon, "_get_machine_config",
        lambda acc: {"cookie_file": "cookies/agent-alpha.txt", "url": "https://muse.ai"},
    )


# ---------------------------------------------------------------------------
# 判定函数：_is_migrated（复用启动预热同一 env/解析）
# ---------------------------------------------------------------------------

def test_is_migrated_uses_skip_list(monkeypatch):
    _skip(monkeypatch, SKIP5)
    assert daemon._is_migrated("hark") is True
    assert daemon._is_migrated("HARK") is True  # 大小写不敏感
    assert daemon._is_migrated("agent-zeta") is True
    assert daemon._is_migrated("agent-alpha") is False
    assert daemon._is_migrated("agent-beta") is False


def test_is_migrated_empty_skip_list_is_noop(monkeypatch):
    _skip(monkeypatch, frozenset())
    assert daemon._is_migrated("hark") is False
    assert daemon._is_migrated("agent-alpha") is False


# ---------------------------------------------------------------------------
# get_client：唯一 choke point
# ---------------------------------------------------------------------------

def test_get_client_refuses_skipped_account(monkeypatch):
    _skip(monkeypatch, SKIP5)
    fake_cls, _ = _fake_mesee_cls()
    with patch("daemon.MeseeClient", fake_cls):
        with pytest.raises(daemon.AccountMigratedError) as ei:
            daemon.get_client("hark")
    assert ei.value.account == "hark"
    assert "已迁移" in str(ei.value)
    fake_cls.assert_not_called()  # 绝不构造浏览器
    assert "hark" not in daemon.clients


def test_get_client_refuses_skipped_rebuild(monkeypatch):
    """缓存页面已死时也不重建：死客户端被弹出，但不构造新的。"""
    _skip(monkeypatch, SKIP5)
    dead = MagicMock()
    dead.page.is_closed.return_value = True
    daemon.clients["hark"] = dead
    fake_cls, _ = _fake_mesee_cls()
    with patch("daemon.MeseeClient", fake_cls):
        with pytest.raises(daemon.AccountMigratedError):
            daemon.get_client("hark")
    fake_cls.assert_not_called()
    assert "hark" not in daemon.clients  # 死客户端已被探活弹出


def test_get_client_returns_live_cached_client(monkeypatch):
    """已存在的缓存客户端仍可返回——返回不是初始化（语义 pin，旧代码也应通过）。"""
    _skip(monkeypatch, SKIP5)
    live = MagicMock()
    live.page.is_closed.return_value = False
    daemon.clients["hark"] = live
    fake_cls, _ = _fake_mesee_cls()
    with patch("daemon.MeseeClient", fake_cls):
        assert daemon.get_client("hark") is live
    fake_cls.assert_not_called()


def test_get_client_non_skipped_initializes(monkeypatch):
    _skip(monkeypatch, SKIP5)
    _patch_init(monkeypatch)
    fake_cls, fake_client = _fake_mesee_cls()
    with patch("daemon.MeseeClient", fake_cls):
        c = daemon.get_client("agent-alpha")
    assert c is fake_client
    fake_cls.assert_called_once()
    fake_client.start.assert_called_once()
    fake_client.navigate_if_needed.assert_called_once()
    assert daemon.clients["agent-alpha"] is fake_client


def test_get_client_empty_skip_list_initializes(monkeypatch):
    """空名单 = 旧行为：hark 也可正常初始化（盒子侧未设变量即此分支）。"""
    _skip(monkeypatch, frozenset())
    _patch_init(monkeypatch)
    fake_cls, fake_client = _fake_mesee_cls()
    with patch("daemon.MeseeClient", fake_cls):
        assert daemon.get_client("hark") is fake_client
    fake_cls.assert_called_once()
    assert daemon.clients["hark"] is fake_client


# ---------------------------------------------------------------------------
# HTTP 端点：已证实会触发的两条路径（status / messages）+ 其余初始化入口
# ---------------------------------------------------------------------------

def _assert_migrated(res):
    assert res.status_code == 409
    body = res.json()
    assert body["success"] is False
    assert body["error"] == "account_migrated"
    assert "已迁移" in body["detail"]
    assert body["machine_id"] == "hark"


def test_status_endpoint_rejects_migrated(monkeypatch):
    """09:43 实证路径：/api/status?machine_id=hark 曾在 controller 上拉起 hark 浏览器。"""
    _skip(monkeypatch, SKIP5)
    fake_cls, _ = _fake_mesee_cls()
    with patch("daemon.MeseeClient", fake_cls):
        tc = TestClient(app)
        res = tc.get("/api/status", params={"machine_id": "hark"})
    _assert_migrated(res)
    fake_cls.assert_not_called()
    assert "hark" not in daemon.clients


def test_messages_endpoint_rejects_migrated(monkeypatch):
    """第二条已证实路径：/api/messages?machine_id=hark 同样按需初始化。"""
    _skip(monkeypatch, SKIP5)
    fake_cls, _ = _fake_mesee_cls()
    with patch("daemon.MeseeClient", fake_cls):
        tc = TestClient(app)
        res = tc.get("/api/messages", params={"machine_id": "hark", "limit": 5})
    _assert_migrated(res)
    fake_cls.assert_not_called()
    assert "hark" not in daemon.clients


@pytest.mark.parametrize("path", [
    "/api/dom_dump",
    "/api/sidebar",
    "/api/screenshot",
    "/api/stream",
])
def test_get_endpoints_reject_migrated(monkeypatch, path):
    _skip(monkeypatch, SKIP5)
    fake_cls, _ = _fake_mesee_cls()
    with patch("daemon.MeseeClient", fake_cls):
        tc = TestClient(app)
        res = tc.get(path, params={"machine_id": "hark"})
    _assert_migrated(res)
    fake_cls.assert_not_called()
    assert "hark" not in daemon.clients


@pytest.mark.parametrize("path,body", [
    ("/api/eval", {"text": "1+1", "machine_id": "hark"}),
    ("/api/click", {"text": "发送", "machine_id": "hark"}),
    ("/api/download", {"url": "https://example.com/x.jpg", "machine_id": "hark"}),
])
def test_post_endpoints_reject_migrated(monkeypatch, path, body):
    _skip(monkeypatch, SKIP5)
    fake_cls, _ = _fake_mesee_cls()
    with patch("daemon.MeseeClient", fake_cls):
        tc = TestClient(app)
        res = tc.post(path, json=body)
    _assert_migrated(res)
    fake_cls.assert_not_called()
    assert "hark" not in daemon.clients


def test_chat_endpoint_rejects_migrated(monkeypatch):
    """发信入口：拒绝在建轮次之前，不污染 turn store，不启动冷启动任务。"""
    _skip(monkeypatch, SKIP5)
    fake_cls, _ = _fake_mesee_cls()
    with patch("daemon.MeseeClient", fake_cls):
        tc = TestClient(app)
        res = tc.post("/api/chat", json={
            "text": "hi", "machine_id": "hark",
            "client_msg_id": "guard-test-cid-1",
        })
    _assert_migrated(res)
    fake_cls.assert_not_called()
    assert "hark" not in daemon.clients
    assert daemon._turn_get("hark", "guard-test-cid-1") is None


def test_status_endpoint_non_skipped_still_works(monkeypatch):
    """非跳过账号不受影响（名单存在时 agent-alpha 仍正常返回 200）。"""
    _skip(monkeypatch, SKIP5)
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


def test_exception_handler_returns_409():
    """app 级兜底 handler 接线：漏掉前置检查的路径也能得到 409。"""
    resp = asyncio.run(daemon._account_migrated_handler(
        None, daemon.AccountMigratedError("hark")))
    assert resp.status_code == 409
    body = json.loads(resp.body.decode("utf-8"))
    assert body["error"] == "account_migrated"
    assert body["machine_id"] == "hark"
    assert "已迁移" in body["detail"]
