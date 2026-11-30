"""/api/messages 历史缓存：事件驱动 + 定时对账，不再每次轮询都抓整页 DOM"""
import os
import sys
import time
from unittest.mock import patch

from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import daemon  # noqa: E402
from daemon import app  # noqa: E402
from web_client.models import Message  # noqa: E402


class FakeClient:
    is_locked = False
    lock_reason = ""
    is_rate_limited = False

    def __init__(self):
        self.calls = 0
        self.msgs = [Message(id="u1", role="user", text="你：hi"), Message(id="a1", role="assistant", text="hello")]

    def get_messages(self, limit=20):
        self.calls += 1
        return list(self.msgs)[-limit:]


def _get(tc, **q):
    qs = "&".join(f"{k}={v}" for k, v in q.items())
    return tc.get(f"/api/messages?limit=50&machine_id=histtest&{qs}").json()


def test_polls_served_from_cache_between_reconciles():
    fc = FakeClient()
    with patch("daemon.peek_client", return_value=fc):
        tc = TestClient(app)
        d1 = _get(tc)
        assert fc.calls == 1 and d1["changed"] and len(d1["messages"]) == 2
        for _ in range(10):
            d = _get(tc, since_version=d1["version"])
            assert d["changed"] is False and d["version"] == d1["version"]
        assert fc.calls == 1


def test_reconcile_interval_catches_external_change():
    fc = FakeClient()
    with patch("daemon.peek_client", return_value=fc):
        tc = TestClient(app)
        d1 = _get(tc)
        fc.msgs.append(Message(id="a2", role="assistant", text="页面外部新消息", images=[{"src": "x.png"}]))
        assert _get(tc, since_version=d1["version"])["changed"] is False  # 对账前仍是缓存
        fc._hist_scraped_at -= daemon.HIST_RECONCILE_SEC + 0.1
        d2 = _get(tc, since_version=d1["version"])
        assert d2["changed"] is True and d2["messages"][-1]["id"] == "a2" and fc.calls == 2


def test_event_marks_dirty_and_opens_fast_window():
    fc = FakeClient()
    with patch("daemon.peek_client", return_value=fc):
        tc = TestClient(app)
        d1 = _get(tc)
        fc.msgs[-1] = Message(id="a1", role="assistant", text="hello", files=[{"name": "r.pdf", "url": "u"}])
        daemon.mark_history_dirty("histtest", fc, "test")
        d2 = _get(tc, since_version=d1["version"])
        assert fc.calls == 2 and d2["changed"] is True
        # 快速窗口：HIST_FAST_SEC 之后即再对账，而不是等 HIST_RECONCILE_SEC
        fc._hist_scraped_at = time.time() - daemon.HIST_FAST_SEC - 0.1
        _get(tc)
        assert fc.calls == 3


def test_locked_path_unchanged_no_scrape():
    fc = FakeClient()
    fc._last_eval_messages = list(fc.msgs)
    fc._active_prompt = "新问题"
    fc._active_client_msg_id = "c1"
    fc._latest_stream_data = {"text": "正在回"}
    lock = daemon.get_lock("histtest")

    with patch("daemon.peek_client", return_value=fc):
        tc = TestClient(app)
        with patch.object(type(lock), "locked", return_value=True):
            d = _get(tc)
        assert fc.calls == 0 and d["generating"] is True
        ids = [m["id"] for m in d["messages"]]
        assert ids[-2:] == ["u-c1", "s-c1"]


def test_empty_page_retries_on_fast_interval():
    fc = FakeClient()
    fc.msgs = []
    with patch("daemon.peek_client", return_value=fc):
        tc = TestClient(app)
        assert _get(tc)["messages"] == []
        fc.msgs = [Message(id="u1", role="user", text="你：hi")]
        fc._hist_scraped_at = time.time() - daemon.HIST_FAST_SEC - 0.1
        assert len(_get(tc)["messages"]) == 1 and fc.calls == 2


def test_cold_start_served_from_disk_cache(tmp_path):
    disk_data = [{"id": "m1", "role": "assistant", "text": "cached from disk", "buttons": [], "images": [], "files": []}]
    with patch("daemon.peek_client", return_value=None), \
         patch("daemon._load_hist_disk_cache", return_value=disk_data), \
         patch("daemon.run_for_account") as mock_run:
        tc = TestClient(app)
        d = _get(tc)
        assert d["success"] is True
        assert d["warming_up"] is True
        assert len(d["messages"]) == 1
        assert d["messages"][0]["text"] == "cached from disk"


def test_cold_start_timeout_returns_warming_up():
    import asyncio
    async def slow_init(*args, **kwargs):
        await asyncio.sleep(10)
    with patch("daemon.peek_client", return_value=None), \
         patch("daemon._load_hist_disk_cache", return_value=None), \
         patch("daemon.run_for_account", side_effect=slow_init):
        tc = TestClient(app)
        # 覆写超时测试
        with patch("asyncio.wait_for", side_effect=asyncio.TimeoutError):
            d = _get(tc)
            assert d["success"] is True
            assert d["warming_up"] is True
            assert d["messages"] == []
