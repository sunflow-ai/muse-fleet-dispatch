# -*- coding: utf-8 -*-
"""Test that stream_message does not hang when text length shrinks or fluctuates."""
import os
import sys
import time
from unittest.mock import MagicMock, patch

CUR_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CUR_DIR not in sys.path:
    sys.path.insert(0, CUR_DIR)

try:
    from web_client.client import WebClient as MeseeClient
except ImportError:
    from mesee_client.client import MeseeClient


def test_stream_message_handles_text_shrink():
    client = MeseeClient(cookies_file="fake.txt")
    mock_session = MagicMock()
    mock_page = MagicMock()
    mock_session.page = mock_page
    client.session = mock_session
    client.is_locked = False

    # Mock navigate_if_needed
    client.navigate_if_needed = MagicMock()
    client.send_message = MagicMock()
    client.capture_screenshot = MagicMock()

    # 按 JS 内容分派（不用调用计数：stream_message 在发送前会多调一次
    # get_messages 做 N8 基线抓取，计数分派会被它打乱，751→750 的收缩场景
    # 就测不到了）。三段 JS 各有唯一标记：prev_info 含 assts.push、
    # get_messages 含 resList、轮询含 prevUsers。
    call_idx = [0]
    text_751 = "A" * 750 + "\n"
    text_750 = "A" * 750

    def mock_evaluate(expr, *args):
        if "assts.push" in expr:
            return {"users": [], "assts": [], "count": 0}
        if "resList" in expr:
            return []  # N8 发送前基线：页面暂无消息

        call_idx[0] += 1
        if call_idx[0] == 1:
            return {
                "count": 1,
                "text": text_751,
                "buttons": [],
                "approval_question": "",
                "images": [],
                "files": [],
                "is_generating": True,
                "is_thinking": False,
                "has_active_task": False,
                "is_interim": False,
                "has_approval": False,
            }
        else:
            return {
                "count": 1,
                "text": text_750,
                "buttons": [],
                "approval_question": "",
                "images": [],
                "files": [],
                "is_generating": False,
                "is_thinking": False,
                "has_active_task": False,
                "is_interim": False,
                "has_approval": False,
            }

    mock_page.evaluate.side_effect = mock_evaluate

    events = []
    # Set MIN_STABLE_SEC effectively short by polling with short interval and timeout_sec limit
    start_t = time.time()
    for ev in client.stream_message("hello", timeout_sec=2, poll_interval=0.01, min_stable_sec=0.05):
        events.append(ev)
        if ev.get("type") == "done":
            break

    # Must have completed with a 'done' event, NOT timed out with loop hanging
    types = [e.get("type") for e in events]
    assert "done" in types, f"Expected 'done' in events, got: {types}"
    done_ev = [e for e in events if e.get("type") == "done"][0]
    assert done_ev["full_text"] == text_750


def test_stream_message_abort_event():
    import threading

    client = MeseeClient(cookies_file="fake.txt")
    mock_session = MagicMock()
    mock_page = MagicMock()
    mock_session.page = mock_page
    client.session = mock_session
    client.is_locked = False

    client.navigate_if_needed = MagicMock()
    client.send_message = MagicMock()
    client.capture_screenshot = MagicMock()

    # D1：stop_generation 现会在点击后验证生成态，mock 须按 JS 内容分派
    #（与上一个测试同款做法）：点击 JS 含 isStopGenBtn → True；
    # JS_STOP_GEN_VISIBLE 默认 → False（页面已退出生成态，打断确认）。
    def mock_evaluate(expr, *args):
        if "assts.push" in expr:
            return {"users": [], "assts": [], "count": 0}
        if "resList" in expr:
            return []
        if "prevUsers" in expr:
            return {
                "count": 0,
                "text": "",
                "buttons": [],
                "approval_question": "",
                "images": [],
                "files": [],
                "is_generating": True,
                "is_thinking": True,
                "has_active_task": False,
                "is_interim": False,
                "has_approval": False,
            }
        # 点击 JS 含 isStopGenBtn → True；JS_STOP_GEN_VISIBLE → False（已停）。
        return "isStopGenBtn" in expr

    mock_page.evaluate.side_effect = mock_evaluate

    abort_ev = threading.Event()
    # Trigger abort after 50ms
    threading.Timer(0.05, abort_ev.set).start()

    start_t = time.time()
    events = []
    for ev in client.stream_message("hello", timeout_sec=10, poll_interval=0.01, abort_event=abort_ev):
        events.append(ev)

    elapsed = time.time() - start_t
    assert elapsed < 1.0, f"Expected fast abort, took {elapsed}s"
    assert abort_ev.is_set()

