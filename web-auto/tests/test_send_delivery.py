# -*- coding: utf-8 -*-
"""发送送达校验：Enter 之后必须在页面上看到这条用户消息，否则抛 SendNotDelivered，流以 not_delivered 错误结束。"""
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

CUR_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CUR_DIR not in sys.path:
    sys.path.insert(0, CUR_DIR)

from web_client import client as wc  # noqa: E402
from web_client.client import WebClient, SendNotDelivered, delivery_snippet  # noqa: E402


def make_client():
    c = WebClient(cookies_file="fake.txt")
    sess = MagicMock()
    c.session = sess
    c.is_locked = False
    c.is_logged_in = MagicMock(return_value=True)
    c.capture_screenshot = MagicMock()
    c._wait_generation_idle = MagicMock(return_value=True)
    c._get_latest_assistant_message = MagicMock(return_value=None)
    c.navigate_if_needed = MagicMock()
    return c, sess.page


def make_box(values):
    """box.evaluate 依次返回：残留检查、键入后校验、Enter 后残留、（未送达时）再查残留"""
    box = MagicMock()
    it = iter(values)
    box.evaluate.side_effect = lambda *_a, **_k: next(it, "")
    return box


BEFORE = {"users": [{"id": "u1", "text": "你好"}], "occ": 0}


@pytest.fixture(autouse=True)
def _no_motor():
    with patch.object(wc.BiometricMotor, "human_click"), patch.object(wc.BiometricMotor, "human_type"), \
            patch.object(wc.BiometricMotor, "human_paste"), patch.object(wc.BiometricMotor, "press_key") as pk, \
            patch.object(wc.BiometricMotor, "post_action_relax_and_dwell"):
        yield pk


def test_snippet_strips_emoji_and_whitespace():
    assert delivery_snippet("  算了\n 不搞了  ") == "算了 不搞了"
    assert delivery_snippet("好的😀谢谢你们大家") == "谢谢你们大家"
    assert len(delivery_snippet("x" * 100)) == 24


def test_delivered_how_rules():
    snip = "你token还有多少啊"
    after_item = {"users": BEFORE["users"] + [{"id": "u2", "text": "你token还有多少啊"}], "occ": 1}
    assert WebClient._delivered_how(BEFORE, after_item, snip) == "item"
    # 页面无 id：按数量增加判定
    b = {"users": [{"id": "", "text": "a"}], "occ": 0}
    a = {"users": [{"id": "", "text": "a"}, {"id": "", "text": snip}], "occ": 1}
    assert WebClient._delivered_how(b, a, snip) == "item"
    # 没有新气泡但正文出现次数增加（排队条等形态）
    assert WebClient._delivered_how(BEFORE, {"users": BEFORE["users"], "occ": 1}, snip) == "text"
    # 片段太短不采信正文计数
    assert WebClient._delivered_how(BEFORE, {"users": BEFORE["users"], "occ": 3}, "好") is None
    # 新气泡文本不匹配 = 未送达
    other = {"users": BEFORE["users"] + [{"id": "u3", "text": "别的"}], "occ": 0}
    assert WebClient._delivered_how(BEFORE, other, snip) is None


def test_send_confirmed_only_after_bubble_appears(caplog):
    c, page = make_client()
    c._locate_composer = MagicMock(return_value=make_box(["", "你token还有多少啊", ""]))
    seq = [BEFORE, BEFORE, BEFORE, {"users": BEFORE["users"] + [{"id": "u2", "text": "你token还有多少啊"}], "occ": 1}]
    c._delivery_snapshot = MagicMock(side_effect=lambda s: seq.pop(0) if len(seq) > 1 else seq[0])
    caplog.set_level("INFO", logger="web_client")
    c.send_message("你token还有多少啊", wait=False)
    assert c._last_send_delivery == "item"
    assert any("已确认送达:item" in r.message for r in caplog.records)
    c._wait_generation_idle.assert_called()  # 打字前先等停止过渡结束
    c.capture_screenshot.assert_called_with(quality=55)  # 送达后立即刷新视口快照


def test_post_send_snapshot_refreshed_before_sent_status():
    """验证 stream_message 在发信确认送达后、yield sent 回执前，视口快照已被捕获"""
    c, page = make_client()
    c.navigate_if_needed = MagicMock()
    page.evaluate.return_value = {"users": [], "assts": [], "count": 0}
    c.send_message = MagicMock()
    c.capture_screenshot = MagicMock()
    # 模拟进入生成流后快速退出
    gen = c.stream_message("测试消息", timeout_sec=0.1, poll_interval=0.01)
    ev = next(gen)
    # v2：sent 回执带 dom_msg_id（mock send 未走 _await_delivery，故为 None）
    assert ev == {"type": "status", "status": "sent", "message": "已键入并发送至页面",
                  "dom_msg_id": None}
    assert c.capture_screenshot.called


def test_capture_screenshot_fallback_downgrades_webp_to_jpeg():
    """验证 CDP 不可用时标准截屏降级将 webp 安全转为 jpeg（规避 Playwright 原生类型报错）"""
    c = WebClient(cookies_file="fake.txt")
    mock_session = MagicMock()
    mock_page = MagicMock()
    mock_page.is_closed.return_value = False
    mock_session.page = mock_page
    c.session = mock_session
    c._cdp_session = None
    c._get_cdp = MagicMock(return_value=None)
    mock_page.screenshot.return_value = b"fake-jpeg-bytes"

    res = c.capture_screenshot(quality=55, fmt="webp")
    assert res == b"fake-jpeg-bytes"
    mock_page.screenshot.assert_called_once_with(type="jpeg", quality=55, animations="disabled")
    assert c.last_screenshot_bytes == b"fake-jpeg-bytes"


def test_send_raises_when_message_never_appears(caplog, monkeypatch):
    c, page = make_client()
    c._locate_composer = MagicMock(return_value=make_box(["", "算了 不搞了", "", ""]))
    c._delivery_snapshot = MagicMock(return_value=BEFORE)
    monkeypatch.setattr(c, "_await_delivery", lambda before, snip, t: None)
    caplog.set_level("INFO", logger="web_client")
    with pytest.raises(SendNotDelivered):
        c.send_message("算了 不搞了", wait=False)
    assert not any(r.message.startswith("Sent prompt") for r in caplog.records)


def test_send_retries_once_when_text_bounced_back(_no_motor, monkeypatch):
    c, page = make_client()
    # Enter 后残留检查返回原文 → 触发发送按钮兜底；未送达后再查仍是原文 → 等空闲再 Enter 一次
    c._locate_composer = MagicMock(return_value=make_box(["", "算了 不搞了", "算了 不搞了", "算了 不搞了"]))
    c._delivery_snapshot = MagicMock(return_value=BEFORE)
    page.locator.return_value.count.return_value = 0
    results = iter([None, "item"])
    monkeypatch.setattr(c, "_await_delivery", lambda before, snip, t: next(results))
    c.send_message("算了 不搞了", wait=False)
    assert _no_motor.call_count == 2  # 首次 Enter + 重试 Enter
    assert c._last_send_delivery == "item"


def test_stream_reports_not_delivered_and_drops_pending_cid():
    c, page = make_client()
    c.navigate_if_needed = MagicMock()
    page.evaluate.return_value = {"users": [], "assts": [], "count": 0}
    c.send_message = MagicMock(side_effect=SendNotDelivered("消息未出现在页面上（未送达）: x"))
    events = list(c.stream_message("x", client_msg_id="cid-1", timeout_sec=2, poll_interval=0.01))
    assert events == [{"type": "error", "code": "not_delivered", "message": "消息未出现在页面上（未送达）: x"}]
    assert not any(p["cid"] == "cid-1" for p in c._pending_cids)
    assert c._active_prompt is None


@pytest.mark.skipif(__import__("shutil").which("node") is None, reason="Node.js not installed")
@pytest.mark.parametrize("name", ["JS_STOP_GEN_VISIBLE", "JS_DELIVERY_SNAPSHOT"])
def test_new_js_syntax(name):
    import subprocess
    res = subprocess.run(["node", "-e", f"const fn = {getattr(wc, name)};"], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
