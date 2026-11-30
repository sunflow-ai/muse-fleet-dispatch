# -*- coding: utf-8 -*-
"""挂载失败自动重试（P1-1）回归测试：daemon 侧决策、API 字段、重试循环。

P1-1 背景：预热验证失败时 client 只记一条 error 日志，daemon 照常报
「预热成功」+ logged_in:true、历史 0——静默死态。本轮修复：失败打标记
（_mount_ok=False + _mount_failed_at），/api/accounts 与 /api/health 暴露
mount_ok / mount_failed_at，后台循环在冷却后自动 recycle 重试（每小时
每账号最多 2 次），超限后停手、保持失败可见。
"""
import asyncio
import logging
import os
import sys
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

CUR_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CUR_DIR not in sys.path:
    sys.path.insert(0, CUR_DIR)

import daemon  # noqa: E402
from daemon import app  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_retry_state():
    """每测试前后清空重试预算与耗尽日志（模块级可变状态）。"""
    daemon._mount_retry_attempts.clear()
    daemon._mount_exhausted_logged.clear()
    yield
    daemon._mount_retry_attempts.clear()
    daemon._mount_exhausted_logged.clear()


def _failed_client(failed_at, checked=True):
    return SimpleNamespace(
        _mount_checked=checked, _mount_ok=False, _mount_failed_at=failed_at)


def _ok_client():
    return SimpleNamespace(
        _mount_checked=True, _mount_ok=True, _mount_failed_at=None)


# ---------------------------------------------------------------------------
# 决策函数：_mount_retry_decision
# ---------------------------------------------------------------------------

def test_decision_no_client():
    assert daemon._mount_retry_decision("agent-alpha", None) == (False, "no-client")


def test_decision_ok_when_mount_ok():
    assert daemon._mount_retry_decision("agent-alpha", _ok_client()) == (False, "ok")


def test_decision_ok_when_attrs_missing():
    # 旧对象无挂载属性：getattr 默认 fail-open 为 ok。
    assert daemon._mount_retry_decision("agent-alpha", SimpleNamespace()) == (False, "ok")


def test_decision_no_timestamp():
    c = SimpleNamespace(_mount_ok=False, _mount_failed_at=None)
    assert daemon._mount_retry_decision("agent-alpha", c) == (False, "no-timestamp")


def test_decision_cooling():
    now = time.time()
    c = _failed_client(now - 10)
    assert daemon._mount_retry_decision("agent-alpha", c, now) == (False, "cooling")


def test_decision_retry_after_delay():
    now = time.time()
    c = _failed_client(now - 120)
    assert daemon._mount_retry_decision("agent-alpha", c, now) == (True, "retry")


def test_decision_exhausted_at_cap():
    now = time.time()
    daemon._mount_retry_attempts["agent-alpha"] = [now - 100, now - 200]
    c = _failed_client(now - 120)
    assert daemon._mount_retry_decision("agent-alpha", c, now) == (False, "exhausted")


def test_decision_old_attempts_expire():
    now = time.time()
    daemon._mount_retry_attempts["agent-alpha"] = [now - 4000, now - 100]
    c = _failed_client(now - 120)
    assert daemon._mount_retry_decision("agent-alpha", c, now) == (True, "retry")


# ---------------------------------------------------------------------------
# API 字段：_mount_fields
# ---------------------------------------------------------------------------

def test_mount_fields_no_client():
    assert daemon._mount_fields(None) == (None, None)


def test_mount_fields_unchecked():
    c = SimpleNamespace(_mount_checked=False, _mount_ok=True, _mount_failed_at=None)
    assert daemon._mount_fields(c) == (None, None)


def test_mount_fields_ok():
    assert daemon._mount_fields(_ok_client()) == (True, None)


def test_mount_fields_failed():
    c = _failed_client(1234567.0)
    assert daemon._mount_fields(c) == (False, 1234567.0)


# ---------------------------------------------------------------------------
# API 字段：/api/accounts 与 /api/health 真实响应
# ---------------------------------------------------------------------------

def _api_fake_client():
    """能过 _page_alive 与登录探测的 fake 客户端（挂载失败态）。"""
    fake_page = SimpleNamespace(is_closed=lambda: False)
    fake_session = SimpleNamespace(_page=fake_page)
    return SimpleNamespace(
        session=fake_session,
        _mount_checked=True, _mount_ok=False, _mount_failed_at=1234567.0,
        _last_logged_in=True,
        is_logged_in=lambda: True,
    )


def test_accounts_endpoint_exposes_mount_fields():
    with patch("daemon.clients", {"agent-alpha": _api_fake_client()}):
        tc = TestClient(app)
        res = tc.get("/api/accounts")
    assert res.status_code == 200
    data = res.json()
    assert data["success"] is True
    by_id = {a["id"]: a for a in data["accounts"]}
    assert by_id["agent-alpha"]["mount_ok"] is False
    assert by_id["agent-alpha"]["mount_failed_at"] == 1234567.0
    # 无客户端的账号：未知不冒充已知。
    assert by_id["hark"]["mount_ok"] is None
    assert by_id["hark"]["mount_failed_at"] is None


def test_health_endpoint_exposes_mount_fields():
    with patch("daemon.clients", {"agent-alpha": _api_fake_client()}):
        tc = TestClient(app)
        res = tc.get("/api/health")
    assert res.status_code == 200
    status = res.json()["account_status"]
    assert status["agent-alpha"]["mount_ok"] is False
    assert status["agent-alpha"]["mount_failed_at"] == 1234567.0
    assert status["hark"]["mount_ok"] is None
    assert status["hark"]["mount_failed_at"] is None


# ---------------------------------------------------------------------------
# 重试循环：_mount_retry_once
# ---------------------------------------------------------------------------

def _run_once(now=None):
    asyncio.run(daemon._mount_retry_once(now))


def test_retry_once_recycles_failed_client():
    now = time.time()
    c = _failed_client(now - 120)
    with patch("daemon.clients", {"agent-alpha": c}), \
            patch("daemon.recycle_account", new=AsyncMock(return_value=True)) as rec:
        _run_once(now)
    rec.assert_awaited_once_with("agent-alpha", reason="mount_failed_auto")
    attempts = daemon._mount_retry_attempts.get("agent-alpha", [])
    assert len(attempts) == 1


def test_retry_once_stops_at_cap_then_logs_once(caplog):
    # 预算已用 1 次 → 本轮重试（第 2 次）→ 再一轮即超限停手，只记一次 warning。
    now = time.time()
    daemon._mount_retry_attempts["agent-alpha"] = [now - 100]
    c = _failed_client(now - 120)
    with patch("daemon.clients", {"agent-alpha": c}), \
            patch("daemon.recycle_account", new=AsyncMock(return_value=True)) as rec:
        _run_once(now)
        assert rec.await_count == 1
        assert len(daemon._mount_retry_attempts["agent-alpha"]) == 2
        with caplog.at_level(logging.WARNING, logger="web_auto_daemon"):
            _run_once(now)
            _run_once(now)
        assert rec.await_count == 1  # 超限后不再 recycle
    warns = [r.message for r in caplog.records
             if r.levelname == "WARNING" and "已达上限" in r.message]
    assert len(warns) == 1  # 同一轮失败只记一次


def test_retry_once_failed_recycle_consumes_no_budget():
    now = time.time()
    c = _failed_client(now - 120)
    with patch("daemon.clients", {"agent-alpha": c}), \
            patch("daemon.recycle_account", new=AsyncMock(return_value=False)):
        _run_once(now)
    assert daemon._mount_retry_attempts.get("agent-alpha", []) == []


def test_retry_once_skips_healthy_and_cooling():
    now = time.time()
    clients = {
        "agent-alpha": _ok_client(),
        "agent-beta": _failed_client(now - 10),  # 冷却中
    }
    with patch("daemon.clients", clients), \
            patch("daemon.recycle_account", new=AsyncMock(return_value=True)) as rec:
        _run_once(now)
    rec.assert_not_awaited()
