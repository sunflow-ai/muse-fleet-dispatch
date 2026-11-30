# -*- coding: utf-8 -*-
"""v2-core (A1) daemon 测试：/api/health、轮次状态与重连、SSE 回执/终结事件、
有界等待（锁等待/冷启动）、trace 传播、点击验证、N8 陈旧文本防线、
delivered_match 送达回执，以及评审探针回归（A1-REVIEW P-A…P-G：
终结保证、srv- 回退、lockwait 断开丢弃、locked 423、trace 清洗、点击接线、冷启动失败 code）。

约定（与 test_daemon_audit_fixes.py 相同）：
- 流式测试直接迭代 StreamingResponse.body_iterator，不走 HTTP 传输层
  （TestClient/httpx 会整段缓冲，排队与阻塞类行为测不到）。
- 每个流式测试用独立 machine_id，跑完 _shutdown_executor 清执行线程。
- 不碰生产 daemon：全部用 fake 客户端与 patch，不起真实浏览器。
"""
import asyncio
import io
import json
import logging
import os
import re
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

CUR_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CUR_DIR not in sys.path:
    sys.path.insert(0, CUR_DIR)

import daemon  # noqa: E402
from web_client.client import WebClient, _is_stale_reply  # noqa: E402
from web_client.dom import delivered_match, delivered_how  # noqa: E402
from web_client.models import Message  # noqa: E402


# ---------------------------------------------------------------------------
# 通用 helper
# ---------------------------------------------------------------------------

async def _next_chunk(it, timeout=5.0):
    """读一截 SSE，超时或流结束返回 None（绝不无限等）。"""
    try:
        return await asyncio.wait_for(it.__anext__(), timeout=timeout)
    except (asyncio.TimeoutError, StopAsyncIteration):
        return None


async def _read_until(it, marker, timeout=5.0, collect=None):
    """读流直到出现含 marker 的 chunk 或流结束；返回是否见过 marker。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        chunk = await _next_chunk(it, timeout=timeout)
        if chunk is None:
            return False
        if collect is not None:
            collect.append(chunk)
        if marker in chunk:
            return True
    return False


def _data_events(chunks):
    """把 SSE 文本块解析成 data 事件 dict 列表（跳过 : ping 心跳）。"""
    out = []
    for c in chunks:
        if c.startswith("data: "):
            out.append(json.loads(c[len("data: "):]))
    return out


def _shutdown_executor(machine):
    ex = daemon.account_executors.pop(machine, None)
    if ex is not None:
        ex.shutdown(wait=False)


class _ScriptedFakeClient:
    """按剧本吐事件的 fake 客户端；记录 stream_message 调用次数。"""
    is_locked = False
    lock_reason = ""

    def __init__(self, scripts):
        self._scripts = list(scripts)
        self.calls = 0

    def stream_message(self, text, attachments=None, timeout_sec=None,
                       abort_event=None, client_msg_id=None):
        idx = self.calls
        self.calls += 1
        events = self._scripts[min(idx, len(self._scripts) - 1)]
        for ev in events:
            yield dict(ev)


class _BlockingFakeClient:
    """吐一个 delta 后等打断信号的 fake（复刻 audit 测试的同名 fake，另计调用次数）。"""
    is_locked = False
    lock_reason = ""

    def __init__(self):
        self.calls = 0

    def stream_message(self, text, attachments=None, timeout_sec=None,
                       abort_event=None, client_msg_id=None):
        self.calls += 1
        yield {"type": "delta", "text": "hello"}
        if abort_event is not None:
            abort_event.wait(timeout=10)
        yield {"type": "delta", "text": "more"}


class _AbortThenDoneFakeClient:
    """打断后才吐 done 的 fake（D1 回归：done 的增量部分不得被吞）。"""
    is_locked = False
    lock_reason = ""

    def __init__(self):
        self.calls = 0

    def stream_message(self, text, attachments=None, timeout_sec=None,
                       abort_event=None, client_msg_id=None):
        self.calls += 1
        yield {"type": "delta", "text": "hello "}
        if abort_event is not None:
            abort_event.wait(timeout=10)
        yield {"type": "done", "full_text": "hello world",
               "buttons": [], "images": [], "files": []}


class _FlakyFakeClient:
    """第一次 stream_message 抛错，第二次成功（失败 cid 重发测试用）。"""
    is_locked = False
    lock_reason = ""

    def __init__(self):
        self.calls = 0

    def stream_message(self, text, attachments=None, timeout_sec=None,
                       abort_event=None, client_msg_id=None):
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("boom-first-call")
        yield {"type": "status", "status": "sent", "dom_msg_id": "bubble-2"}
        yield {"type": "done", "full_text": "second try ok",
               "buttons": [], "images": [], "files": []}


LIFECYCLE_SCRIPT = [
    {"type": "status", "status": "sent", "message": "已键入并发送至页面",
     "dom_msg_id": "bubble-7"},
    {"type": "delta", "text": "hello "},
    {"type": "delta", "text": "world"},
    {"type": "done", "full_text": "hello world", "buttons": [],
     "images": [], "files": []},
]


def _stream_client():
    """带 mock 会话/页面的 WebClient（复刻 audit 测试的同名 helper）。"""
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


# ---------------------------------------------------------------------------
# /api/health（v2 §2.5.1 冻结接口 #5）
# ---------------------------------------------------------------------------

def test_health_shape_and_epoch_stable():
    """health 返回冻结字段；两次调用 epoch 不变；无客户端时 logged_in 为 null
    （未知不冒充已知，不重复 /api/status 的乐观 True 默认，见 N4）。"""
    with patch("daemon._get_configured_account_ids", return_value=["healthtest"]):
        tc = TestClient(daemon.app)
        r1 = tc.get("/api/health")
        r2 = tc.get("/api/health")
    assert r1.status_code == 200
    body = r1.json()
    assert body["ok"] is True
    assert re.fullmatch(r"[0-9a-f-]{36}", body["epoch"]), body["epoch"]
    assert re.fullmatch(r"[0-9a-f]{16}", body["build"]), body["build"]
    assert body["version"] == daemon.DAEMON_VERSION
    assert body["accounts"] == 1
    assert body["uptime_s"] >= 0
    assert body["epoch"] == r2.json()["epoch"]
    st = body["account_status"]["healthtest"]
    assert st["logged_in"] is None
    assert st["active"] is False
    assert st["busy"] is False
    assert st["active_turn"] is None


def test_health_never_touches_playwright():
    """health 只读内存缓存：客户端的 is_logged_in 一旦被调就抛错，
    health 仍应 200 且 logged_in 取缓存值（与 /api/accounts 的 P0 修复同一条约束）。"""
    fake = SimpleNamespace(session=SimpleNamespace(_page=None),
                           _last_logged_in=True)
    fake.is_logged_in = MagicMock(side_effect=AssertionError("must not be called"))
    daemon.clients["healthtest2"] = fake
    try:
        with patch("daemon._get_configured_account_ids", return_value=["healthtest2"]):
            tc = TestClient(daemon.app)
            r = tc.get("/api/health")
        assert r.status_code == 200
        st = r.json()["account_status"]["healthtest2"]
        assert st["logged_in"] is True
        assert st["active"] is False  # _page 为 None → 不存活
        fake.is_logged_in.assert_not_called()
    finally:
        daemon.clients.pop("healthtest2", None)


def test_turn_state_404_for_unknown_cid():
    """本 uptime 内没见过的 cid：状态查询与重连都 404（调用方回落到 history 对账）。"""
    tc = TestClient(daemon.app)
    assert tc.get("/api/chat/does-not-exist-cid").status_code == 404
    assert tc.get("/api/chat/stream/does-not-exist-cid").status_code == 404


# ---------------------------------------------------------------------------
# 完整轮次生命周期：sent 回执 + seq + 终态查询
# ---------------------------------------------------------------------------

async def _lifecycle_flow(fake):
    resp = await daemon.chat_stream(daemon.ChatRequest(
        text="hi", machine_id="life1", client_msg_id="cid-life-1", interrupt=False))
    it = resp.body_iterator
    chunks = []
    try:
        while True:
            chunk = await _next_chunk(it, timeout=5.0)
            if chunk is None:
                break
            chunks.append(chunk)
            if '"done"' in chunk:
                break
    finally:
        await it.aclose()
    await asyncio.sleep(0.3)  # 泵任务收尾（放锁、清 abort 注册）
    _shutdown_executor("life1")
    return chunks


def test_full_lifecycle_enriched_events():
    """一轮完整发送：typing → sent（dom_msg_id + seq）→ delta → done（reply_seq）；
    全部事件带同一 trace_id；终态后 GET /api/chat/{cid} 能查到完整结果，且不外泄内部字段。"""
    fake = _ScriptedFakeClient([LIFECYCLE_SCRIPT])
    with patch("daemon.peek_client", return_value=fake):
        chunks = asyncio.run(_lifecycle_flow(fake))
    events = _data_events(chunks)
    types = [(e.get("type"), e.get("status")) for e in events]
    assert types[0] == ("status", "typing"), types
    assert ("status", "sent") in types
    assert types[-1][0] == "done", types
    sent = next(e for e in events if e.get("status") == "sent")
    done = next(e for e in events if e.get("type") == "done")
    # sent 回执：dom_msg_id + seq + cid + trace_id 齐全
    assert sent["dom_msg_id"] == "bubble-7"
    assert isinstance(sent["seq"], int) and sent["seq"] >= 1
    assert sent["client_msg_id"] == "cid-life-1"
    assert re.fullmatch(r"tr_[0-9a-f]{16}", sent["trace_id"]), sent["trace_id"]
    # typing 在送达前，seq 为 0；done 的 reply_seq 在 sent 的 seq 之后
    typing = events[0]
    assert typing["seq"] == 0
    assert done["reply_seq"] > sent["seq"]
    assert done["full_text"] == "hello world"
    # 全轮次同一 trace_id
    assert {e["trace_id"] for e in events} == {sent["trace_id"]}
    assert fake.calls == 1
    # 终态查询
    turn = asyncio.run(daemon.chat_turn_state("cid-life-1"))
    assert turn["state"] == "done"
    assert turn["text"] == "hello world"
    assert turn["dom_msg_id"] == "bubble-7"
    assert turn["seq"] == sent["seq"]
    assert turn["reply_seq"] == done["reply_seq"]
    assert not any(k.startswith("_") for k in turn), "内部字段不得外泄"


# ---------------------------------------------------------------------------
# 重连：活跃轮次 resumed + 双流 fan-out；终态轮次单事件回放
# ---------------------------------------------------------------------------

async def _reattach_active_flow(fake):
    req = daemon.ChatRequest(text="hi", machine_id="reatt1",
                             client_msg_id="cid-reatt-1", interrupt=False)
    resp = await daemon.chat_stream(req)
    it = resp.body_iterator
    it2 = None
    try:
        assert await _read_until(it, '"delta"', timeout=5.0), "主流程未启动"
        resp2 = await daemon.chat_stream_reattach("cid-reatt-1")
        it2 = resp2.body_iterator
        resumed_chunks = []
        assert await _read_until(it2, "resumed", timeout=5.0,
                                 collect=resumed_chunks), "重连未收到 resumed"
        resumed = json.loads(resumed_chunks[0][len("data: "):])
        assert resumed["status"] == "resumed"
        assert resumed["text_so_far"] == "hello"
        assert resumed["client_msg_id"] == "cid-reatt-1"
        ev = daemon.active_abort_events.get("reatt1")
        assert ev is not None, "abort 事件未注册"
        ev.set()
        assert await _read_until(it, '"interrupted"', timeout=5.0), "主流未收到 interrupted"
        assert await _read_until(it2, '"interrupted"', timeout=5.0), "重连流未收到 interrupted"
        await asyncio.sleep(0.3)
        turn = await daemon.chat_turn_state("cid-reatt-1")
        assert turn["state"] == "interrupted"
        assert fake.calls == 1
    finally:
        await it.aclose()
        if it2 is not None:
            await it2.aclose()
        _shutdown_executor("reatt1")


def test_reattach_active_gets_resumed_and_fanout():
    """断流重连挂到进行中的轮次：先收到 resumed（含已累积文本），随后与主流
    同时收到 interrupted 终结事件；重连不触发第二次 stream_message。"""
    fake = _BlockingFakeClient()
    with patch("daemon.peek_client", return_value=fake):
        asyncio.run(_reattach_active_flow(fake))


async def _abort_done_tail_flow(fake):
    req = daemon.ChatRequest(text="hi", machine_id="abortdone1",
                             client_msg_id="cid-abort-done-1", interrupt=False)
    resp = await daemon.chat_stream(req)
    it = resp.body_iterator
    try:
        chunks = []
        assert await _read_until(it, '"delta"', timeout=5.0,
                                 collect=chunks), "主流程未启动"
        ev = daemon.active_abort_events.get("abortdone1")
        assert ev is not None, "abort 事件未注册"
        ev.set()
        assert await _read_until(it, '"interrupted"', timeout=5.0,
                                 collect=chunks), "未收到 interrupted"
        await asyncio.sleep(0.3)
        turn = await daemon.chat_turn_state("cid-abort-done-1")
        assert turn["state"] == "interrupted"
        assert turn["text"] == "hello world"
        evs = _data_events(chunks)
        texts = "".join(e.get("text", "") for e in evs if e.get("type") == "delta")
        assert texts == "hello world", evs
        assert evs[-1]["type"] == "interrupted"
        assert sum(1 for e in evs if e.get("type") == "interrupted") == 1
    finally:
        await it.aclose()
        _shutdown_executor("abortdone1")


def test_abort_done_tail_is_forwarded_before_interrupted():
    """D1 回归：打断后 stream_message 尾部的 done 携带着增量之后的文本时，
    producer 须先把多出部分补一个 delta 再发 interrupted；轮次文本不得冻结
    在打断点，SSE 上 interrupted 之前须已收到完整文本。"""
    fake = _AbortThenDoneFakeClient()
    with patch("daemon.peek_client", return_value=fake):
        asyncio.run(_abort_done_tail_flow(fake))


async def _reattach_terminal_flow():
    req = daemon.ChatRequest(text="hi", machine_id="reatt2",
                             client_msg_id="cid-reatt-2", interrupt=False)
    resp = await daemon.chat_stream(req)
    it = resp.body_iterator
    try:
        assert await _read_until(it, '"done"', timeout=5.0)
    finally:
        await it.aclose()
    await asyncio.sleep(0.3)
    resp2 = await daemon.chat_stream_reattach("cid-reatt-2")
    it2 = resp2.body_iterator
    chunks = []
    try:
        while True:
            chunk = await _next_chunk(it2, timeout=5.0)
            if chunk is None:
                break
            chunks.append(chunk)
    finally:
        await it2.aclose()
    _shutdown_executor("reatt2")
    return chunks


def test_reattach_terminal_replays_single_event():
    """终态轮次重连：只回放终结事件，随后关闭（不多发、不挂起）。"""
    fake = _ScriptedFakeClient([LIFECYCLE_SCRIPT])
    with patch("daemon.peek_client", return_value=fake):
        chunks = asyncio.run(_reattach_terminal_flow())
    assert len(chunks) == 1, chunks
    ev = json.loads(chunks[0][len("data: "):])
    assert ev["type"] == "done" and ev["full_text"] == "hello world"
    assert ev.get("reply_seq")


# ---------------------------------------------------------------------------
# 幂等：已送达重发 409；进行中重发挂流；失败未送达允许重发
# ---------------------------------------------------------------------------

async def _dup409_flow(fake):
    req = daemon.ChatRequest(text="hi", machine_id="dup409",
                             client_msg_id="cid-dup-409", interrupt=False)
    resp = await daemon.chat_stream(req)
    it = resp.body_iterator
    try:
        assert await _read_until(it, '"done"', timeout=5.0)
    finally:
        await it.aclose()
    await asyncio.sleep(0.3)
    assert fake.calls == 1
    resp2 = await daemon.chat_stream(daemon.ChatRequest(
        text="hi again", machine_id="dup409",
        client_msg_id="cid-dup-409", interrupt=False))
    _shutdown_executor("dup409")
    return resp2


def test_duplicate_post_after_sent_returns_409():
    """已送达的 cid 重发：409 + 已记录的结果，不重打字（stream_message 只调一次）。"""
    fake = _ScriptedFakeClient([LIFECYCLE_SCRIPT])
    with patch("daemon.peek_client", return_value=fake):
        resp2 = asyncio.run(_dup409_flow(fake))
    assert resp2.status_code == 409
    body = json.loads(resp2.body)
    assert body["detail"] == "duplicate client_msg_id"
    assert body["outcome"]["state"] == "done"
    assert body["outcome"]["text"] == "hello world"
    assert fake.calls == 1


async def _dup_inflight_flow(fake):
    req = daemon.ChatRequest(text="hi", machine_id="dupinflight",
                             client_msg_id="cid-dup-inflight", interrupt=False)
    resp = await daemon.chat_stream(req)
    it = resp.body_iterator
    it2 = None
    try:
        assert await _read_until(it, '"delta"', timeout=5.0), "主流程未启动"
        resp2 = await daemon.chat_stream(req)  # 同 cid 重发：挂到同一条流，不是 409
        from fastapi.responses import StreamingResponse
        assert isinstance(resp2, StreamingResponse)
        it2 = resp2.body_iterator
        assert await _read_until(it2, "resumed", timeout=5.0), "重复 POST 未挂到同一条流"
        assert fake.calls == 1, "进行中重发不得触发第二次 stream_message"
        ev = daemon.active_abort_events.get("dupinflight")
        assert ev is not None
        ev.set()
        assert await _read_until(it, '"interrupted"', timeout=5.0)
        assert await _read_until(it2, '"interrupted"', timeout=5.0)
        await asyncio.sleep(0.3)
    finally:
        await it.aclose()
        if it2 is not None:
            await it2.aclose()
        _shutdown_executor("dupinflight")


def test_duplicate_post_inflight_attaches():
    """进行中的 cid 重发：挂到同一条流（resumed 起），不 409、不重发。"""
    fake = _BlockingFakeClient()
    with patch("daemon.peek_client", return_value=fake):
        asyncio.run(_dup_inflight_flow(fake))


async def _resend_flow(fake):
    req = daemon.ChatRequest(text="hi", machine_id="resend1",
                             client_msg_id="cid-resend-1", interrupt=False)
    resp = await daemon.chat_stream(req)
    it = resp.body_iterator
    try:
        assert await _read_until(it, '"error"', timeout=5.0), "首次应以 error 终结"
    finally:
        await it.aclose()
    await asyncio.sleep(0.3)  # 泵收尾放锁
    turn = daemon._turn_get("resend1", "cid-resend-1")
    assert turn["state"] == "error" and turn["_sent"] is False
    resp2 = await daemon.chat_stream(req)
    from fastapi.responses import StreamingResponse
    assert isinstance(resp2, StreamingResponse), "失败且未送达的 cid 应允许重发，不是 409"
    it2 = resp2.body_iterator
    try:
        assert await _read_until(it2, '"done"', timeout=5.0), "重发应成功完成"
    finally:
        await it2.aclose()
    await asyncio.sleep(0.3)
    _shutdown_executor("resend1")
    assert fake.calls == 2


def test_failed_unsent_cid_can_resend():
    """终态失败且未送达的 cid：允许重发，stream_message 调两次，第二次成功。"""
    fake = _FlakyFakeClient()
    with patch("daemon.peek_client", return_value=fake):
        asyncio.run(_resend_flow(fake))


# ---------------------------------------------------------------------------
# 有界等待：锁等待 60s / 冷启动 60s（测试注入短超时验证边界行为）
# ---------------------------------------------------------------------------

async def _lockwait_flow():
    lock = daemon.get_lock("lockwait1")
    await lock.acquire()
    try:
        resp = await daemon.chat_stream(daemon.ChatRequest(
            text="hi", machine_id="lockwait1",
            client_msg_id="cid-lockwait-1", interrupt=False))
        it = resp.body_iterator
        chunks = []
        try:
            while True:
                chunk = await _next_chunk(it, timeout=5.0)
                if chunk is None:
                    break
                chunks.append(chunk)
                if "queue_timeout" in chunk:
                    break
        finally:
            await it.aclose()
        return chunks
    finally:
        if lock.locked():
            lock.release()


def test_lock_wait_is_bounded():
    """锁被占住时，排队等锁不再无界挂起（F7）：约 LOCK_WAIT_SEC 后给明确的
    queue_timeout 终结 error，轮次记 error 且未送达（可重发）。"""
    fake = _ScriptedFakeClient([LIFECYCLE_SCRIPT])
    t0 = time.time()
    with patch("daemon.peek_client", return_value=fake), \
            patch("daemon.LOCK_WAIT_SEC", 0.3):
        chunks = asyncio.run(_lockwait_flow())
    elapsed = time.time() - t0
    assert elapsed < 5.0, f"锁等待超时应约 0.3s 内返回，实际 {elapsed:.2f}s"
    assert any("queue_timeout" in c for c in chunks), chunks
    turn = daemon._turn_get("lockwait1", "cid-lockwait-1")
    assert turn["state"] == "error" and turn["_sent"] is False
    assert fake.calls == 0, "排队超时不应开始流式"


async def _cold_timeout_flow(release, started):
    t0 = time.time()
    try:
        resp = await daemon.chat_stream(daemon.ChatRequest(
            text="hi", machine_id="cold1",
            client_msg_id="cid-cold-1", interrupt=False))
        it = resp.body_iterator
        chunks = []
        try:
            while True:
                chunk = await _next_chunk(it, timeout=5.0)
                if chunk is None:
                    break
                chunks.append(chunk)
                if "cold_start_timeout" in chunk:
                    break
        finally:
            await it.aclose()
        elapsed = time.time() - t0
        assert elapsed < 5.0, f"冷启动超时应约 0.6s 内返回，实际 {elapsed:.2f}s"
        assert started.is_set(), "get_client 未被调用"
        assert any('"starting"' in c for c in chunks), chunks
        assert any("cold_start_timeout" in c for c in chunks), chunks
        turn = daemon._turn_get("cold1", "cid-cold-1")
        assert turn is not None and turn["state"] == "error"
        assert turn["_sent"] is False
    finally:
        release.set()  # 放行卡在执行线程里的 get_client，避免线程泄漏
        _shutdown_executor("cold1")


def test_cold_start_timeout_bounded():
    """冷启动不再无界等浏览器（F8）：先发 starting 进度，约 COLD_START_SEC 后给
    cold_start_timeout 终结 error。"""
    release = threading.Event()
    started = threading.Event()

    def _blocking_get_client(account):
        started.set()
        release.wait(timeout=30)
        return _ScriptedFakeClient([LIFECYCLE_SCRIPT])

    with patch("daemon.peek_client", return_value=None), \
            patch("daemon.get_client", side_effect=_blocking_get_client), \
            patch("daemon.COLD_START_SEC", 0.6), \
            patch("daemon.COLD_START_PROGRESS_SEC", 0.15):
        asyncio.run(_cold_timeout_flow(release, started))


async def _cold_slow_flow():
    resp = await daemon.chat_stream(daemon.ChatRequest(
        text="hi", machine_id="cold2",
        client_msg_id="cid-cold-2", interrupt=False))
    it = resp.body_iterator
    chunks = []
    try:
        while True:
            chunk = await _next_chunk(it, timeout=5.0)
            if chunk is None:
                break
            chunks.append(chunk)
            if '"done"' in chunk:
                break
    finally:
        await it.aclose()
    await asyncio.sleep(0.3)
    _shutdown_executor("cold2")
    return chunks


def test_cold_start_slow_success_emits_starting():
    """冷启动慢但成功：先收到 starting 进度事件，随后正常 typing/sent/done。"""
    def _slow_get_client(account):
        time.sleep(0.4)
        return _ScriptedFakeClient([LIFECYCLE_SCRIPT])

    with patch("daemon.peek_client", return_value=None), \
            patch("daemon.get_client", side_effect=_slow_get_client), \
            patch("daemon.COLD_START_SEC", 5.0), \
            patch("daemon.COLD_START_PROGRESS_SEC", 0.15):
        chunks = asyncio.run(_cold_slow_flow())
    events = _data_events(chunks)
    assert any(e.get("status") == "starting" for e in events), events
    assert events[-1]["type"] == "done"


async def _cold_failure_flow():
    resp = await daemon.chat_stream(daemon.ChatRequest(
        text="hi", machine_id="cold3",
        client_msg_id="cid-cold-3", interrupt=False))
    it = resp.body_iterator
    chunks = []
    try:
        while True:
            chunk = await _next_chunk(it, timeout=5.0)
            if chunk is None:
                break
            chunks.append(chunk)
            if '"error"' in chunk:
                break
    finally:
        await it.aclose()
    await asyncio.sleep(0.3)
    _shutdown_executor("cold3")
    return chunks


def test_cold_start_failure_carries_code():
    """冷启动失败（get_client 抛错，如 cookie 缺失）：error 事件带冻结 code
    cold_start_failed（Amendment A-001）——不是超时，也不是无 code。
    改自 A1 评审探针 P-G（原探针只观察 code=None，现断言 code 值）。"""
    def _boom_get_client(account):
        raise FileNotFoundError("no cookie file")

    with patch("daemon.peek_client", return_value=None), \
            patch("daemon.get_client", side_effect=_boom_get_client):
        chunks = asyncio.run(_cold_failure_flow())
    events = _data_events(chunks)
    errs = [e for e in events if e.get("type") == "error"]
    assert len(errs) == 1, events
    assert errs[0].get("code") == "cold_start_failed", errs[0]
    turn = daemon._turn_get("cold3", "cid-cold-3")
    assert turn is not None and turn["state"] == "error"
    assert turn["error"]["code"] == "cold_start_failed", turn["error"]
    assert turn["_sent"] is False


# ---------------------------------------------------------------------------
# trace 传播与日志格式（v2 §2.6）
# ---------------------------------------------------------------------------

async def _trace_flow(req, request=None):
    resp = await daemon.chat_stream(req, request)
    it = resp.body_iterator
    chunks = []
    try:
        while True:
            chunk = await _next_chunk(it, timeout=5.0)
            if chunk is None:
                break
            chunks.append(chunk)
            if '"done"' in chunk:
                break
    finally:
        await it.aclose()
    await asyncio.sleep(0.3)
    _shutdown_executor(req.machine_id)
    return chunks


def test_trace_id_from_header_propagates():
    """X-Trace-Id 头进来的 trace id 跟全部 SSE 事件走。"""
    fake = _ScriptedFakeClient([LIFECYCLE_SCRIPT])
    req = daemon.ChatRequest(text="hi", machine_id="trace1",
                             client_msg_id="cid-trace-1", interrupt=False)
    request = SimpleNamespace(headers={"X-Trace-Id": "tr-header-abc"})
    with patch("daemon.peek_client", return_value=fake):
        chunks = asyncio.run(_trace_flow(req, request))
    events = _data_events(chunks)
    assert events, chunks
    assert all(e["trace_id"] == "tr-header-abc" for e in events)


def test_trace_id_from_body_propagates():
    """body 里的 trace_id 同样跟全部 SSE 事件走。"""
    fake = _ScriptedFakeClient([LIFECYCLE_SCRIPT])
    req = daemon.ChatRequest(text="hi", machine_id="trace2",
                             client_msg_id="cid-trace-2", interrupt=False,
                             trace_id="tr-body-xyz")
    with patch("daemon.peek_client", return_value=fake):
        chunks = asyncio.run(_trace_flow(req))
    events = _data_events(chunks)
    assert events, chunks
    assert all(e["trace_id"] == "tr-body-xyz" for e in events)


def test_trace_id_generated_when_absent():
    """头与 body 都没给 trace id 时，daemon 生成 tr_<16 hex>。"""
    fake = _ScriptedFakeClient([LIFECYCLE_SCRIPT])
    req = daemon.ChatRequest(text="hi", machine_id="trace3",
                             client_msg_id="cid-trace-3", interrupt=False)
    with patch("daemon.peek_client", return_value=fake):
        chunks = asyncio.run(_trace_flow(req))
    events = _data_events(chunks)
    assert events, chunks
    assert all(re.fullmatch(r"tr_[0-9a-f]{16}", e["trace_id"]) for e in events)
    assert len({e["trace_id"] for e in events}) == 1


def test_trace_id_in_log_output():
    """日志按冻结格式 [time] LEVEL [trace] [machine] 输出：一次带头 trace 的发送，
    日志里应出现相邻的 [trace] [machine]。"""
    fake = _ScriptedFakeClient([LIFECYCLE_SCRIPT])
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter(
        "[%(asctime)s] %(levelname)s [%(trace_id)s] [%(machine)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S"))
    handler.addFilter(daemon._TraceLogFilter())
    root = logging.getLogger()
    # pytest 下 daemon.py 的 basicConfig 是 no-op（root 已有 handler），daemon logger
    # 的有效级别是 WARNING，INFO 记录到不了任何 handler：测试内显式降到 INFO。
    daemon_logger = logging.getLogger("web_auto_daemon")
    old_level = daemon_logger.level
    daemon_logger.setLevel(logging.INFO)
    root.addHandler(handler)
    try:
        req = daemon.ChatRequest(text="hi", machine_id="logtest1",
                                 client_msg_id="cid-log-1", interrupt=False)
        request = SimpleNamespace(headers={"X-Trace-Id": "tr-log-check"})
        with patch("daemon.peek_client", return_value=fake):
            asyncio.run(_trace_flow(req, request))
    finally:
        root.removeHandler(handler)
        daemon_logger.setLevel(old_level)
    out = stream.getvalue()
    assert "[tr-log-check] [logtest1]" in out, out[-2000:]


# ---------------------------------------------------------------------------
# 点击验证（v2 §2.2.4 daemon 侧）
# ---------------------------------------------------------------------------

def test_click_verify_success():
    """点击后新出现同文本用户气泡 → verified=True，并返回气泡 id。"""
    c = SimpleNamespace(_last_eval_messages=[
        Message(id="u-old", role="user", text="old"),
        Message(id="m-new", role="user", text="确认"),
    ])
    req = daemon.ClickRequest(text="确认")
    res = asyncio.run(daemon._verify_click("click1", c, req, {"u-old"},
                                           allow_scrape=False))
    assert res == (True, False, "m-new")


def test_click_verify_timeout():
    """等满 CLICK_VERIFY_SEC 仍无新气泡 → verified=False（是事实不是错误），
    耗时约等于超时值，不多等。"""
    c = SimpleNamespace(_last_eval_messages=[])
    req = daemon.ClickRequest(text="确认")
    t0 = time.time()
    with patch("daemon.CLICK_VERIFY_SEC", 0.3):
        res = asyncio.run(daemon._verify_click("click2", c, req, set(),
                                               allow_scrape=False))
    assert res == (False, False, None)
    assert time.time() - t0 < 2.0


@pytest.mark.parametrize("text", ["允许", "拒绝", "Cancel", "don't allow", "always allow"])
def test_click_verify_approval_button(text):
    """审批按钮不产生气泡：verified=None + approval_button=True，立即返回不等待。"""
    c = SimpleNamespace(_last_eval_messages=[])
    req = daemon.ClickRequest(text=text)
    t0 = time.time()
    res = asyncio.run(daemon._verify_click("click3", c, req, set(),
                                           allow_scrape=False))
    assert res == (None, True, None)
    assert time.time() - t0 < 1.0


def test_click_verify_unreadable_cache_fast_exit():
    """历史缓存不可读（非 list）时不空等满 10s：排队路径立即给结论；
    直点路径抓一次后仍不可读，同样立即给结论。"""
    c = SimpleNamespace(_last_eval_messages=MagicMock())
    req = daemon.ClickRequest(text="确认")
    t0 = time.time()
    res = asyncio.run(daemon._verify_click("click4", c, req, set(),
                                           allow_scrape=False))
    assert res == (False, False, None)
    assert time.time() - t0 < 1.0

    async def _noop_scrape(*a, **k):
        return None

    with patch("daemon._history_scrape", new=_noop_scrape):
        t0 = time.time()
        res2 = asyncio.run(daemon._verify_click("click4", c, req, set(),
                                                allow_scrape=True))
    assert res2 == (False, False, None)
    assert time.time() - t0 < 1.0


# ---------------------------------------------------------------------------
# 轮次存储上限
# ---------------------------------------------------------------------------

def test_turn_store_eviction():
    """每机最多保留 50 轮：51 个终态轮次后最早的被淘汰。"""
    machine = "evict1"
    try:
        for i in range(51):
            t = daemon._turn_create(machine, f"cid-evict-{i}", None)
            t["state"] = "done"
        order = daemon._turn_order[machine]
        assert len(order) == 50
        assert "cid-evict-0" not in order
        assert daemon._turn_get(machine, "cid-evict-0") is None
        assert "cid-evict-50" in order
    finally:
        for cid in list(daemon._turn_order.get(machine, [])):
            daemon._turn_discard(machine, cid)


def test_turn_store_never_evicts_active():
    """活跃轮次永不淘汰：队首是活跃轮次时停手（软上限 51）；它终态后恢复淘汰。"""
    machine = "evict2"
    try:
        active = daemon._turn_create(machine, "cid-active", None)
        for i in range(50):
            t = daemon._turn_create(machine, f"cid-evict2-{i}", None)
            t["state"] = "done"
        assert daemon._turn_get(machine, "cid-active") is active
        assert len(daemon._turn_order[machine]) == 51
        active["state"] = "done"
        daemon._turn_create(machine, "cid-evict2-50", None)["state"] = "done"
        assert len(daemon._turn_order[machine]) == 50
        assert daemon._turn_get(machine, "cid-active") is None
    finally:
        for cid in list(daemon._turn_order.get(machine, [])):
            daemon._turn_discard(machine, cid)


# ---------------------------------------------------------------------------
# N8：done 绝不带上一轮的文本（client 侧兜底防线）
# ---------------------------------------------------------------------------

def test_is_stale_reply_predicate():
    """陈旧判定：id 命中（发送前最后一条或 prev id 集）或全文相等即判陈旧；
    id 与文本都不同才认新回复。"""
    old = Message(id="a1", role="assistant", text="old reply")
    assert _is_stale_reply(None, old) is True
    assert _is_stale_reply(Message(id="a1", role="assistant", text="different"),
                           old) is True  # id 命中
    assert _is_stale_reply(Message(id="a9", role="assistant", text="old reply"),
                           old) is True  # 全文相等
    assert _is_stale_reply(Message(id="a2", role="assistant", text="new"),
                           old) is False
    assert _is_stale_reply(Message(id="a1", role="assistant", text="x"),
                           None, {"a1"}) is True  # prev id 集
    assert _is_stale_reply(Message(id="a2", role="assistant", text="x"),
                           None, {"a1"}) is False
    assert _is_stale_reply(Message(id="a2", role="assistant", text="x"),
                           None) is False


class _StagedMessages:
    """按 limit 分派的 get_messages mock：每档一个响应序列，用完后重复最后一个。"""

    def __init__(self, by_limit):
        self.by_limit = {k: list(v) for k, v in by_limit.items()}

    def __call__(self, limit=20):
        seq = self.by_limit.get(limit)
        if not seq:
            return []
        if len(seq) > 1:
            return list(seq.pop(0))
        return list(seq[0])


OLD_ASST = Message(id="a1", role="assistant", text="old reply")
NEW_ASST = Message(id="a2", role="assistant", text="fresh reply")


def _eval_empty(js, *args):
    """无内容、无生成态的页面：poll 返回空文本，prev_info 返回空。"""
    if args:
        return _poll_data("", generating=False)
    return {"users": [], "assts": [], "count": 0}


def test_n8_loop_end_ignores_stale_reply():
    """循环结束兜底：页面最新助手消息就是发送前那条 → done 报空，不张冠李戴。"""
    c, page = _stream_client()
    page.evaluate.side_effect = _eval_empty
    c.get_messages = _StagedMessages({10: [[OLD_ASST]], 50: [[OLD_ASST]],
                                      3: [[OLD_ASST]]})
    events = list(c.stream_message("hi", timeout_sec=0.3, poll_interval=0.01))
    dones = [e for e in events if e.get("type") == "done"]
    assert len(dones) == 1
    assert dones[0]["full_text"] == ""
    assert dones[0].get("truncated") is True


def test_n8_loop_end_accepts_fresh_reply():
    """循环结束兜底：页面最新助手消息是本轮新出现的 → 正常采信。"""
    c, page = _stream_client()
    page.evaluate.side_effect = _eval_empty
    c.get_messages = _StagedMessages({10: [[OLD_ASST]], 50: [[OLD_ASST]],
                                      3: [[NEW_ASST]]})
    events = list(c.stream_message("hi", timeout_sec=0.3, poll_interval=0.01))
    dones = [e for e in events if e.get("type") == "done"]
    assert len(dones) == 1
    assert dones[0]["full_text"] == "fresh reply"


class _FakeTime:
    """模拟时钟：sleep 只推进模拟时间，不真实等待（30s 兜底分支测试用）。
    只替换 web_client.client 模块内的 time 引用，不影响真实 time 模块。"""

    def __init__(self, start=1_700_000_000.0):
        self.now = start

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += max(0.0, seconds)

    def strftime(self, fmt, t=None):
        import time as _real_time
        if t is None:
            t = _real_time.localtime(self.now)
        return _real_time.strftime(fmt, t)


def test_n8_thirty_second_fallback_ignores_stale_reply():
    """30s 无内容兜底：抽到的最新消息是发送前已有的旧回复 → 不采信，
    继续等到 40s 报空 done，全程不出现旧文本。"""
    c, page = _stream_client()
    page.evaluate.side_effect = _eval_empty
    c.get_messages = _StagedMessages({10: [[OLD_ASST]], 50: [[OLD_ASST]]})
    with patch("web_client.client.time", _FakeTime()):
        events = list(c.stream_message("hi", poll_interval=0.01))
    dones = [e for e in events if e.get("type") == "done"]
    assert len(dones) == 1
    assert dones[0]["full_text"] == ""
    assert not any("old reply" in (e.get("full_text") or "")
                   for e in events), "旧回复文本不得出现在任何事件里"


def test_n8_thirty_second_fallback_accepts_fresh_reply():
    """30s 无内容兜底：抽到的最新消息是本轮新出现的 → 正常采信为 done。"""
    c, page = _stream_client()
    page.evaluate.side_effect = _eval_empty
    # limit=10 第一次调用是发送前基线（旧），之后是 30s 兜底抽取（新）
    c.get_messages = _StagedMessages({10: [[OLD_ASST], [NEW_ASST]],
                                      50: [[OLD_ASST]]})
    with patch("web_client.client.time", _FakeTime()):
        events = list(c.stream_message("hi", poll_interval=0.01))
    dones = [e for e in events if e.get("type") == "done"]
    assert len(dones) == 1
    assert dones[0]["full_text"] == "fresh reply"


# ---------------------------------------------------------------------------
# 送达回执：delivered_match / _await_delivery / sent dom_msg_id
# ---------------------------------------------------------------------------

def test_delivered_match():
    """送达判定返回 (how, dom_msg_id)：item 形态给气泡 id，text 形态无气泡，
    短片段不采信 text 形态；delivered_how 仍是旧语义包装。"""
    assert delivered_match({"users": [], "occ": 0},
                           {"users": [{"id": "b1", "text": "hello world"}], "occ": 1},
                           "hello") == ("item", "b1")
    # 页面不给气泡 id 时按数量增加认新气泡，id 为 None
    assert delivered_match({"users": [{"id": "", "text": "x"}], "occ": 0},
                           {"users": [{"id": "", "text": "x"},
                                      {"id": "", "text": "hello world"}], "occ": 1},
                           "hello") == ("item", None)
    # text 形态：无新气泡，正文出现次数增加
    assert delivered_match({"users": [], "occ": 1}, {"users": [], "occ": 2},
                           "hello world") == ("text", None)
    # 无变化
    assert delivered_match({"users": [], "occ": 1}, {"users": [], "occ": 1},
                           "hello") == (None, None)
    # 短片段不采信 text 形态
    assert delivered_match({"users": [], "occ": 1}, {"users": [], "occ": 2},
                           "hi") == (None, None)
    assert delivered_how({"users": [], "occ": 0},
                         {"users": [{"id": "b1", "text": "hello"}], "occ": 1},
                         "hello") == "item"


def test_await_delivery_records_bubble_id():
    """_await_delivery 命中 item 形态时记下气泡 id；text 形态记 None；
    超时返回 None。"""
    c = WebClient(cookies_file="fake.txt")
    mock_session = MagicMock()
    mock_page = MagicMock()
    mock_session.page = mock_page
    c.session = mock_session
    c._delivery_snapshot = lambda snip: {"users": [{"id": "bubble-123",
                                                    "text": "hello world"}],
                                         "occ": 1}
    how = c._await_delivery({"users": [], "occ": 0}, "hello world", timeout_sec=5)
    assert how == "item"
    assert c._last_delivery_id == "bubble-123"
    c._last_delivery_id = "stale"
    c._delivery_snapshot = lambda snip: {"users": [], "occ": 2}
    how = c._await_delivery({"users": [], "occ": 1}, "hello world", timeout_sec=5)
    assert how == "text"
    assert c._last_delivery_id is None
    c._delivery_snapshot = lambda snip: {"users": [], "occ": 1}
    how = c._await_delivery({"users": [], "occ": 1}, "hello world", timeout_sec=0.1)
    assert how is None


def test_stream_sent_event_carries_dom_msg_id():
    """stream_message 的 sent 事件带上 _await_delivery 记下的气泡 id。"""
    c, page = _stream_client()
    page.evaluate.side_effect = _eval_empty

    def _fake_send(*a, **k):
        c._last_delivery_id = "bubble-9"

    c.send_message = MagicMock(side_effect=_fake_send)
    events = list(c.stream_message("hi", timeout_sec=0.3, poll_interval=0.01))
    sents = [e for e in events if e.get("status") == "sent"]
    assert len(sents) == 1
    assert sents[0]["dom_msg_id"] == "bubble-9"

# ---------------------------------------------------------------------------
# 评审探针回归（A1-REVIEW P-A…P-F，2026-11-17）：评审人探针证实正确的行为，
# lane 套件未 pin，这里转成回归测试钉住。P-G 是观察项（冷启动失败 error 无
# code），不进测试，见 P2-2。
# ---------------------------------------------------------------------------

async def _bare_eof_flow(fake):
    resp = await daemon.chat_stream(daemon.ChatRequest(
        text="hi", machine_id="termeof1", client_msg_id="cid-termeof-1",
        interrupt=False))
    it = resp.body_iterator
    chunks = []
    try:
        while True:
            chunk = await _next_chunk(it, timeout=5.0)
            if chunk is None:
                break
            chunks.append(chunk)
    finally:
        await it.aclose()
    await asyncio.sleep(0.3)
    _shutdown_executor("termeof1")
    return chunks


def test_bare_eof_supplements_sample_failed_error():
    """P-A：producer 只吐 status/delta 就裸 EOF（无终结事件）→ 泵补发唯一终结
    事件 error/sample_failed，轮次记 error（客户端永不等到无终结的流）。"""
    fake = _ScriptedFakeClient([[
        {"type": "status", "status": "sent", "dom_msg_id": "bubble-a"},
        {"type": "delta", "text": "partial"},
    ]])
    with patch("daemon.peek_client", return_value=fake):
        chunks = asyncio.run(_bare_eof_flow(fake))
    events = _data_events(chunks)
    terms = [e for e in events if e.get("type") in ("done", "error", "interrupted")]
    assert len(terms) == 1, events
    assert terms[0]["type"] == "error"
    assert terms[0].get("code") == "sample_failed"
    turn = daemon._turn_get("termeof1", "cid-termeof-1")
    assert turn is not None and turn["state"] == "error"


async def _srv_fallback_flow(fake):
    resp = await daemon.chat_stream(daemon.ChatRequest(
        text="hi", machine_id="srvfall1", interrupt=False))  # 不给 client_msg_id
    it = resp.body_iterator
    chunks = []
    try:
        while True:
            chunk = await _next_chunk(it, timeout=5.0)
            if chunk is None:
                break
            chunks.append(chunk)
            if '"done"' in chunk:
                break
    finally:
        await it.aclose()
    await asyncio.sleep(0.3)
    _shutdown_executor("srvfall1")
    return chunks


def test_missing_client_msg_id_gets_srv_fallback():
    """P-B：不发 client_msg_id → daemon 生成 srv-<16hex>（20 字符），全部事件带
    同一 srv cid，轮次 done 且终态查询可查（旧 turns 路径无 cid 也能走）。"""
    fake = _ScriptedFakeClient([[
        {"type": "status", "status": "sent", "dom_msg_id": "bubble-b"},
        {"type": "done", "full_text": "ok", "buttons": [], "images": [], "files": []},
    ]])
    with patch("daemon.peek_client", return_value=fake):
        chunks = asyncio.run(_srv_fallback_flow(fake))
    events = _data_events(chunks)
    cids = {e.get("client_msg_id") for e in events}
    assert len(cids) == 1, events
    cid = next(iter(cids))
    assert re.fullmatch(r"srv-[0-9a-f]{16}", cid), cid
    turn = daemon._turn_get("srvfall1", cid)
    assert turn is not None and turn["state"] == "done"
    assert turn["client_msg_id"] == cid
    queried = asyncio.run(daemon.chat_turn_state(cid))
    assert queried["state"] == "done"


async def _lockwait_disconnect_flow():
    lock = daemon.get_lock("disc1")
    await lock.acquire()
    try:
        resp = await daemon.chat_stream(daemon.ChatRequest(
            text="hi", machine_id="disc1", client_msg_id="cid-disc-1",
            interrupt=False))
        it = resp.body_iterator
        try:
            chunk = await _next_chunk(it, timeout=5.0)
            assert chunk is not None and chunk.startswith(": ping"), chunk
        finally:
            await it.aclose()
        await asyncio.sleep(0.3)
    finally:
        if lock.locked():
            lock.release()


def test_disconnect_during_lockwait_discards_turn():
    """P-C1：lockwait 期间客户端断开 → 未开始的轮次被丢弃（_turn_get 为 None），
    不留僵尸轮次占住轮次存储。"""
    fake = _ScriptedFakeClient([[]])
    with patch("daemon.peek_client", return_value=fake), \
            patch("daemon.LOCK_WAIT_SEC", 30.0), \
            patch("daemon.SSE_HEARTBEAT_SEC", 0.2):
        asyncio.run(_lockwait_disconnect_flow())
    assert daemon._turn_get("disc1", "cid-disc-1") is None


def test_locked_client_returns_423_and_error_turn():
    """P-D：客户端被安全挑战锁住 → chat_stream 直接抛 HTTP 423（不等流），
    轮次记 error/locked_423。"""
    fake = SimpleNamespace(is_locked=True, lock_reason="test lock")
    with patch("daemon.peek_client", return_value=fake):
        with pytest.raises(HTTPException) as excinfo:
            asyncio.run(daemon.chat_stream(daemon.ChatRequest(
                text="hi", machine_id="locked1", client_msg_id="cid-locked-1",
                interrupt=False)))
    assert excinfo.value.status_code == 423
    turn = daemon._turn_get("locked1", "cid-locked-1")
    assert turn is not None and turn["state"] == "error"
    assert (turn["error"] or {}).get("code") == "locked_423"


def test_trace_id_sanitize_strips_control_chars():
    """P-E（单元）：trace_id 脏字符（换行/回车/制表/控制符）被清洗掉，防日志
    注入；合法字符原样保留；空值/被掏空返回 None（调用方再生成新的）。"""
    assert daemon.sanitize_trace_id("tr-abc\nINJECTED\r evil\t\x00x") == "tr-abcINJECTEDevilx"
    assert daemon.sanitize_trace_id("tr-ok_123-ABC") == "tr-ok_123-ABC"
    assert daemon.sanitize_trace_id("") is None
    assert daemon.sanitize_trace_id(None) is None


def test_trace_id_header_sanitized():
    """P-E（头部）：X-Trace-Id 头带换行/回车脏字符 → 全部 SSE 事件的 trace_id
    都是清洗后的值，脏字符永不进事件与日志。"""
    fake = _ScriptedFakeClient([LIFECYCLE_SCRIPT])
    req = daemon.ChatRequest(text="hi", machine_id="sanitize1",
                             client_msg_id="cid-sanitize-1", interrupt=False)
    request = SimpleNamespace(headers={"X-Trace-Id": "bad\nid\rX"})
    with patch("daemon.peek_client", return_value=fake):
        chunks = asyncio.run(_trace_flow(req, request))
    events = _data_events(chunks)
    assert events, chunks
    assert {e["trace_id"] for e in events} == {"badidX"}


class _FakeClickClient:
    """click_action 能产生用户气泡的 fake（点击接线测试用，复刻评审探针）。"""

    def __init__(self):
        self._last_eval_messages = [Message(id="u-old", role="user", text="old")]
        self.clicked = []

    def click_action(self, button_text, client_msg_id=None):
        self.clicked.append(button_text)
        if button_text == "确认":
            self._last_eval_messages.append(
                Message(id="u-new", role="user", text="确认"))
        return True


async def _click_wiring_flow(text, machine):
    fake = _FakeClickClient()
    daemon.clients[machine] = fake
    try:
        res = await daemon._click_button_impl(
            daemon.ClickRequest(text=text, machine_id=machine,
                                client_msg_id=f"cid-click-{machine}"))
        return res, fake
    finally:
        daemon.clients.pop(machine, None)
        _shutdown_executor(machine)


def test_click_wiring_direct_verified_with_dom_msg_id():
    """P-F1：直点普通按钮 → verified=True + dom_msg_id 为新气泡 id，
    approval_button=False（daemon 侧点击验证接线端到端）。"""
    res, fake = asyncio.run(_click_wiring_flow("确认", "clickwire1"))
    assert res.get("success") is True
    assert res.get("verified") is True
    assert res.get("approval_button") is False
    assert res.get("dom_msg_id") == "u-new"
    assert res.get("clicked") == "确认"
    assert res.get("machine_id") == "clickwire1"
    assert fake.clicked == ["确认"]


def test_click_wiring_approval_button_no_verify():
    """P-F2：审批按钮（不产生气泡）→ verified=None + approval_button=True，
    dom_msg_id 为 None，调用方不得走消息发送兜底。"""
    res, _ = asyncio.run(_click_wiring_flow("允许", "clickwire2"))
    assert res.get("success") is True
    assert res.get("verified") is None
    assert res.get("approval_button") is True
    assert res.get("dom_msg_id") is None
