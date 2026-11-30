# fix-01 的 POST 分支鉴权检查（routes.py handle_rest POST 入口：
# _actor == "none" 时直接 401，不读 body、不分发）。舰队面板审阅观察 1：
# 该 hunk 此前无测试覆盖（仅 GET 分支有 401 用例），现补。
from unittest.mock import MagicMock, patch


def _handler(path):
    h = MagicMock()
    h.path = path
    h.headers = {}
    h._entry = lambda: "admin"
    return h


def test_post_live_unauthed_returns_401_before_dispatch():
    from dispatch.server import routes
    h = _handler("/api/v1/dispatch/live/agent-alpha/input")
    with patch("dispatch.server.routes._actor", return_value=("none", None)), \
         patch("dispatch.server.live_gateway.route") as mock_route:
        routes.handle_rest(h, "POST", "/api/v1/dispatch/live/agent-alpha/input")
        h.send_response.assert_called_with(401)
        mock_route.assert_not_called()


def test_post_click_unauthed_returns_401_before_dispatch():
    from dispatch.server import routes
    h = _handler("/api/v1/dispatch/click")
    with patch("dispatch.server.routes._actor", return_value=("none", None)), \
         patch("dispatch.server.web_daemon.click_button") as mock_click:
        routes.handle_rest(h, "POST", "/api/v1/dispatch/click")
        h.send_response.assert_called_with(401)
        mock_click.assert_not_called()


def test_post_live_authed_reaches_gateway():
    # 阳性对照：已登录时不 401，正常分发到 live_gateway（防测试空转）。
    from dispatch.server import routes
    h = _handler("/api/v1/dispatch/live/agent-alpha/input")
    with patch("dispatch.server.routes._actor", return_value=("admin", None)), \
         patch("dispatch.server.routes._read_body", return_value=({}, None)), \
         patch("dispatch.server.live_gateway.route") as mock_route:
        routes.handle_rest(h, "POST", "/api/v1/dispatch/live/agent-alpha/input")
        mock_route.assert_called_once()
        assert all(c.args[0] != 401 for c in h.send_response.call_args_list)
