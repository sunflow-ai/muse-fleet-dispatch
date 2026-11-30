import os
import http.server
import threading
import pytest
from web_client.storage import dump_storage_state, load_storage_state
from web_client.browser import BrowserSession


def test_inv_06_storage_roundtrip(tmp_path):
    """INV-06: 状态存取闭环验证。
    验证 storage_state.json 导出并重新载入到新会话中，
    Cookies 与 LocalStorage 项完好如初。
    """
    state_file = tmp_path / "storage_state.json"
    html = b"""<!DOCTYPE html><html><body><h1>Storage Test</h1></body></html>"""

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Set-Cookie", "auth_session=sid_abc123; Path=/")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()

    url = f"http://127.0.0.1:{port}"

    try:
        # 1. 建立初始会话写入 LocalStorage 并产生 Cookie
        with BrowserSession(headless=True, profile_dir=str(tmp_path / "p1")) as s1:
            page = s1.page
            page.goto(url)
            page.evaluate("() => localStorage.setItem('device_token', 'dev_token_xyz999')")
            dump_storage_state(s1.context, str(state_file))
            assert os.path.exists(state_file)

        # 2. 建立新会话，在全新 profile 载入 storage_state
        with BrowserSession(headless=True, profile_dir=str(tmp_path / "p2")) as s2:
            load_storage_state(s2.context, str(state_file))
            page2 = s2.page
            page2.goto(url)
            token = page2.evaluate("() => localStorage.getItem('device_token')")
            cookies = s2.context.cookies(url)
            cookie_dict = {c["name"]: c["value"] for c in cookies}

            assert token == "dev_token_xyz999"
            assert cookie_dict.get("auth_session") == "sid_abc123"
    finally:
        server.shutdown()
