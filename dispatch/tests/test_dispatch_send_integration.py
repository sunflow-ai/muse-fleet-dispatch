# -*- coding: utf-8 -*-
import json
import os
import shutil
import tempfile
import pytest

from dispatch.server import db as D
from dispatch.server import turns as T
from dispatch.server import threads as TH
from dispatch.server import muse_daemon

@pytest.fixture
def clean_env(monkeypatch):
    d = tempfile.mkdtemp()
    db_file = os.path.join(d, "test_dispatch.db")
    monkeypatch.setattr(D, "DB_PATH", db_file)
    D._init_db()
    with D._LOCK:
        c = D._db()
        c.execute("INSERT OR REPLACE INTO machines(id, display_name, token_hash, created_at, revoked) VALUES('muse-5', 'muse-5', 'x', 0, 0)")
        c.commit()
        c.close()
    yield d
    shutil.rmtree(d, ignore_errors=True)

def test_start_thread_dispatches(clean_env, monkeypatch):
    calls = []
    monkeypatch.setattr(muse_daemon, "dispatch_chat_streaming", lambda tid, mid, text, th: calls.append((tid, mid, text, th)))

    res = T.start_thread("muse-5", "测试任务提示词", title="测试任务", created_by="人:admin")
    tid = res["id"]
    assert res["status"] == "queued"
    assert len(calls) == 1
    assert calls[0][0] == tid
    assert calls[0][1] == "muse-5"
    assert calls[0][2] == "测试任务提示词"

def test_post_message_dispatches(clean_env, monkeypatch):
    calls = []
    monkeypatch.setattr(muse_daemon, "dispatch_chat_streaming", lambda tid, mid, text, th: calls.append((tid, mid, text, th)))

    res = T.start_thread("muse-5", "初始任务", title="初始", created_by="人:admin")
    tid = res["id"]

    th_res = TH.post_message(tid, "这是续聊内容", actor="人:admin")
    assert th_res["ok"] is True
    assert len(calls) == 2
    assert calls[1][2] == "这是续聊内容"
