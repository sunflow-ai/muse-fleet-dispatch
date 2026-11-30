# -*- coding: utf-8 -*-
import os
import sys
from unittest.mock import MagicMock, patch

CUR_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CUR_DIR not in sys.path:
    sys.path.insert(0, CUR_DIR)

from web_client.client import WebClient, MeseeClient


def test_stop_generation_via_evaluate():
    # D1：点击后须验证页面真正退出生成态：第一次 evaluate 是点击（True），
    # 第二次是验证采样（False = 停止生成按钮已消失）。
    client = WebClient(cookies_file="fake.txt")
    mock_page = MagicMock()
    calls = [0]

    def _eval(expr, *args, **kwargs):
        calls[0] += 1
        # 第 1 次是点击（True），之后是验证采样（False = 页面已退出生成态）。
        return calls[0] == 1

    mock_page.evaluate.side_effect = _eval
    client.session = MagicMock()
    client.session.page = mock_page

    stopped = client.stop_generation()
    assert stopped is True
    assert mock_page.evaluate.call_count == 2


def test_stop_generation_fallback_clicks_stop_button():
    client = WebClient(cookies_file="fake.txt")
    mock_page = MagicMock()
    mock_page.evaluate.return_value = False
    mock_btn = MagicMock()
    mock_btn.count.return_value = 1
    mock_page.locator.return_value = mock_btn
    client.session = MagicMock()
    client.session.page = mock_page

    stopped = client.stop_generation()
    assert stopped is True
    mock_btn.first.click.assert_called_once()


def test_stop_generation_returns_false_when_no_button():
    client = WebClient(cookies_file="fake.txt")
    mock_page = MagicMock()
    mock_page.evaluate.return_value = False
    mock_btn = MagicMock()
    mock_btn.count.return_value = 0
    mock_page.locator.return_value = mock_btn
    client.session = MagicMock()
    client.session.page = mock_page

    stopped = client.stop_generation()
    assert stopped is False


def test_stop_generation_returns_false_when_page_keeps_generating():
    """D1 回归：点了 Stop 但页面仍在生成 → 返回 False（旧代码只凭点击就报 True）。"""
    client = WebClient(cookies_file="fake.txt")
    mock_page = MagicMock()
    # 点击成功，但验证采样永远还在生成态。
    mock_page.evaluate.side_effect = lambda *a, **k: True
    client.session = MagicMock()
    client.session.page = mock_page

    with patch("web_client.client.STOP_VERIFY_SEC", 0.3):
        stopped = client.stop_generation()
    assert stopped is False


def test_stop_generation_retries_then_confirms():
    """D1 回归：第一次点击后仍在生成，第二次点击后停下 → True（旧代码只点一次）。"""
    client = WebClient(cookies_file="fake.txt")
    mock_page = MagicMock()
    calls = [0]

    def _eval(expr, *args, **kwargs):
        calls[0] += 1
        if calls[0] in (1, 3):
            return True  # 第 1 次点击成功；第 2 次点击成功
        # 第 2 次调用是第 1 次验证（True = 仍在生成），第 4 次是第 2 次验证（False = 已停）。
        return calls[0] == 2

    mock_page.evaluate.side_effect = _eval
    client.session = MagicMock()
    client.session.page = mock_page

    stopped = client.stop_generation()
    assert stopped is True
    assert mock_page.evaluate.call_count == 4
