# -*- coding: utf-8 -*-
"""v2-core 状态机持久化与跨重启幂等去重测试 (Task 1.1 / Task 1.2 / Task 1.3)"""
import asyncio
import json
import os
import sys
import time
from unittest.mock import MagicMock, patch
import pytest
from fastapi.responses import JSONResponse

CUR_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CUR_DIR not in sys.path:
    sys.path.insert(0, CUR_DIR)

import daemon


def test_turn_persisted_and_restored_across_memory_clear():
    """测试轮次状态写入 SQLite WAL，内存清空后能完整读回"""
    machine = "agent-alpha"
    cid = "cid-persist-test-1"
    trace_id = "tr-test-1234"

    # 1. 创建 turn
    turn = daemon._turn_create(machine, cid, trace_id)
    assert turn["state"] == "queued"

    # 2. 应用并发布 sent 与 done 事件
    daemon._turn_publish(turn, {"type": "status", "status": "sent", "dom_msg_id": "dom-101"})
    daemon._turn_publish(turn, {"type": "done", "full_text": "hello persistent world", "buttons": ["b1"]})

    assert turn["state"] == "done"
    assert turn["_sent"] is True
    assert turn["text"] == "hello persistent world"

    # 3. 模拟 daemon 崩溃重启：彻底清空内存中的 _turns 字典
    daemon._turns.clear()
    daemon._turn_order.clear()
    assert (machine, cid) not in daemon._turns

    # 4. 从持久化层重载
    restored = daemon._turn_get(machine, cid)
    assert restored is not None
    assert restored["client_msg_id"] == cid
    assert restored["machine_id"] == machine
    assert restored["state"] == "done"
    assert restored["_sent"] is True
    assert restored["text"] == "hello persistent world"
    assert restored["buttons"] == ["b1"]
    assert restored["dom_msg_id"] == "dom-101"


def test_restart_idempotency_blocks_double_send():
    """测试重启后携同 cid 重发：被本地持久化层识别为 409，严禁二次调用底层发送"""
    machine = "agent-alpha"
    cid = "cid-double-send-guard"

    # 1. 模拟已完成的轮次写入
    turn = daemon._turn_create(machine, cid, "tr-prev")
    daemon._turn_publish(turn, {"type": "status", "status": "sent"})
    daemon._turn_publish(turn, {"type": "done", "full_text": "already completed"})

    # 2. 模拟重启：清空内存
    daemon._turns.clear()

    # 3. 构造重发请求
    req = daemon.ChatRequest(text="hi again", machine_id=machine, client_msg_id=cid)
    mock_client = MagicMock()

    # 4. 调用 chat_stream
    with patch("daemon.peek_client", return_value=mock_client):
        resp = asyncio.run(daemon.chat_stream(req))

    # 5. 断言直接阻断并返回 409，mock_client.stream_message 绝对未被调用
    assert isinstance(resp, JSONResponse)
    assert resp.status_code == 409
    data = json.loads(resp.body)
    assert data["detail"] == "duplicate client_msg_id"
    assert data["outcome"]["state"] == "done"
    assert data["outcome"]["text"] == "already completed"
    mock_client.stream_message.assert_not_called()


def test_dom_preflight_check():
    """测试发送前 DOM 物理预检：当页面已存在该气泡时识别并拦截"""
    mock_msg = MagicMock()
    mock_msg.role = "user"
    mock_msg.client_msg_id = "cid-dom-exist"
    mock_msg.text = "你：已有问题"
    mock_msg.id = "user-dom-id-99"

    mock_client = MagicMock()
    mock_client._last_eval_messages = [mock_msg]

    matched_id = daemon._check_dom_duplicate(mock_client, "已有问题", "cid-dom-exist")
    assert matched_id == "user-dom-id-99"

    # 测试未匹配场景
    assert daemon._check_dom_duplicate(mock_client, "全新问题", "cid-brand-new") is None


def test_rollback_flag_disables_persistence():
    """测试环境变量 WEB_AUTO_PERSISTENT_TURNS=0 时优雅回退至纯内存模式"""
    machine = "agent-alpha"
    cid = "cid-mem-only"
    with patch("daemon.PERSISTENT_TURNS", False):
        turn = daemon._turn_create(machine, cid, "tr-mem")
        daemon._turn_publish(turn, {"type": "done", "full_text": "in memory only"})
        daemon._turns.clear()
        # 内存清空后，因未持久化，_turn_get 应为 None
        assert daemon._turn_get(machine, cid) is None
