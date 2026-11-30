# -*- coding: utf-8 -*-
import io
import threading
import time
from unittest.mock import MagicMock
from dispatch.server import routes


def test_drain_sse_sets_flag_and_exits_loop():
    routes.reset_drain_sse()
    assert not routes._DRAIN_EVENT.is_set()

    buf = io.BytesIO()
    h = MagicMock()
    h.wfile = buf

    def _trigger_drain():
        time.sleep(0.05)
        routes.drain_sse(timeout=1.0)

    t = threading.Thread(target=_trigger_drain)
    t.start()

    routes.sse(h, after=0)
    t.join()

    output = buf.getvalue()
    assert b"event: bye" in output
    assert b"0\r\n\r\n" in output
    assert routes._DRAIN_EVENT.is_set()

    routes.reset_drain_sse()
    assert not routes._DRAIN_EVENT.is_set()
