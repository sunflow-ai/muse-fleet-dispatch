# -*- coding: utf-8 -*-
"""Domain rename (task→turn) contract tests.

Panel boundary speaks turns/turn_id; machine/MCP wire keeps task_id/task/tasks.
"""
import hashlib
import hmac
import json
import os
import sqlite3

import pytest

from dispatch.server import db as D
from dispatch.server import turns as T
from dispatch.server import threads as TH
from dispatch.server import admin as A
from dispatch.server import routes as R
from dispatch.server import muse_daemon


@pytest.fixture
def machine(monkeypatch):
    monkeypatch.setattr(muse_daemon, "dispatch_chat_streaming", lambda *a, **k: None)
    with D._LOCK:
        c = D._db()
        c.execute("INSERT OR REPLACE INTO machines(id, display_name, token_hash, created_at, revoked)"
                  " VALUES('muse-5', 'muse-5', 'x', 0, 0)")
        c.commit()
        c.close()
    return "muse-5"


class FakeH:
    """Minimal handler stand-in for routes.handle_rest (browser actor)."""

    def __init__(self, path, body=None):
        self.path = path
        self.headers = {}
        self._body = lambda: json.dumps(body or {}).encode("utf-8")
        self._authed = lambda: "tok"
        self._same_origin = lambda: True
        self._entry = lambda: "admin"
        tok = "tok"
        self.headers["X-WB-CSRF"] = hmac.new(tok.encode(), b"wb-csrf-v2", hashlib.sha256).hexdigest()[:40]

    def _path(self):
        return self.path


@pytest.fixture
def capture(monkeypatch):
    out = {}

    def fake_json(h, obj, status=200):
        out["obj"] = obj
        out["status"] = status
        return True

    monkeypatch.setattr(D, "_json_out", fake_json)
    return out


# (1) start_thread returns thr_ thread_id and trn_ turn_id
def test_start_thread_ids(machine):
    res = T.start_thread(machine, "你好", title="会话", created_by="人:admin")
    assert res["thread_id"].startswith("thr_")
    assert res["turn_id"].startswith("trn_")
    assert res["id"] == res["turn_id"]
    assert res["status"] == "queued"


# (2) _new_turn yields trn_
def test_new_turn_id(machine):
    res = T.start_thread(machine, "根轮次", created_by="人:admin")
    with D._LOCK:
        c = D._db()
        try:
            r = D._row(c, res["turn_id"])
            tid = T._new_turn(c, r, "续聊", "人:admin")
            c.commit()
        finally:
            c.close()
    assert tid.startswith("trn_")


# (3) GET /threads/:id with an old root turn id resolves to the canonical thread
def test_thread_route_resolves_old_root_id(machine, capture):
    with D._LOCK:
        c = D._db()
        c.execute("INSERT INTO turns(id, machine_id, title, prompt, status, created_at, thread_id, kind)"
                  " VALUES('tsk_old_root', 'muse-5', '旧根', 'p', 'done', 1, 'thr_canon', 'task')")
        D._event(c, "tsk_old_root", "user", "p")
        c.commit()
        c.close()
    h = FakeH("/api/v1/dispatch/threads/tsk_old_root")
    assert R.handle_rest(h, "GET", h.path) is True
    obj = capture["obj"]
    assert obj["thread_id"] == "thr_canon"
    assert "turns" in obj and "tasks" not in obj
    assert "task_id" not in obj
    assert obj["turns"][0]["events"][0]["turn_id"] == "tsk_old_root"


# (4) schema migration is idempotent on an old-schema DB
def test_migration_idempotent(monkeypatch, tmp_path):
    old = str(tmp_path / "old.db")
    c = sqlite3.connect(old)
    c.executescript("""
    CREATE TABLE machines(id TEXT PRIMARY KEY, display_name TEXT, token_hash TEXT NOT NULL,
      created_at REAL NOT NULL, last_seen_at REAL, last_heartbeat_at REAL);
    CREATE TABLE tasks(id TEXT PRIMARY KEY, machine_id TEXT, title TEXT, prompt TEXT, status TEXT,
      created_by TEXT, created_at REAL, claimed_by TEXT, claimed_at REAL, lease_until REAL,
      started_at REAL, finished_at REAL, cancel_requested INTEGER NOT NULL DEFAULT 0,
      result_summary TEXT, error TEXT);
    CREATE TABLE events(id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, seq INTEGER,
      kind TEXT, text TEXT, created_at REAL, UNIQUE(task_id, seq));
    CREATE TABLE decisions(id TEXT PRIMARY KEY, task_id TEXT NOT NULL, qid TEXT NOT NULL,
      event_seq INTEGER, question TEXT, options TEXT, allow_text INTEGER NOT NULL DEFAULT 0,
      expires_at REAL, status TEXT, answer_option TEXT, answer_label TEXT, answer_text TEXT,
      answered_by TEXT, answered_at REAL, follow_up_task_id TEXT, created_at REAL, UNIQUE(task_id, qid));
    CREATE TABLE files(id TEXT PRIMARY KEY, upload_id TEXT UNIQUE, task_id TEXT NOT NULL, sha256 TEXT,
      size INTEGER, name TEXT, mime TEXT, kind TEXT, meta TEXT, source TEXT, status TEXT,
      received TEXT, uploader TEXT, created_at REAL, ready_at REAL);
    CREATE TABLE mailbox_seen(message_id TEXT PRIMARY KEY, task_id TEXT, kind TEXT, created_at REAL);
    INSERT INTO tasks(id, machine_id, title, prompt, status, created_at) VALUES('tsk_legacy','m','t','p','done',1);
    INSERT INTO events(task_id, seq, kind, text, created_at) VALUES('tsk_legacy',1,'user','p',1);
    """)
    c.commit()
    c.close()
    monkeypatch.setattr(D, "DB_PATH", old)
    D._init_db()
    D._init_db()  # second run must be a no-op, not an error
    c = sqlite3.connect(old)
    tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "turns" in tables and "tasks" not in tables
    assert "mailbox_seen" not in tables
    ev = {r[1] for r in c.execute("PRAGMA table_info(events)")}
    assert "turn_id" in ev and "task_id" not in ev
    dec = {r[1] for r in c.execute("PRAGMA table_info(decisions)")}
    assert "turn_id" in dec and "follow_up_turn_id" in dec
    assert "task_id" not in dec and "follow_up_task_id" not in dec
    fi = {r[1] for r in c.execute("PRAGMA table_info(files)")}
    assert "turn_id" in fi and "task_id" not in fi
    # legacy row preserved under its original id
    assert c.execute("SELECT id FROM turns WHERE id='tsk_legacy'").fetchone()[0] == "tsk_legacy"
    assert c.execute("SELECT turn_id FROM events WHERE seq=1").fetchone()[0] == "tsk_legacy"
    c.close()


# (5) POST /threads creates a thread
def test_post_threads_creates(machine, capture):
    h = FakeH("/api/v1/dispatch/threads", {"machine_id": machine, "prompt": "新会话", "title": "标题"})
    assert R.handle_rest(h, "POST", h.path) is True
    obj = capture["obj"]
    assert obj["thread_id"].startswith("thr_")
    assert obj["turn_id"].startswith("trn_")
    assert obj["status"] == "queued"


# (6) ui_state derivation
def test_ui_state_derivation():
    assert A._ui_state({"status": "running"}, 1) == ("needs_you", "等你拍板")
    assert A._ui_state({"status": "running"}, 0) == ("working", "正在操作浏览器")
    assert A._ui_state({"status": "queued"}, 0) == ("working", "正在操作浏览器")
    assert A._ui_state({"status": "failed"}, 0) == ("error", "回复出错")
    assert A._ui_state({"status": "done"}, 0) == ("idle", "空闲")
    assert A._ui_state({"status": "cancelled"}, 0) == ("idle", "空闲")


def test_list_threads_ui_state(machine):
    with D._LOCK:
        c = D._db()
        c.execute("INSERT INTO turns(id, machine_id, title, prompt, status, created_at, thread_id, kind, awaiting)"
                  " VALUES('trn_idle', 'muse-5', 't', 'p', 'done', 1, 'thr_idle', 'turn', 0)")
        c.commit()
        c.close()
    rows = A.list_threads()["threads"]
    row = next(r for r in rows if r["thread_id"] == "thr_idle")
    assert row["ui_state"] == "idle"
    assert row["reason"] == "空闲"
    assert row["latest_turn_id"] == "trn_idle"
    assert "latest_task_id" not in row
    assert "trace" not in row


# (7) machine wire still emits task_id
def test_ev_out_machine_wire():
    e = {"id": 5, "turn_id": "trn_x", "seq": 1, "kind": "user", "text": "hi", "created_at": 1}
    m = D._ev_out(e, wire="machine")
    assert m["task_id"] == "trn_x" and "turn_id" not in m
    p = D._ev_out(e, wire="panel")
    assert p["turn_id"] == "trn_x" and "task_id" not in p
    t = {"id": "trn_x", "status": "running"}
    assert "task" in D._ev_out(e, t, wire="machine")
    assert "turn" in D._ev_out(e, t, wire="panel")


def test_get_events_machine_wire(machine, capture):
    res = T.start_thread(machine, "线缆", created_by="人:admin")
    tid = res["turn_id"]
    d = T.get_events(tid)
    assert "task" in d and "turn" not in d
    h = FakeH("/api/v1/dispatch/tasks/%s/events" % tid)
    assert R.handle_rest(h, "GET", h.path) is True
    assert "task" in capture["obj"]