# -*- coding: utf-8 -*-
"""Daemon 视口截图 ETag 与 304 条件请求单元测试"""
import hashlib
import os
import sys
from unittest.mock import MagicMock, patch
from fastapi.testclient import TestClient

CUR_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CUR_DIR not in sys.path:
    sys.path.insert(0, CUR_DIR)

from daemon import app


def test_screenshot_etag_and_304():
    mock_bytes = b"\xff\xd8\xff\xe0\x00\x10JFIF_fake_image_for_test"
    expected_etag = f'"{hashlib.md5(mock_bytes).hexdigest()}"'

    mock_client = MagicMock()
    mock_client.last_screenshot_bytes = mock_bytes
    mock_client.last_screenshot_time = 1e9
    mock_client.page.screenshot.return_value = mock_bytes
    mock_client.session._page.is_closed.return_value = False

    with patch("daemon.peek_client", return_value=mock_client), \
         patch("daemon._page_alive", return_value=True):
        tc = TestClient(app)

        # 1. 首次请求：返回 200，并且携带 ETag 响应头
        res1 = tc.get("/api/screenshot?machine_id=agent-alpha")
        assert res1.status_code == 200
        assert res1.headers.get("ETag") == expected_etag
        assert res1.content == mock_bytes

        # 2. 条件请求：If-None-Match 相同，返回 304 Not Modified，body 为空
        res2 = tc.get(
            "/api/screenshot?machine_id=agent-alpha",
            headers={"If-None-Match": expected_etag}
        )
        assert res2.status_code == 304
        assert len(res2.content) == 0
        assert res2.headers.get("ETag") == expected_etag

        # 3. 条件请求：If-None-Match 不匹配，返回 200 与最新图片
        res3 = tc.get(
            "/api/screenshot?machine_id=agent-alpha",
            headers={"If-None-Match": '"different-etag"'}
        )
        assert res3.status_code == 200
        assert res3.headers.get("ETag") == expected_etag
        assert res3.content == mock_bytes
