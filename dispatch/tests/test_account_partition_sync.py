# -*- coding: utf-8 -*-
"""账号级串行单调队列与 2 小时冷却感知同步测试 (Task 2.1 / 2.2 / 2.3)"""
import time
from unittest.mock import MagicMock, patch
import pytest

from dispatch.server import db as D
from dispatch.server import web_daemon
from dispatch.server import instabox_fleet
from dispatch.server import threads


def test_cooldown_suspends_dispatch_keeps_turn_queued():
    """测试账号处于冷却中时：任务保持在 queued 状态，不强行向远端建连"""
    mid = "test-cool-box"
    thread_id = "th-cool-1"
    now = D._now()

    with D._LOCK:
        c = D._db()
        try:
            c.execute(
                "INSERT OR REPLACE INTO machines(id, display_name, token_hash, created_at, revoked) VALUES (?, ?, ?, ?, ?)",
                (mid, mid, "fake", now, 0),
            )
            tid = f"t-cool-{int(now * 1000)}"
            c.execute(
                "INSERT INTO turns (id, thread_id, machine_id, title, prompt, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (tid, thread_id, mid, "冷却测试标题", "冷却测试消息", "queued", now),
            )
            c.commit()
        finally:
            c.close()

    # Mock is_machine_cooling 返回冷却中（剩余 3600 秒）
    with patch("dispatch.server.instabox_fleet.is_machine_cooling", return_value=(True, 3600, "18:00")), \
         patch("dispatch.server.web_daemon.daemon_url") as mock_url:
        web_daemon.dispatch_chat_streaming(tid, mid, "冷却测试消息", thread_id)
        # 不应向任何 daemon URL 发送请求
        mock_url.assert_not_called()

    # 验证数据库中该轮次依然安全保存在 queued 态，未被误标记或丢弃
    with D._LOCK:
        c = D._db()
        try:
            r = c.execute("SELECT status FROM turns WHERE id=?", (tid,)).fetchone()
            assert r["status"] == "queued"
            c.execute("DELETE FROM turns WHERE id=?", (tid,))
            c.execute("DELETE FROM machines WHERE id=?", (mid,))
            c.commit()
        finally:
            c.close()


def test_cooldown_expiration_and_reconnect_handshake_triggers_queue():
    """测试冷却结束或断联恢复握手：自动按 FIFO 单调触发下一条排队任务"""
    mid = "test-recover-box"
    thread_id = "th-rec-1"
    now = D._now()

    with D._LOCK:
        c = D._db()
        try:
            c.execute(
                "INSERT OR REPLACE INTO machines(id, display_name, token_hash, created_at, revoked) VALUES (?, ?, ?, ?, ?)",
                (mid, mid, "fake", now, 0),
            )
            tid1 = f"t-rec-1-{int(now * 1000)}"
            tid2 = f"t-rec-2-{int(now * 1000)}"
            # 按先后顺序排队两条
            c.execute(
                "INSERT INTO turns (id, thread_id, machine_id, title, prompt, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (tid1, thread_id, mid, "标题1", "排队第一条", "queued", now - 10),
            )
            c.execute(
                "INSERT INTO turns (id, thread_id, machine_id, title, prompt, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (tid2, thread_id, mid, "标题2", "排队第二条", "queued", now - 5),
            )
            c.commit()
        finally:
            c.close()

    try:
        # 模拟冷却结束并握手重同步
        with patch("dispatch.server.instabox_fleet.is_machine_cooling", return_value=(False, None, None)), \
             patch("dispatch.server.web_daemon.dispatch_chat_streaming") as mock_dispatch:
            res = web_daemon.reconcile_machine_on_reconnect(mid)
            assert res["success"] is True
            assert res["cooling"] is False
            assert res["next_triggered"] is True
            # 必须严格按 FIFO（最早的 tid1）优先触发
            mock_dispatch.assert_called_once_with(tid1, mid, "排队第一条", thread_id)
    finally:
        with D._LOCK:
            c = D._db()
            try:
                c.execute("DELETE FROM turns WHERE id IN (?, ?)", (tid1, tid2))
                c.execute("DELETE FROM machines WHERE id=?", (mid,))
                c.commit()
            finally:
                c.close()


def test_daemon_status_includes_cooldown_metadata():
    """测试 /daemon/status 响应中注入冷却元数据字段"""
    mid = "test-meta-box"
    with patch("dispatch.server.web_daemon.get_daemon_status", return_value={"success": True, "busy": False}), \
         patch("dispatch.server.instabox_fleet.is_machine_cooling", return_value=(True, 1800, "18:30")):
        from dispatch.server import routes
        class DummyHandler:
            headers = {"Cookie": "session=dummy"}
            path = f"/api/v1/dispatch/daemon/status?machine_id={mid}"
            def send_response(self, code): self.code = code
            def send_header(self, k, v): pass
            def end_headers(self): pass
            wfile = MagicMock()
        h = DummyHandler()
        with patch.object(routes, "_actor", return_value=("admin", "admin")):
            routes.handle_rest(h, "GET", "/api/v1/dispatch/daemon/status")
            calls = h.wfile.write.call_args_list
            assert len(calls) > 0
            import json
            body = json.loads(calls[0][0][0].decode("utf-8"))
            assert body["cooling"] is True
            assert body["cooling_remaining_seconds"] == 1800
            assert body["cooling_until"] == "18:30"
