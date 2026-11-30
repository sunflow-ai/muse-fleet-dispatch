# -*- coding: utf-8 -*-
"""daemon 审计修复（2026-11-15）回归测试：SSE 心跳、interrupted 终结事件、
CORS 收紧、超时 done 的 truncated 标记、保温缓存合成消息去重、browser asyncio 导入。"""
import asyncio
import os
import sys
import time
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

CUR_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CUR_DIR not in sys.path:
    sys.path.insert(0, CUR_DIR)

import daemon  # noqa: E402
from web_client.client import WebClient  # noqa: E402
from web_client.models import Message, SessionState  # noqa: E402


# ---------------------------------------------------------------------------
# CORS：只放行工作台来源
# ---------------------------------------------------------------------------

def _status_client():
    mock_client = MagicMock()
    mock_client.get_session_state.return_value = SessionState(
        logged_in=True, has_input=True, url="https://example.com/", title="Mesee",
    )
    mock_client.is_locked = False
    mock_client.lock_reason = ""
    mock_client.is_rate_limited = False
    return mock_client


def test_cors_allows_workbench_origin_only():
    with patch("daemon.client", _status_client()):
        tc = TestClient(daemon.app)
        ok = tc.get("/api/status", headers={"Origin": "http://127.0.0.1:8899"})
        assert ok.status_code == 200
        assert ok.headers.get("access-control-allow-origin") == "http://127.0.0.1:8899"
        bad = tc.get("/api/status", headers={"Origin": "https://evil.example"})
        assert bad.status_code == 200
        assert "access-control-allow-origin" not in bad.headers


# ---------------------------------------------------------------------------
# SSE 流式测试：直接迭代 chat_stream 返回的 StreamingResponse.body_iterator
#
# 为什么不用任何 HTTP 传输层：
#   - httpx 0.28.1 的 ASGITransport 会把 StreamingResponse 整段缓冲，
#     aiter_lines() 直到 handler 返回才出数据（实测首行 ping t=0 吐出、
#     t=0.51 整段返回时才到）。
#   - Starlette 1.6.0 的 TestClient 同样整段缓冲：_TestClientTransport
#     的 handle_request 里 portal.call(self.app, ...) 会等整个 ASGI 调用
#     完成才返回 Response（body 全写进 BytesIO），stream() 只是事后
#     读缓冲——排队/阻塞类流式测试用它永远等不到第一行（实测 a_lines=[]）。
# 直接迭代 body_iterator 就是 uvicorn 对 StreamingResponse 做的事，
# 测的正是 event_generator 本身的行为（心跳、终结事件），不掺传输层。
# ---------------------------------------------------------------------------

class _BlockingFakeClient:
    """同步生成器 fake：吐一个 delta 后等打断信号，再吐一个尾事件。

    真实 stream_message 被打断后也会再吐一个 done；生产者看到 abort 已置位
    应改发 interrupted，而不是把尾事件原样放出去。
    """
    is_locked = False

    def stream_message(self, text, attachments=None, timeout_sec=None,
                       abort_event=None, client_msg_id=None):
        yield {"type": "delta", "text": "hello"}
        if abort_event is not None:
            abort_event.wait(timeout=10)
        yield {"type": "delta", "text": "more"}


async def _next_chunk(it, timeout=5.0):
    """读一截 SSE，超时或流结束返回 None（绝不无限等）。"""
    try:
        return await asyncio.wait_for(it.__anext__(), timeout=timeout)
    except (asyncio.TimeoutError, StopAsyncIteration):
        return None


def _shutdown_executor(machine):
    ex = daemon.account_executors.pop(machine, None)
    if ex is not None:
        ex.shutdown(wait=False)


async def _heartbeat_flow():
    lock = daemon.get_lock("hbtest")
    await lock.acquire()
    try:
        resp = await daemon.chat_stream(
            daemon.ChatRequest(text="hi", machine_id="hbtest", interrupt=False))
        it = resp.body_iterator
        got_ping = False
        try:
            deadline = time.time() + 5.0
            while time.time() < deadline:
                chunk = await _next_chunk(it, timeout=5.0)
                if chunk is None:
                    break
                if chunk.strip() == ": ping":
                    got_ping = True
                    break
        finally:
            # 排队中关流：等价于客户端断开，生成器在等锁处被取消
            await it.aclose()
        assert got_ping, "排队等锁时 5 秒内没收到 SSE 心跳"
    finally:
        if lock.locked():
            lock.release()


def test_chat_lock_wait_emits_heartbeat():
    """排队等锁时，event_generator 每 SSE_HEARTBEAT_SEC 发一条 `: ping`。"""
    fake = _BlockingFakeClient()
    with patch("daemon.peek_client", return_value=fake), \
            patch("daemon.SSE_HEARTBEAT_SEC", 0.05):
        asyncio.run(_heartbeat_flow())


async def _interrupted_flow():
    resp = await daemon.chat_stream(
        daemon.ChatRequest(text="hi", machine_id="inttest", interrupt=False))
    it = resp.body_iterator
    seen = []
    try:
        deadline = time.time() + 5.0
        while time.time() < deadline:
            chunk = await _next_chunk(it, timeout=5.0)
            if chunk is None:
                break
            seen.append(chunk)
            if '"delta"' in chunk:
                break
        assert any('"delta"' in s for s in seen), f"流没启动起来: {seen}"
        # 打断：直接置位该账号的 abort 事件——这正是 /api/interrupt 的核心动作
        ev = daemon.active_abort_events.get("inttest")
        assert ev is not None, "abort 事件未注册"
        ev.set()
        deadline = time.time() + 5.0
        while time.time() < deadline:
            chunk = await _next_chunk(it, timeout=5.0)
            if chunk is None:
                break
            seen.append(chunk)
            if any(t in chunk for t in ('"interrupted"', '"done"', '"error"')):
                break
        # 给后台泵任务一点时间走完 finally（放锁、清 abort 注册）
        await asyncio.sleep(0.3)
    finally:
        await it.aclose()
        _shutdown_executor("inttest")
    assert any('"interrupted"' in s for s in seen), seen
    assert not any('"more"' in s for s in seen), "打断后的事件不应再放出去"


def test_chat_interrupted_event():
    """打断后流以明确的 `interrupted` 终结事件结束，而不是静默 EOF；
    打断后才吐出的尾事件不应再放出去。"""
    with patch("daemon.peek_client", return_value=_BlockingFakeClient()):
        asyncio.run(_interrupted_flow())


# ---------------------------------------------------------------------------
# stream_message：超时退出的 done 带 truncated；保温缓存不重复追加已在 DOM 里的回复
# ---------------------------------------------------------------------------

def _stream_client():
    c = WebClient(cookies_file="fake.txt")
    mock_session = MagicMock()
    mock_page = MagicMock()
    mock_session.page = mock_page
    c.session = mock_session
    c.is_locked = False
    c.navigate_if_needed = MagicMock()
    c.send_message = MagicMock()
    c.capture_screenshot = MagicMock()
    return c, mock_page


def _poll_data(text, generating=True):
    return {"text": text, "buttons": [], "images": [], "files": [],
            "is_generating": generating, "is_thinking": generating,
            "has_active_task": False, "is_interim": False,
            "has_approval": False, "approval_question": "",
            "has_delivery_error": False, "delivery_error": ""}


def _eval_side_effect(poll_text):
    def _eval(js, *args):
        if args:
            return _poll_data(poll_text, generating=True)
        return {"users": [], "assts": [], "count": 0}
    return _eval


def test_stream_timeout_done_marked_truncated():
    c, page = _stream_client()
    page.evaluate.side_effect = _eval_side_effect("partial reply")
    events = list(c.stream_message("hi", timeout_sec=0.3, poll_interval=0.01))
    dones = [e for e in events if e.get("type") == "done"]
    assert len(dones) == 1
    assert dones[0]["full_text"] == "partial reply"
    assert dones[0].get("truncated") is True
    # 保温缓存照旧同步了本轮对话（无预存时追加）
    assert len(c._last_eval_messages) == 2
    assert c._last_eval_messages[-1].role == "assistant"
    assert c._last_eval_messages[-1].text == "partial reply"


def test_stream_timeout_does_not_duplicate_cached_reply():
    c, page = _stream_client()
    page.evaluate.side_effect = _eval_side_effect("partial reply")
    c._last_eval_messages = [
        Message(id="u1", role="user", text="你：hi", client_msg_id="cid-9"),
        Message(id="a1", role="assistant", text="partial reply"),
    ]
    events = list(c.stream_message("hi", client_msg_id="cid-9",
                                   timeout_sec=0.3, poll_interval=0.01))
    dones = [e for e in events if e.get("type") == "done"]
    assert len(dones) == 1 and dones[0].get("truncated") is True
    assts = [m for m in c._last_eval_messages
             if m.role == "assistant" and m.text == "partial reply"]
    assert len(assts) == 1, "DOM 已有的回复不应再追加一条合成消息"
    assert len(c._last_eval_messages) == 2


def test_stream_timeout_appends_when_dom_reply_is_shorter():
    # 流式文本比 DOM 长（DOM 刷新滞后）：追加补全，仍只追加一条
    c, page = _stream_client()
    page.evaluate.side_effect = _eval_side_effect("partial reply, continued")
    c._last_eval_messages = [
        Message(id="u1", role="user", text="你：hi", client_msg_id="cid-9"),
        Message(id="a1", role="assistant", text="partial reply"),
    ]
    list(c.stream_message("hi", client_msg_id="cid-9",
                          timeout_sec=0.3, poll_interval=0.01))
    assert len(c._last_eval_messages) == 3
    assert c._last_eval_messages[-1].text == "partial reply, continued"


# ---------------------------------------------------------------------------
# browser.py：asyncio 导入（之前漏引，两处 set_event_loop 都是 NameError 空转）
# ---------------------------------------------------------------------------

def test_browser_imports_asyncio():
    import web_client.browser as b
    assert hasattr(b, "asyncio")
