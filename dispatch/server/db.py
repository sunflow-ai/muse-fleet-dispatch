# -*- coding: utf-8 -*-
"""SQLite WAL 存储引擎、事务锁、表结构定义与迁移"""
import hashlib
import hmac
import os
import secrets
import sqlite3
import sys
import threading
import time
from datetime import datetime, timedelta, timezone

from .bus import NConn, BUS

class Conflict(Exception):
    """幂等冲突 / 只能答一次 → HTTP 409。"""


class TooMany(Exception):
    """限流 → HTTP 429。"""


BASE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DATA_DIR = os.path.join(BASE, "data")
DB_PATH = os.path.join(DATA_DIR, "dispatch.db")
STATIC_DIR = os.path.join(BASE, "static", "dispatch")
PAGE_PATH = "/dispatch/"

LEASE_S = 180            # 认领租约：机器每 30s 心跳续租，过期未续租自动回队列
AGENT_LEASE_S = 86400    # 主 agent 认领后保底 24h 租期续租，无任何 600 秒超时限制
HEARTBEAT_S = 30
MAX_PROMPT = 20000       # prompt 上限 20KB
MAX_CHUNK = 8000         # 单次 append 上限 8KB
MAX_TITLE = 80
CST = timezone(timedelta(hours=8))

S = {}
_LOCK = threading.RLock()
ENABLED = {"ok": False, "error": None}


def _now():
    return time.time()


def _iso(ts=None):
    if ts is None:
        ts = _now()
    if isinstance(ts, str):
        if "T" in ts or "+" in ts or "-" in ts:
            return ts
        try:
            ts = float(ts)
        except (ValueError, TypeError):
            return ts
    elif not isinstance(ts, (int, float)):
        try:
            ts = float(ts)
        except (ValueError, TypeError):
            return str(ts)
    try:
        d = datetime.fromtimestamp(ts, CST)
        return d.strftime("%Y-%m-%dT%H:%M:%S+08:00")
    except (ValueError, TypeError, OSError):
        return str(ts)


def _hash_secret(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def _clip(s, n):
    s = s or ""
    return s if len(s) <= n else s[:n] + "..."


def _lease_sql():
    """续租表达式（参数：now）：主 agent 在做（taken_at 非空）→ now+AGENT_LEASE_S；否则 now+LEASE_S。只延不缩。"""
    return "MAX(COALESCE(lease_until, 0), ? + CASE WHEN taken_at IS NOT NULL THEN %d ELSE %d END)" % (
        int(AGENT_LEASE_S), int(LEASE_S))


def _can_see(c, r, role, mid):
    """机器只能看：自己的轮次；自己（或自己的轮次）委托出去的子孙轮次。"""
    if role in ("admin", "browser"):
        return True
    if not r or not mid:
        return False
    if r["machine_id"] == mid:
        return True
    p, n = r, 0
    while p and p.get("parent_id") and n < 52:
        p = _row(c, p["parent_id"])
        n += 1
        if p and p["machine_id"] == mid:
            return True
    return False


def _json_out(h, obj, status=200):
    import json
    body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    try:
        h.send_response(status)
        h.send_header("Content-Type", "application/json; charset=utf-8")
        h.send_header("Content-Length", str(len(body)))
        h.end_headers()
        h.wfile.write(body)
    except (BrokenPipeError, ConnectionResetError):
        # 面板审计 F7：客户端已断开（关页/超时放弃）时写响应必然失败；静默吞掉，
        # 返回 True 表示请求已处理，避免错误处理路径二次抛错刷 traceback。
        return True
    return True


def _err(h, msg, status=400):
    return _json_out(h, {"error": msg}, status)


def _audit(entry):
    try:
        fn = S.get("audit")
        if fn:
            fn(entry)
    except Exception:
        pass


def _db():
    mod = sys.modules.get("dispatch")
    if mod and getattr(mod, "_db", None) not in (None, _db):
        return mod._db()
    os.makedirs(DATA_DIR, exist_ok=True)
    c = sqlite3.connect(DB_PATH, timeout=10, check_same_thread=False, factory=NConn)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA busy_timeout=5000")
    c.execute("PRAGMA foreign_keys=ON")
    return c


def _init_db():
    with _LOCK:
        c = _db()
        try:
            _rename_legacy(c)
            c.executescript("""
            CREATE TABLE IF NOT EXISTS machines(
              id TEXT PRIMARY KEY, display_name TEXT, tailscale_ip TEXT, os TEXT,
              token_hash TEXT NOT NULL, created_at REAL NOT NULL,
              last_seen_at REAL, last_heartbeat_at REAL);
            CREATE TABLE IF NOT EXISTS turns(
              id TEXT PRIMARY KEY, machine_id TEXT NOT NULL REFERENCES machines(id),
              title TEXT NOT NULL, prompt TEXT NOT NULL, status TEXT NOT NULL,
              created_by TEXT, created_at REAL NOT NULL,
              claimed_by TEXT, claimed_at REAL, lease_until REAL,
              started_at REAL, finished_at REAL,
              cancel_requested INTEGER NOT NULL DEFAULT 0,
              result_summary TEXT, error TEXT);
            CREATE TABLE IF NOT EXISTS events(
              id INTEGER PRIMARY KEY AUTOINCREMENT, turn_id TEXT NOT NULL,
              seq INTEGER NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL,
              created_at REAL NOT NULL,
              UNIQUE(turn_id, seq));
            CREATE INDEX IF NOT EXISTS idx_tasks_machine_status
              ON turns(machine_id, status);
            CREATE INDEX IF NOT EXISTS idx_tasks_status_created
              ON turns(status, created_at);
            CREATE INDEX IF NOT EXISTS idx_events_task_seq
              ON events(turn_id, seq);
            """)
            try:
                c.execute("ALTER TABLE machines ADD COLUMN revoked INTEGER NOT NULL DEFAULT 0")
            except sqlite3.OperationalError:
                pass
            _migrate(c)
            _verify_schema(c)
            # files / thread_meta / machine_prefs 由各自模块定义；统一在建库时落地，
            # 保证全新库与升级库 schema 一致（延迟导入避免循环依赖）。
            from . import files as _F
            from . import admin as _A
            _F.migrate(c)
            _A.migrate(c)
            c.commit()
        finally:
            c.close()


def _rename_column(c, table, old, new):
    """幂等列改名：仅当旧列存在且新列不存在时执行（SQLite 会同步更新索引引用）。"""
    cols = {r[1] for r in c.execute("PRAGMA table_info(%s)" % table).fetchall()}
    if old in cols and new not in cols:
        c.execute("ALTER TABLE %s RENAME COLUMN %s TO %s" % (table, old, new))


def _rename_legacy(c):
    """旧 tasks 库 → turns 的表/列改名。必须在 CREATE TABLE turns 与建索引之前跑，
    否则新建的空 turns 会挡住表改名，且 turn_id 索引会引用尚未改名的列。"""
    tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    if "tasks" in tables:
        if "turns" not in tables:
            c.execute("ALTER TABLE tasks RENAME TO turns")
        else:
            # 混合态：旧代码路径在 turns 已存在后又重建了 tasks（并发改名/重启窗口）。
            # 把 tasks 的历史行并进 turns（id 不冲突），再删 tasks，使升级自愈。
            tcols = [r[1] for r in c.execute("PRAGMA table_info(turns)").fetchall()]
            scols = {r[1] for r in c.execute("PRAGMA table_info(tasks)").fetchall()}
            common = [x for x in tcols if x in scols]
            collist = ",".join(common)
            c.execute("INSERT OR IGNORE INTO turns(%s) SELECT %s FROM tasks" % (collist, collist))
            c.execute("DROP TABLE tasks")
    _rename_column(c, "events", "task_id", "turn_id")
    _rename_column(c, "decisions", "task_id", "turn_id")
    _rename_column(c, "decisions", "follow_up_task_id", "follow_up_turn_id")
    _rename_column(c, "files", "task_id", "turn_id")
    c.execute("DROP TABLE IF EXISTS mailbox_seen")


def _migrate(c):
    """迁移 turns / machines 扩充字段以及 decisions, idem 表；旧 tasks 库升级。"""
    _rename_legacy(c)
    cols = {r[1] for r in c.execute("PRAGMA table_info(turns)").fetchall()}
    for name, ddl in _TURNS_MIGRATIONS:
        if name not in cols:
            c.execute("ALTER TABLE turns ADD COLUMN %s %s" % (name, ddl))
    mcols = {r[1] for r in c.execute("PRAGMA table_info(machines)").fetchall()}
    for name, ddl in _MACHINES_MIGRATIONS:
        if name not in mcols:
            c.execute("ALTER TABLE machines ADD COLUMN %s %s" % (name, ddl))
    c.executescript("""
    CREATE TABLE IF NOT EXISTS decisions(
      id TEXT PRIMARY KEY, turn_id TEXT NOT NULL, qid TEXT NOT NULL,
      event_seq INTEGER, question TEXT NOT NULL, options TEXT NOT NULL,
      allow_text INTEGER NOT NULL DEFAULT 0, expires_at REAL,
      status TEXT NOT NULL,
      answer_option TEXT, answer_label TEXT, answer_text TEXT,
      answered_by TEXT, answered_at REAL, follow_up_turn_id TEXT,
      created_at REAL NOT NULL, UNIQUE(turn_id, qid));
    CREATE TABLE IF NOT EXISTS idem(
      scope TEXT NOT NULL, key TEXT NOT NULL, result TEXT NOT NULL,
      created_at REAL NOT NULL, PRIMARY KEY(scope, key));
    CREATE INDEX IF NOT EXISTS idx_tasks_thread ON turns(thread_id);
    CREATE INDEX IF NOT EXISTS idx_tasks_parent ON turns(parent_id);
    CREATE INDEX IF NOT EXISTS idx_decisions_task ON decisions(turn_id, status);
    CREATE INDEX IF NOT EXISTS idx_decisions_open ON decisions(status, expires_at);
    """)


# turns/machines 扩充列清单（_migrate 与 _verify_schema 的单一事实源）。
# 部署新增列引用时必须同步登记到这里，否则 _verify_schema 会拒绝启动——
# 2026-11-12 教训：muse_daemon 引用了不存在的 queue_ack 列，上线 3 分钟后才在第一条消息崩掉。
_TURNS_MIGRATIONS = (
    ("parent_id", "TEXT"), ("thread_id", "TEXT"), ("kind", "TEXT"),
    ("depth", "INTEGER NOT NULL DEFAULT 0"), ("delegated_by", "TEXT"),
    ("rt_live_at", "REAL"), ("rt_cursor", "INTEGER"),
    ("awaiting", "INTEGER NOT NULL DEFAULT 0"),
    ("relay_target", "TEXT"), ("relay_session", "TEXT"), ("relay_timeout", "INTEGER"),
    ("handoff_at", "REAL"), ("handoff_eta", "INTEGER"), ("handoff_n", "INTEGER NOT NULL DEFAULT 0"),
    ("handoff_warned", "INTEGER NOT NULL DEFAULT 0"), ("taken_at", "REAL"),
    ("need_agent", "INTEGER NOT NULL DEFAULT 0"), ("acked_at", "REAL"),
    ("stalled_at", "REAL"), ("cooldown_until", "TEXT"),
)
_MACHINES_MIGRATIONS = (
    ("tailscale_ip", "TEXT"), ("os", "TEXT"), ("revoked", "INTEGER NOT NULL DEFAULT 0"),
    ("proto", "INTEGER"), ("caps", "TEXT"), ("proto_at", "REAL"), ("runner", "TEXT"),
    ("hark_account", "TEXT"), ("hark_account_src", "TEXT"), ("hark_account_at", "REAL"),
    ("hb_gap_s", "REAL"), ("hb_gap_at", "REAL"),
    ("sop_version", "TEXT"), ("sop_protocol_version", "TEXT"), ("sop_at", "REAL"),
    ("wake_mode", "TEXT"), ("wake_max_s", "INTEGER"), ("wake_at", "REAL"),
    ("cooldown_until", "TEXT"),
)
_TURNS_BASE_COLS = (
    "id", "machine_id", "title", "prompt", "status", "created_by", "created_at",
    "claimed_by", "claimed_at", "lease_until", "started_at", "finished_at",
    "cancel_requested", "result_summary", "error",
)
_MACHINES_BASE_COLS = (
    "id", "display_name", "tailscale_ip", "os", "token_hash", "created_at",
    "last_seen_at", "last_heartbeat_at", "revoked",
)


def _verify_schema(c):
    """启动自检：建表 + 迁移后，turns/machines 必须拥有代码引用的全部列；
    缺失说明某次部署只改了代码没补迁移——拒绝启动，杜绝上线后第一条消息才崩。"""
    for table, expected in (("turns", _TURNS_BASE_COLS + tuple(n for n, _ in _TURNS_MIGRATIONS)),
                            ("machines", _MACHINES_BASE_COLS + tuple(n for n, _ in _MACHINES_MIGRATIONS))):
        have = {r[1] for r in c.execute("PRAGMA table_info(%s)" % table).fetchall()}
        missing = [col for col in expected if col not in have]
        if missing:
            raise RuntimeError("dispatch schema 缺列 %s.%s：部署漏了迁移，先补 _migrate 再启动" % (table, ",".join(missing)))


def _row(c, tid):
    if not tid:
        return None
    r = c.execute("SELECT * FROM turns WHERE id=?", (tid,)).fetchone()
    if not r:
        # 兼容按会话 ID (thread_id) 索引最新活跃轮次
        r = c.execute("SELECT * FROM turns WHERE thread_id=? ORDER BY created_at DESC LIMIT 1", (tid,)).fetchone()
    return dict(r) if r else None


def _turn_row(c, tid):
    if not tid:
        return None
    r = c.execute("SELECT * FROM turns WHERE id=?", (tid,)).fetchone()
    if not r:
        r = c.execute("SELECT * FROM turns WHERE thread_id=? ORDER BY created_at DESC LIMIT 1", (tid,)).fetchone()
    return r


def _public_turn(r):
    """边界中性的轮次摘要：内部字段（id/status/thread_id/machine_id …）不变。
    由调用方决定包在 panel 的 \"turn\" 还是 machine 的 \"task\" 键下。"""
    if not r:
        return None
    d = dict(r)
    d["created_at"] = _iso(d.get("created_at"))
    d["claimed_at"] = _iso(d.get("claimed_at")) if d.get("claimed_at") else None
    d["started_at"] = _iso(d.get("started_at")) if d.get("started_at") else None
    d["finished_at"] = _iso(d.get("finished_at")) if d.get("finished_at") else None
    d["lease_until"] = _iso(d.get("lease_until")) if d.get("lease_until") else None
    d["cancel_requested"] = bool(d.get("cancel_requested"))
    d["awaiting"] = bool(d.get("awaiting"))
    d["agent_live"] = bool(d.get("rt_live_at") and (_now() - d["rt_live_at"] <= 35))
    return d


def _pub(r):
    return _public_turn(r) if r else None


def _turn_summary(r):
    p = _pub(r)
    if p:
        p.pop("prompt", None)
    return p


def _ev_out(e, t=None, with_prompt=False, wire="panel"):
    """事件序列化：panel 用 turn_id/turn，machine 保持 task_id/task 线缆兼容。"""
    id_key, obj_key = ("turn_id", "turn") if wire == "panel" else ("task_id", "task")
    d = {"id": e["id"], id_key: e["turn_id"], "seq": e["seq"], "kind": e["kind"],
         "text": e["text"], "created_at": _iso(e["created_at"])}
    if t is not None:
        d[obj_key] = _turn_summary(t)
        if with_prompt and d[obj_key] is not None:
            d[obj_key]["prompt"] = t.get("prompt")
    return d


def _event(c, turn_id, kind, text):
    """写事件并返回 (seq, 全局 id)。"""
    seq_row = c.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM events WHERE turn_id=?", (turn_id,)).fetchone()
    seq = seq_row[0] if seq_row else 1
    now = _now()
    c.execute("INSERT INTO events(turn_id, seq, kind, text, created_at) VALUES(?,?,?,?,?)",
              (turn_id, seq, kind, text, now))
    row = c.execute("SELECT id FROM events WHERE turn_id=? AND seq=?", (turn_id, seq)).fetchone()
    return seq, (row[0] if row else None)


def _max_id(c):
    return c.execute("SELECT COALESCE(MAX(id),0) FROM events").fetchone()[0]
