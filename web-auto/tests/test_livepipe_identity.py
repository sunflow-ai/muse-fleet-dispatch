# -*- coding: utf-8 -*-
"""透传聊天身份与版本：client_msg_id 绑定、同文本连发、未确认送达、版本覆盖图片"""
import os
import sys
from unittest.mock import MagicMock

CUR_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CUR_DIR not in sys.path:
    sys.path.insert(0, CUR_DIR)

from web_client.client import WebClient, normalize_user_text  # noqa: E402
from web_client.models import Message  # noqa: E402


def _client(raw):
    c = WebClient(cookies_file="fake.txt")
    c.navigate_if_needed = MagicMock()
    page = MagicMock()
    page.evaluate.return_value = raw
    c.session = MagicMock()
    c.session.page = page
    return c


def _u(i, t):
    return {"id": i, "role": "user", "text": f"你：{t}"}


def _a(i, t):
    return {"id": i, "role": "assistant", "text": t}


def test_normalize_user_text():
    assert normalize_user_text("你：  好  ") == "好"
    assert normalize_user_text("你：要如何解决 根治呢未确认送达") == "要如何解决 根治呢"


def test_same_text_twice_binds_only_new_message():
    c = _client([_u("p1", "好"), _a("p2", "收到")])
    c._last_eval_messages = c.get_messages(limit=50)
    c.register_pending_client_msg("cid-2", "好")
    # 页面还没出现第二条「好」：旧的「好」不能被当作确认
    msgs = c.get_messages(limit=50)
    assert all(m.client_msg_id is None for m in msgs)
    # 第二条「好」出现后绑定到新消息
    c.session.page.evaluate.return_value = [_u("p1", "好"), _a("p2", "收到"), _u("p3", "好")]
    msgs = c.get_messages(limit=50)
    by_id = {m.id: m for m in msgs}
    assert by_id["p3"].client_msg_id == "cid-2"
    assert by_id["p1"].client_msg_id is None


def test_pending_cleared_after_bind_not_stamped_on_later_messages():
    c = _client([_u("p1", "A")])
    c._last_eval_messages = []
    c.register_pending_client_msg("cid-a", "A")
    c.get_messages(limit=50)
    # 之后在网页上直接发的消息不能拿到旧 cid
    c.session.page.evaluate.return_value = [_u("p1", "A"), _a("p2", "ok"), _u("p4", "B")]
    msgs = c.get_messages(limit=50)
    by_id = {m.id: m for m in msgs}
    assert by_id["p1"].client_msg_id == "cid-a"
    assert by_id["p4"].client_msg_id is None


def test_empty_user_text_never_matches():
    c = _client([_u("p1", "")])
    c._last_eval_messages = []
    c.register_pending_client_msg("cid-x", "hello")
    msgs = c.get_messages(limit=50)
    assert msgs[0].client_msg_id is None


def test_undelivered_badge_becomes_status():
    c = _client([_u("p1", "要如何解决 根治呢未确认送达")])
    msgs = c.get_messages(limit=50)
    assert msgs[0].text == "你：要如何解决 根治呢"
    assert msgs[0].to_dict()["delivery"] == "failed"


def test_pending_expires():
    c = _client([])
    c._last_eval_messages = []
    c.register_pending_client_msg("cid-old", "X")
    c._pending_cids[0]["ts"] -= c.PENDING_CID_TTL_SEC + 1
    c.get_messages(limit=50)
    assert c._pending_cids == []


def test_version_changes_when_image_arrives():
    import daemon
    a = [Message(id="p2", role="assistant", text="图来了").to_dict()]
    b = [Message(id="p2", role="assistant", text="图来了", images=[{"src": "x.png"}]).to_dict()]
    assert daemon.compute_messages_version(a) != daemon.compute_messages_version(b)
    assert daemon.compute_messages_version(a, False) != daemon.compute_messages_version(a, True)
    r = daemon.messages_response("agent-alpha", a, daemon.compute_messages_version(a, False), False)
    assert r["changed"] is False and r["messages"] == [] and r["generating"] is False


def test_emoji_badge_and_long_text_still_bind():
    long = "x" * 300
    c = _client([_u("p1", "修好了吗👍"), _u("p2", long + "\n尾巴不同")])
    c._last_eval_messages = []
    c.register_pending_client_msg("c1", "修好了吗")
    c.register_pending_client_msg("c2", long)
    by_id = {m.id: m for m in c.get_messages(limit=50)}
    assert by_id["p1"].client_msg_id == "c1"
    assert by_id["p2"].client_msg_id == "c2"


def test_dom_reply_after_prompt_ignores_old_identical_prompt():
    c = WebClient(cookies_file="fake.txt")
    c._last_eval_messages = [
        Message(id="old", role="user", text="你：1"), Message(id="a0", role="assistant", text="旧回复"),
        Message(id="new", role="user", text="你：1"), Message(id="a1", role="assistant", text="选吧", buttons=["A", "B"]),
    ]
    r = c._dom_reply_after_prompt("1", None, {"old"})
    assert r is not None and r.id == "a1"
    c._last_eval_messages = c._last_eval_messages[:2]
    assert c._dom_reply_after_prompt("1", None, {"old"}) is None


def test_binding_follows_temp_id_to_final_id():
    c = _client([_u("tmp-1", "你好")])
    c._last_eval_messages = []
    c.register_pending_client_msg("c9", "你好")
    assert c.get_messages(limit=50)[0].client_msg_id == "c9"
    c.session.page.evaluate.return_value = [_u("real-1", "你好👍"), _a("a1", "hi")]
    assert c.get_messages(limit=50)[0].client_msg_id == "c9"


def _queue_box():
    import threading

    return {"done": threading.Event(), "result": False, "error": None,
            "cancelled": False, "expired": False, "executed": False}


def test_cancelled_queued_click_is_skipped():
    c = WebClient(cookies_file="fake.txt")
    c.click_action = MagicMock(return_value=True)
    box = _queue_box()
    box["cancelled"] = True
    c.action_queue.put(("click", "任意按钮", box))
    c.process_queued_actions()
    assert box["done"].is_set()
    assert not box["executed"]
    c.click_action.assert_not_called()


def test_queued_click_executes_and_reports():
    c = WebClient(cookies_file="fake.txt")
    c.click_action = MagicMock(return_value=True)
    box = _queue_box()
    c.action_queue.put(("click", "任意按钮", box))
    c.process_queued_actions()
    assert box["done"].is_set() and box["result"] is True and box["executed"] is True


def test_expire_queued_actions_wakes_waiter():
    c = WebClient(cookies_file="fake.txt")
    box = _queue_box()
    c.action_queue.put(("click", "任意按钮", box))
    c.expire_queued_actions("生成已结束，排队点击已失效")
    assert box["done"].is_set()
    assert box["expired"] is True
    assert box["error"]
