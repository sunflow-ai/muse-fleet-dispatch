# -*- coding: utf-8 -*-
"""web_client.dom 单元测试：验证 DOM 解析、Markdown 生成与送达算法契约"""

from web_client.dom import (
    normalize_user_text,
    delivery_snippet,
    delivered_how,
    parse_sidebar_data,
    SendNotDelivered,
    UNDELIVERED_MARK,
)


def test_normalize_user_text():
    assert normalize_user_text("你：你好世界") == "你好世界"
    assert normalize_user_text("我: 测试消息") == "测试消息"
    assert normalize_user_text(f"发送中的消息{UNDELIVERED_MARK}") == "发送中的消息"
    assert normalize_user_text("  多余   空白   字符  ") == "多余 空白 字符"


def test_delivery_snippet():
    assert delivery_snippet("这是一段长文本用于送达验证") == "这是一段长文本用于送达验证"
    assert len(delivery_snippet("a" * 50)) == 24
    assert delivery_snippet("你好😀世界大") == "世界大"


def test_delivered_how():
    before = {"users": [{"id": "1", "text": "前序"}], "occ": 1}
    after_item = {"users": [{"id": "1", "text": "前序"}, {"id": "2", "text": "新的测试内容"}], "occ": 2}
    assert delivered_how(before, after_item, "测试内容") == "item"

    after_text = {"users": [{"id": "1", "text": "前序"}], "occ": 3}
    assert delivered_how(before, after_text, "排队中的内容") == "text"


def test_parse_sidebar_data():
    raw_data = {
        "lines": [
            "Desktop-Worker-01",
            "已连接",
            "预定任务",
            "每小时健康检查",
            "今天",
            "完成了数据同步",
        ],
        "raw_text": "Desktop-Worker-01\n已连接\n预定任务\n每小时健康检查\n今天\n完成了数据同步",
    }
    status = parse_sidebar_data(raw_data)
    assert status is not None
    assert status.machine_name == "Desktop-Worker-01"
    assert status.connected is True
    assert "每小时健康检查" in status.scheduled_tasks
    assert len(status.recent_activities) == 1
    assert status.recent_activities[0]["item"] == "完成了数据同步"


def test_send_not_delivered_exception():
    try:
        raise SendNotDelivered("消息发送未送达")
    except RuntimeError as e:
        assert isinstance(e, SendNotDelivered)
        assert "未送达" in str(e)
