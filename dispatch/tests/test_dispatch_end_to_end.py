# -*- coding: utf-8 -*-
import os
import shutil
import tempfile
import time
import pytest
from unittest.mock import patch, MagicMock

from dispatch.server import init, turns as T, threads as TH, db as D, muse_daemon

@pytest.fixture
def e2e_env(monkeypatch):
    d = tempfile.mkdtemp()
    db_file = os.path.join(d, "test_dispatch.db")
    monkeypatch.setattr(D, "DB_PATH", db_file)
    init()
    with D._LOCK:
        c = D._db()
        c.execute("INSERT OR REPLACE INTO machines(id, display_name, token_hash, created_at, revoked) VALUES('muse-5', 'muse-5', 'x', 0, 0)")
        c.commit()
        c.close()
    yield d
    shutil.rmtree(d, ignore_errors=True)

def test_full_streaming_lifecycle(e2e_env):
    mock_resp_lines = [
        b'data: {"type": "status", "status": "sent"}\n',
        b'data: {"type": "delta", "text": "hello"}\n',
        b'data: {"type": "delta", "text": " world"}\n',
        b'data: {"type": "done", "full_text": "hello world", "buttons": ["btn1"]}\n'
    ]

    with patch("urllib.request.urlopen") as mock_urlopen:
        mock_resp = MagicMock()
        mock_resp.__iter__.return_value = mock_resp_lines
        mock_urlopen.return_value.__enter__.return_value = mock_resp

        res = T.start_thread("muse-5", "测试端到端全流程", title="全流程测试", created_by="人:admin")
        tid = res["id"]

        # 等待后台线程执行完成 (最多 3s)
        for _ in range(15):
            time.sleep(0.2)
            t = T.get_turn(tid)
            if t and t["status"] == "done":
                break

        t = T.get_turn(tid)
        assert t["status"] == "done"
        assert t["result_summary"] == "hello world"

        evs = T.get_events(tid)
        output_events = [e for e in evs.get("events", []) if e.get("kind") == "output"]
        assert len(output_events) == 1
        assert output_events[0]["text"] == "hello world"
