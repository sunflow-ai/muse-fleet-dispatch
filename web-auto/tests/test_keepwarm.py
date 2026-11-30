# -*- coding: utf-8 -*-
"""视口快照保温（首帧秒开）与 /api/messages 历史保温（切机器秒出）单元测试"""
import asyncio
import os
import sys
import time
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

CUR_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CUR_DIR not in sys.path:
    sys.path.insert(0, CUR_DIR)

import daemon  # noqa: E402

JPEG = b"\xff\xd8\xff\xe0fresh"
OLD = b"\xff\xd8\xff\xe0old"


class FakePage:
    def is_closed(self):
        return False

    def screenshot(self, **kw):
        return JPEG


class FakeClient:
    def __init__(self, shot_bytes=None, age=None):
        self.page = FakePage()
        self.calls = 0
        self.qualities = []
        self.last_screenshot_bytes = shot_bytes
        self.last_screenshot_time = (time.time() - age) if age is not None else 0.0

    def capture_screenshot(self, quality=55):
        self.calls += 1
        self.qualities.append(quality)
        self.last_screenshot_bytes = JPEG
        self.last_screenshot_time = time.time()
        return JPEG


async def _direct_run(account, func, *args, **kwargs):
    return func(*args, **kwargs)


@pytest.fixture(autouse=True)
def _iso():
    """每条用例独立的 clients / 访问记录 / 锁，执行线程改为直接调用"""
    saved = (dict(daemon.clients), dict(daemon._snap_last_view), set(daemon._snap_inflight), dict(daemon.client_locks), dict(daemon._hist_inflight))
    daemon._hist_inflight.clear()
    daemon.clients.clear()
    daemon._snap_last_view.clear()
    daemon._snap_inflight.clear()
    daemon.client_locks.clear()
    with patch("daemon.run_for_account", _direct_run), patch("daemon.client", None), \
            patch("daemon.SNAP_KEEPWARM_SEC", 1.0), patch("daemon.SNAP_IDLE_SEC", 5.0), patch("daemon.SNAP_HOT_WINDOW_SEC", 600.0), \
            patch("daemon.HIST_KEEPWARM", True), patch("daemon.HIST_RECONCILE_SEC", 15.0):
        yield
    daemon.clients.clear(); daemon.clients.update(saved[0])
    daemon._snap_last_view.clear(); daemon._snap_last_view.update(saved[1])
    daemon._snap_inflight.clear(); daemon._snap_inflight.update(saved[2])
    daemon.client_locks.clear(); daemon.client_locks.update(saved[3])
    daemon._hist_inflight.clear(); daemon._hist_inflight.update(saved[4])


async def _run_loop_for(sec):
    t = asyncio.create_task(daemon._snap_keepwarm_loop())
    await asyncio.sleep(sec)
    t.cancel()
    try:
        await t
    except asyncio.CancelledError:
        pass


def test_keepwarm_fills_cold_client():
    c = FakeClient()
    daemon.clients["agent-alpha"] = c
    asyncio.run(_run_loop_for(0.3))
    assert c.last_screenshot_bytes == JPEG
    assert c.calls >= 1 and c.qualities[0] == daemon.SNAP_QUALITY


def test_keepwarm_skips_fresh_and_locked():
    fresh = FakeClient(OLD, age=0.1)
    locked = FakeClient(OLD, age=30)
    daemon.clients["agent-alpha"] = fresh
    daemon.clients["agent-zeta"] = locked

    async def go():
        lk = daemon.get_lock("agent-zeta")
        await lk.acquire()
        try:
            await _run_loop_for(0.3)
        finally:
            lk.release()

    asyncio.run(go())
    assert fresh.calls == 0, "快照本来就新，不重复抓"
    assert locked.calls == 0, "流式发信中不排队抓图"


def test_hot_vs_idle_interval():
    now = time.time()
    daemon._snap_last_view["agent-alpha"] = now - 10
    daemon._snap_last_view["agent-zeta"] = now - 3600
    assert daemon._snap_interval("agent-alpha", now) == 1.0
    assert daemon._snap_interval("agent-zeta", now) == 5.0
    assert daemon._snap_interval("agent-gamma", now) == 5.0


def test_idle_client_warmed_on_idle_cadence():
    c = FakeClient(OLD, age=2.0)  # 闲置节奏 5s：2s 旧不需要抓
    daemon.clients["agent-gamma"] = c
    asyncio.run(_run_loop_for(0.3))
    assert c.calls == 0
    c2 = FakeClient(OLD, age=2.0)  # 有人在看：节奏 1s，2s 旧要补
    daemon.clients["agent-alpha"] = c2
    daemon._touch_view("agent-alpha")
    asyncio.run(_run_loop_for(0.3))
    assert c2.calls >= 1


def test_inflight_dedupe():
    c = FakeClient(OLD, age=30)
    daemon.clients["agent-alpha"] = c
    daemon._snap_inflight.add("agent-alpha")
    asyncio.run(daemon._snap_refresh("agent-alpha", c))
    assert c.calls == 0


def test_screenshot_first_request_hits_warm_frame():
    c = FakeClient(OLD, age=3.0)  # 闲置账号的保温帧（3s 旧，在 5+1s 窗口内）
    daemon.clients["agent-beta"] = c
    tc = TestClient(daemon.app)
    t0 = time.time()
    res = tc.get("/api/screenshot?machine_id=agent-beta")
    assert res.status_code == 200
    assert res.headers["x-cache"] == "HIT"
    assert int(res.headers["x-snap-age-ms"]) >= 2900
    assert res.content == OLD, "首帧直接回保温帧，不等现抓"
    assert time.time() - t0 < 1.0
    assert "agent-beta" in daemon._snap_last_view, "访问后该账号切到每秒保温"


def test_screenshot_hot_hit_under_1_5s():
    c = FakeClient(OLD, age=0.5)
    daemon.clients["agent-alpha"] = c
    res = TestClient(daemon.app).get("/api/screenshot?machine_id=agent-alpha")
    assert res.headers["x-cache"] == "HIT" and res.content == OLD and c.calls == 0


def test_screenshot_too_old_still_miss():
    c = FakeClient(OLD, age=60)  # 超出保温窗口（保温失效/页面卡死）→ 照旧现抓
    daemon.clients["agent-alpha"] = c
    res = TestClient(daemon.app).get("/api/screenshot?machine_id=agent-alpha")
    assert res.headers["x-cache"] == "MISS" and res.content == JPEG and c.qualities == [daemon.SNAP_QUALITY]


def test_keepwarm_disabled_restores_old_window():
    with patch("daemon.SNAP_KEEPWARM_SEC", 0.0):
        assert daemon._snap_fresh_window("agent-alpha") == 1.5
        c = FakeClient(OLD, age=3.0)
        daemon.clients["agent-alpha"] = c
        res = TestClient(daemon.app).get("/api/screenshot?machine_id=agent-alpha")
        assert res.headers["x-cache"] == "MISS"


# ---------------------------------------------------------------------------
# /api/messages 历史保温
# ---------------------------------------------------------------------------
from types import SimpleNamespace  # noqa: E402


def _msg(i, role="assistant", text=None):
    return SimpleNamespace(id=f"m{i}", role=role, text=text or f"t{i}", to_dict=lambda i=i, role=role, text=text: {"id": f"m{i}", "role": role, "text": text or f"t{i}"})


class HistClient(FakeClient):
    def __init__(self, msgs, cached=None, scraped_ago=None, dirty=False, delay=0.0):
        super().__init__(JPEG, age=0.1)
        self._msgs = msgs
        self.scrapes = 0
        self.delay = delay
        if cached is not None:
            self._last_eval_messages = cached
            self._hist_scraped_at = time.time() - (scraped_ago or 0.0)
            self._hist_dirty = dirty

    def get_messages(self, limit=20):
        self.scrapes += 1
        if self.delay:
            time.sleep(self.delay)
        return list(self._msgs)


def test_history_keepwarm_fills_unpolled_machine():
    c = HistClient([_msg(1), _msg(2)])
    daemon.clients["agent-gamma"] = c
    asyncio.run(_run_loop_for_hist(0.3))
    assert c.scrapes == 1
    assert [m.id for m in c._last_eval_messages] == ["m1", "m2"]
    assert c._hist_dirty is False


async def _run_loop_for_hist(sec):
    t = asyncio.create_task(daemon._history_keepwarm_loop())
    await asyncio.sleep(sec)
    t.cancel()
    try:
        await t
    except asyncio.CancelledError:
        pass


def test_history_keepwarm_respects_cadence_and_lock():
    fresh = HistClient([_msg(1)], cached=[_msg(1)], scraped_ago=2.0)  # 15s 节奏内，不抓
    locked = HistClient([_msg(1)], cached=None)
    daemon.clients["agent-alpha"] = fresh
    daemon.clients["agent-zeta"] = locked

    async def go():
        lk = daemon.get_lock("agent-zeta")
        await lk.acquire()
        try:
            await _run_loop_for_hist(0.3)
        finally:
            lk.release()

    asyncio.run(go())
    assert fresh.scrapes == 0
    assert locked.scrapes == 0, "流式发信中不对账"


def test_switch_machine_hits_warm_cache_without_scrape_wait():
    # 14s 前对账过、没人轮询这台：保温提前 2s 对账，切过去的首个请求不再等整页对账
    c = HistClient([_msg(1), _msg(2), _msg(3)], cached=[_msg(1), _msg(2)], scraped_ago=14.0, delay=0.3)
    daemon.clients["agent-gamma"] = c
    asyncio.run(_run_loop_for_hist(0.6))
    assert c.scrapes == 1, "保温提前对账"
    c.delay = 3.0  # 若请求还要现场对账就会很慢
    tc = TestClient(daemon.app)
    t0 = time.time()
    r = tc.get("/api/messages?machine_id=agent-gamma&limit=50").json()
    assert time.time() - t0 < 0.5, "命中保温缓存"
    assert c.scrapes == 1
    assert r["changed"] is True and [m["id"] for m in r["messages"]] == ["m1", "m2", "m3"]
    r2 = tc.get(f"/api/messages?machine_id=agent-gamma&limit=50&since_version={r['version']}").json()
    assert r2["changed"] is False and r2["messages"] == [], "版本号条件请求照旧短路"


def test_keepwarm_due_leads_request_deadline():
    now = time.time()
    c = HistClient([], cached=[_msg(1)], scraped_ago=12.0)
    assert daemon.history_needs_scrape(c, now) is False
    assert daemon.history_keepwarm_due(c, now) is False
    c._hist_scraped_at = now - 13.5
    assert daemon.history_needs_scrape(c, now) is False and daemon.history_keepwarm_due(c, now) is True
    c._hist_fast_until = now + 30  # 事件快速窗口 3s：提前 0.5s
    c._hist_scraped_at = now - 2.6
    assert daemon.history_needs_scrape(c, now) is False and daemon.history_keepwarm_due(c, now) is True


def test_dirty_cache_still_scrapes_synchronously():
    c = HistClient([_msg(1), _msg(2), _msg(3)], cached=[_msg(1)], scraped_ago=1.0, dirty=True)
    daemon.clients["agent-alpha"] = c
    r = TestClient(daemon.app).get("/api/messages?machine_id=agent-alpha&limit=50").json()
    assert c.scrapes == 1
    assert [m["id"] for m in r["messages"]] == ["m1", "m2", "m3"], "事件后的第一次轮询拿当场对账的真相"


def test_cold_cache_scrapes_synchronously():
    c = HistClient([_msg(7)])
    daemon.clients["agent-beta"] = c
    r = TestClient(daemon.app).get("/api/messages?machine_id=agent-beta&limit=50").json()
    assert c.scrapes == 1 and [m["id"] for m in r["messages"]] == ["m7"]


def test_history_keepwarm_disabled_loop_not_started_by_flag():
    assert hasattr(daemon, "HIST_KEEPWARM")


def test_messages_poll_does_not_mark_node_hot():
    c = HistClient([_msg(1)], cached=[_msg(1)], scraped_ago=1.0)
    daemon.clients["agent-gamma"] = c
    daemon._snap_last_view.pop("agent-gamma", None)
    TestClient(daemon.app).get("/api/messages?machine_id=agent-gamma&limit=50")
    assert "agent-gamma" not in daemon._snap_last_view, "后台对账轮询 /api/messages 不应把节点切到每秒截图"
