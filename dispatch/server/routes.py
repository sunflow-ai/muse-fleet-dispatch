# -*- coding: utf-8 -*-
"""Dispatch HTTP 路由与 MCP 协议网关：REST 路由 (/api/v1/dispatch/*)、MCP (/mcp/dispatch) 与前端单页 (/dispatch/)。"""
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from urllib.parse import parse_qs, urlparse

from . import db as D
from . import bus as B
from . import files as F
from . import decisions as DEC
from . import turns as T
from . import admin as A
from . import threads as TH
from . import machines as M
from .bus import WAIT_MAX, TICK
from .turns import VERSION

REPLAY_MAX = 500
SSE_PING = 15
SSE_LIFETIME = 600

_ADMIN_KEY = {"v": None, "at": 0}

MCP_TOOLS = [
    {
        "name": "dispatch_list_my_tasks",
        "description": "列出指派给本机器的未完成任务（queued 排队待认领 / running 正在执行）。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "dispatch_claim_task",
        "description": "原子认领排队给本机器的下一个任务。成功返回 task 对象；若已有任务正在执行则返回 already-running。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "dispatch_heartbeat",
        "description": "向服务端报送心跳；带 task_id 则同时为正在执行的任务续租（延长 180 秒）。",
        "inputSchema": {
            "type": "object",
            "properties": {"task_id": {"type": "string", "description": "当前执行的任务 ID（可选）"}},
        },
    },
    {
        "name": "dispatch_append_output",
        "description": "向当前执行中的任务追加一段输出流（单次上限 8KB）。kind 可选 output / status / error / decision。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "任务 ID"},
                "text": {"type": "string", "description": "输出文本"},
                "kind": {"type": "string", "description": "事件类型", "enum": ["output", "status", "error", "decision"]},
            },
            "required": ["task_id", "text"],
        },
    },
    {
        "name": "dispatch_complete_task",
        "description": "完成当前执行的任务，置为 done（成功）或 failed（失败），并附上摘要与错误信息。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "任务 ID"},
                "status": {"type": "string", "description": "done 或 failed", "enum": ["done", "failed"]},
                "summary": {"type": "string", "description": "结果摘要"},
                "error": {"type": "string", "description": "错误说明（failed 时填写）"},
            },
            "required": ["task_id", "status"],
        },
    },
    {
        "name": "dispatch_wait_task",
        "description": "长轮询认领：没任务就挂着（最多 25 秒），派来新任务的瞬间返回 claimed=true。取代每分钟轮询，让新消息秒级到达。返回 claimed=false 就立刻再调一次。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "wait": {"type": "number", "description": "最多等几秒，默认 25"},
                "role": {"type": "string", "enum": ["operator", "agent"], "description": "operator=常驻接线员；agent=本机主 agent"},
            },
        },
    },
    {
        "name": "dispatch_reply",
        "description": "给用户回一条消息（Markdown，单次 ≤8000 字），web 聊天框实时显示。同时算心跳（续租 + 标记你在会话里）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string"},
                "text": {"type": "string"},
                "blocks": {"type": "array", "items": {"type": "object"}, "description": "结构化卡片"},
                "idempotency_key": {"type": "string"},
            },
            "required": ["task_id"],
        },
    },
    {
        "name": "dispatch_progress",
        "description": "报进度（一句话，例如“正在跑测试 3/5”）。web 上显示为正在进行的状态行，不占聊天气泡。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string"},
                "text": {"type": "string"},
            },
            "required": ["task_id", "text"],
        },
    },
    {
        "name": "dispatch_ask",
        "description": "需要用户拍板时发决策卡片（问题 + 1–6 个选项，可允许自由输入，可设过期秒数）。任务进入 input_required；然后调 dispatch_wait_message 等 kind=decision_answer。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string"},
                "question": {"type": "string"},
                "options": {"type": "array", "items": {"type": "object"}},
                "allow_text": {"type": "boolean"},
                "expires_in_s": {"type": "integer"},
                "qid": {"type": "string"},
                "style": {"type": "string", "enum": ["approval"]},
                "fields": {"type": "array", "items": {"type": "object"}},
            },
            "required": ["task_id", "question"],
        },
    },
    {
        "name": "dispatch_wait_message",
        "description": "长轮询（最多 25 秒）等发给这个任务的新消息：用户续聊（kind=user）、决策答案、子任务进度与结果（child_done）、Hark 回帖（relay）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string"},
                "after": {"type": "integer"},
                "timeout": {"type": "number"},
                "include_children": {"type": "boolean"},
            },
            "required": ["task_id"],
        },
    },
    {
        "name": "dispatch_delegate",
        "description": "在自己正在执行的任务里，把一部分工作委托给另一台机器；或 relay=\"hark\" 建 Hark 中继卡（只在任务明确让 Hark 做时，用你自己浏览器里的 Hark，不跨机，SOP §C.0）。建的是子任务：它的回复、进度、决策卡片、结果实时出现在用户同一个会话里，结束时自动回传（child_done）；你结束了它会自动开新一轮让你接着做。最多 3 层、同时 5 个。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "你正在执行的父任务"},
                "machine_id": {"type": "string", "description": "目标机器，如 hark-cloud-1；Hark 中继填 hark-browser 或用 relay"},
                "relay": {"type": "string", "enum": ["hark"], "description": "hark = 由你自己在本机浏览器里登录的 Hark 对话里转述（中继子任务）；任务没明确让 Hark 做会被拒；用户主账号会先发决策卡"},
                "session": {"type": "string", "description": "中继：Hark 会话 URL 或 id"},
                "timeout_s": {"type": "integer", "description": "中继：多少秒没回写判超时（60–7200，默认 900）"},
                "prompt": {"type": "string"},
                "title": {"type": "string"},
                "idempotency_key": {"type": "string"},
            },
            "required": ["task_id", "prompt"],
        },
    },
    {
        "name": "dispatch_relay_event",
        "description": "Hark 中继回写（先用 dispatch_delegate relay=\"hark\" 建中继子任务）。kind=reply 每条 Hark 回复原文（带 msg_id 去重）；progress Hark 进度或会话 URL（session）；question Hark 提的问题→web 决策卡片；forwarded 已把用户答案转告 Hark；result/error 结束中继。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "中继子任务 id"},
                "kind": {"type": "string", "enum": ["reply", "progress", "question", "forwarded", "result", "error"]},
                "text": {"type": "string"},
                "msg_id": {"type": "string"},
                "session": {"type": "string"},
                "options": {"type": "array", "items": {"type": "object"}},
                "allow_text": {"type": "boolean"},
                "expires_in_s": {"type": "integer"},
            },
            "required": ["task_id", "kind", "text"],
        },
    },
    {
        "name": "dispatch_handoff",
        "description": "接线员（常驻、无浏览器）认领后把任务交给本机主 agent：不判失败、不回队列，服务端保租约 30 分钟，面板显示「已转主 agent，等待接手」。主 agent 用 dispatch_wait_task(role=agent) 拿到同一 task_id 接着做（SOP §F.0）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string"},
                "reason": {"type": "string"},
                "eta_s": {"type": "integer", "description": "预计多少秒内主 agent 接手"},
            },
            "required": ["task_id"],
        },
    },
    {
        "name": "dispatch_release",
        "description": "把自己认领的任务让回队列（不算失败）。默认 to_agent=true：只有本机主 agent（role=agent）能再领，接线员跳过它。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string"},
                "reason": {"type": "string"},
                "to_agent": {"type": "boolean"},
            },
            "required": ["task_id"],
        },
    },
    {
        "name": "dispatch_protocol",
        "description": "读服务端协议说明（版本、能力、runner 主循环片段、Hark 中继做法）。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "dispatch_get_thread",
        "description": "读这个任务所在会话的完整前文（各轮用户消息、你的回复、决策、子任务）。只看得到自己的任务和自己委托出去的子任务。",
        "inputSchema": {
            "type": "object",
            "properties": {"task_id": {"type": "string"}},
            "required": ["task_id"],
        },
    },
]


def _admin_key_ok(h):
    k = h.headers.get("X-WB-Key") or ""
    if not k:
        return False
    now = D._now()
    if _ADMIN_KEY["v"] is None or now - _ADMIN_KEY["at"] > 60:
        try:
            with open(os.path.join(D.DATA_DIR, "agent_key"), encoding="utf-8") as f:
                _ADMIN_KEY["v"] = f.read().strip()
        except OSError:
            _ADMIN_KEY["v"] = ""
        _ADMIN_KEY["at"] = now
    return bool(_ADMIN_KEY["v"]) and hmac.compare_digest(k, _ADMIN_KEY["v"])


def _machine_token(h):
    raw = h.headers.get("X-Dispatch-Key") or ""
    if not raw:
        auth = h.headers.get("Authorization") or ""
        if auth.lower().startswith("bearer "):
            raw = auth[7:].strip()
    if not raw or ":" not in raw:
        return None
    mid, _, secret = raw.partition(":")
    mid = mid.strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{1,63}", mid or "") or not secret:
        return None
    with D._LOCK:
        c = D._db()
        try:
            row = c.execute("SELECT token_hash, revoked FROM machines WHERE id=?", (mid,)).fetchone()
        finally:
            c.close()
    if not row or row["revoked"]:
        return None
    if hmac.compare_digest(row["token_hash"], D._hash_secret(secret)):
        return mid
    return None


def _actor(h):
    if _admin_key_ok(h):
        return ("admin", None)
    mid = _machine_token(h)
    if mid:
        return ("machine", mid)
    tok = getattr(h, "_authed", lambda: None)()
    if tok:
        return ("browser", None)
    return ("none", None)


def _need_csrf(h):
    tok = getattr(h, "_authed", lambda: None)()
    if not tok:
        return False
    csrf_fn = D.S.get("csrf_for") or getattr(h, "_csrf_token", None)
    if csrf_fn:
        expected = csrf_fn(tok)
    else:
        expected = hmac.new(tok.encode(), b"wb-csrf-v2", hashlib.sha256).hexdigest()[:40]
    received = h.headers.get("X-WB-CSRF") or h.headers.get("X-CSRF-Token") or ""
    return bool(expected and hmac.compare_digest(expected, received))


def _read_body(h):
    cached = getattr(h, "_rt_body", None)
    if cached is not None:
        return cached
    body_fn = getattr(h, "_body", None)
    if body_fn:
        raw = body_fn()
    elif hasattr(h, "rfile"):
        n = int(h.headers.get("Content-Length") or 0)
        if n > 64 * 1024:
            return None, "请求体过大"
        raw = h.rfile.read(n) if n else b""
    else:
        raw = None
    if raw is None:
        return None, "请求体过大"
    try:
        body = json.loads(raw or b"{}")
    except ValueError:
        return None, "JSON 无效"
    return body if isinstance(body, dict) else {}, None


def _require(h, role):
    r, mid = _actor(h)
    if role == "admin" and r in ("admin", "browser"):
        return (r, mid)
    if role == "machine" and r == "machine":
        return (r, mid)
    if role == "machine-or-admin" and r in ("machine", "admin"):
        return (r, mid)
    return None


def _mcp_text(result, is_error=False):
    return {"content": [{"type": "text",
                         "text": result if isinstance(result, str)
                         else json.dumps(result, ensure_ascii=False, indent=2)}],
            "isError": is_error}


def _mcp_call(h, name, args):
    role, mid = _actor(h)
    if role == "none":
        return _mcp_text("未鉴权：请带 X-Dispatch-Key（<机器名>:<令牌>）或 X-WB-Key", True)
    if name == "dispatch_register_machine":
        if role != "admin":
            return _mcp_text("只有 252 本机（X-WB-Key）能注册机器", True)
        try:
            return _mcp_text(T.register_machine(args.get("hostname"),
                                               args.get("display_name"), "mcp:admin"))
        except (ValueError, LookupError) as e:
            return _mcp_text(str(e), True)
    if role == "admin":
        mid = (args.get("machine_id") or "").strip()
        if not mid:
            return _mcp_text("代行需传 machine_id", True)
    try:
        if name == "dispatch_list_my_tasks":
            d = T.list_turns(mid, None, 20)
            mine = [t for t in d["tasks"] if t["status"] in ("queued", "running")]
            return _mcp_text({"machine_id": mid, "tasks": mine,
                              "hint": "queued 等你认领；running 是你正在跑的"})
        if name == "dispatch_claim_task":
            return _mcp_text(T.claim_turn(mid))
        if name == "dispatch_heartbeat":
            return _mcp_text(T.heartbeat(mid, args.get("task_id") or None))
        if name == "dispatch_append_output":
            return _mcp_text(T.append_output(args.get("task_id"), mid,
                                             args.get("text"), args.get("kind") or "output"))
        if name == "dispatch_complete_task":
            return _mcp_text(T.complete_turn(args.get("task_id"), mid,
                                            args.get("status") or "done",
                                            args.get("summary"), args.get("error")))
        if name == "dispatch_wait_task":
            return _mcp_text(T.claim_wait(mid, timeout=args.get("wait", 25), role=args.get("role", "agent")))
        if name == "dispatch_reply":
            return _mcp_text(T.agent_append(args.get("task_id"), mid, args.get("text"), "output", blocks=args.get("blocks")))
        if name == "dispatch_progress":
            return _mcp_text(T.agent_append(args.get("task_id"), mid, args.get("text"), "progress"))
        if name == "dispatch_ask":
            return _mcp_text(DEC.ask(args.get("task_id"), mid, args.get("question"), args.get("options"),
                                     allow_text=args.get("allow_text", False), expires_in_s=args.get("expires_in_s"),
                                     qid=args.get("qid"), role=role, style=args.get("style"), fields=args.get("fields")))
        if name == "dispatch_wait_message":
            return _mcp_text(T.wait_message(args.get("task_id"), mid, role=role, after=args.get("after"), timeout=args.get("timeout", 20)))
        if name in ("dispatch_delegate", "dispatch_relay_event"):
            return _mcp_text("Hark 中继与委托子任务已下线", True)
        if name == "dispatch_handoff":
            return _mcp_text(T.handoff(args.get("task_id"), mid, reason=args.get("reason"), eta_s=args.get("eta_s")))
        if name == "dispatch_release":
            return _mcp_text(T.release(args.get("task_id"), mid, reason=args.get("reason"), to_agent=args.get("to_agent", True)))
        if name == "dispatch_protocol":
            return _mcp_text(dict(T.protocol_doc(), versions=T.docs_versions()))
        if name == "dispatch_get_thread":
            t = TH.get_thread(args.get("task_id"), role, mid, events_per_turn=300, wire="machine")
            return _mcp_text(t if t else "任务不存在", t is None)
    except (ValueError, LookupError, PermissionError, D.Conflict) as e:
        return _mcp_text(str(e), True)
    return _mcp_text("未知工具：" + name, True)


def handle_mcp(h, method):
    if method == "GET":
        return D._json_out(h, {"server": "workbench-dispatch", "protocol": "mcp-streamable-http",
                               "endpoint": "/mcp/dispatch",
                               "auth": "X-Dispatch-Key: <机器名>:<令牌> 或 Authorization: Bearer <机器名>:<令牌>",
                               "tools": [t["name"] for t in MCP_TOOLS]})
    if method != "POST":
        return D._err(h, "not found", 404)
    body, err = _read_body(h)
    if err:
        return D._json_out(h, {"jsonrpc": "2.0", "id": None,
                               "error": {"code": -32700, "message": err}}, 400)
    req_id = body.get("id")
    method_name = body.get("method") or ""
    params = body.get("params") or {}
    if req_id is None:
        if hasattr(h, "_send"):
            h._send(b"", "application/json", 202)
        return True
    if method_name == "initialize":
        return D._json_out(h, {"jsonrpc": "2.0", "id": req_id, "result": {
            "protocolVersion": params.get("protocolVersion") or "2025-03-26",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "workbench-dispatch", "version": VERSION}}})
    if method_name == "ping":
        return D._json_out(h, {"jsonrpc": "2.0", "id": req_id, "result": {}})
    if method_name == "tools/list":
        return D._json_out(h, {"jsonrpc": "2.0", "id": req_id,
                               "result": {"tools": MCP_TOOLS}})
    if method_name == "tools/call":
        name = (params.get("name") or "")
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            args = {}
        return D._json_out(h, {"jsonrpc": "2.0", "id": req_id,
                               "result": _mcp_call(h, name, args)})
    return D._json_out(h, {"jsonrpc": "2.0", "id": req_id,
                           "error": {"code": -32601, "message": "未知方法：" + method_name}})


def fetch_events(after, limit=200):
    c = D._db()
    try:
        mx = D._max_id(c)
        if after is None or after < 0:
            return [], mx, False
        if mx - after > REPLAY_MAX or after > mx:
            return [], mx, True
        rows = c.execute("SELECT e.id, e.turn_id, e.seq, e.kind, e.text, e.created_at FROM events e"
                         " WHERE e.id>? ORDER BY e.id LIMIT ?", (after, limit)).fetchall()
        cache = {}
        out = []
        for e in rows:
            t = cache.get(e["turn_id"])
            if t is None:
                t = cache[e["turn_id"]] = D._row(c, e["turn_id"]) or {}
            out.append(D._ev_out(e, t if t else None, with_prompt=e["seq"] <= 2))
    finally:
        c.close()
    return out, (out[-1]["id"] if out else after), False


def poll(after, wait=20):
    try:
        wait = max(0.0, min(float(wait or 20), WAIT_MAX))
    except (TypeError, ValueError):
        wait = 20.0
    if not B._LP.acquire(blocking=False):
        return {"events": [], "cursor": after, "reset": False, "timeout": True}
    try:
        deadline = D._now() + wait
        while True:
            v = B.BUS.v
            evs, cur, reset = fetch_events(after)
            if evs or reset:
                return {"events": evs, "cursor": cur, "reset": reset}
            rem = deadline - D._now()
            if rem <= 0:
                return {"events": [], "cursor": cur, "reset": False, "timeout": True}
            T.sweep()
            B.BUS.wait(v, min(TICK, rem))
    finally:
        B._LP.release()


_DRAIN_EVENT = threading.Event()


def drain_sse(timeout: float = 2.0) -> None:
    """平滑排空所有活动的 SSE 长连接，发送 bye 与 chunked 终止符，杜绝 ERR_INCOMPLETE_CHUNKED_ENCODING"""
    _DRAIN_EVENT.set()
    B.BUS.bump()
    deadline = D._now() + timeout
    while D._now() < deadline:
        with T._STATS_LOCK:
            active = T._STATS.get("sse", 0)
        if active <= 0:
            break
        time.sleep(0.05)


def reset_drain_sse() -> None:
    """测试或热重启后重置排空标记"""
    _DRAIN_EVENT.clear()


def sse(h, after):
    if not B._SSE.acquire(blocking=False):
        return D._err(h, "实时连接数已满，请用长轮询（/poll）", 503)
    with T._STATS_LOCK:
        T._STATS["sse"] += 1
    h.close_connection = True
    try:
        h.send_response(200)
        h.send_header("Content-Type", "text/event-stream; charset=utf-8")
        h.send_header("Cache-Control", "no-cache, no-transform")
        h.send_header("X-Accel-Buffering", "no")
        h.send_header("X-Content-Type-Options", "nosniff")
        h.send_header("Transfer-Encoding", "chunked")
        h.send_header("Connection", "close")
        h.end_headers()

        def w(s):
            b = s.encode("utf-8")
            h.wfile.write(b"%x\r\n" % len(b) + b + b"\r\n")
            h.wfile.flush()

        if after is None:
            with D._LOCK:
                c = D._db()
                try:
                    after = D._max_id(c)
                finally:
                    c.close()
        w(":" + " " * 2048 + "\nretry: 2000\n\n")
        w("event: hello\ndata: %s\n\n" % json.dumps({"cursor": after, "server": VERSION,
                                                     "ping_s": SSE_PING, "now": D._iso()}))
        start = last = D._now()
        delta_queue = []
        delta_lock = threading.Lock()

        def on_delta(tid, delta, done, th_id):
            with delta_lock:
                delta_queue.append({"turn_id": tid, "thread_id": th_id, "delta": delta, "done": done})
            B.BUS.bump()

        unsub_delta = B.subscribe_global_deltas(on_delta)
        while D._now() - start < SSE_LIFETIME:
            if _DRAIN_EVENT.is_set():
                break
            v = B.BUS.v
            with delta_lock:
                pending_deltas = list(delta_queue)
                delta_queue.clear()
            if pending_deltas:
                dbuf = []
                for d in pending_deltas:
                    dbuf.append("event: delta\ndata: %s\n\n" % json.dumps(d, ensure_ascii=False))
                w("".join(dbuf))
                last = D._now()
            evs, cur, reset = fetch_events(after)
            if reset:
                w("event: reset\ndata: %s\n\n" % json.dumps({"cursor": cur}))
                break
            if evs:
                buf = []
                for e in evs:
                    buf.append("id: %d\nevent: ev\ndata: %s\n\n" % (e["id"], json.dumps(e, ensure_ascii=False)))
                w("".join(buf))
                after = cur
                last = D._now()
                if len(evs) >= 200:
                    continue
            elif D._now() - last >= SSE_PING:
                w(": ping %d\n\n" % int(D._now()))
                last = D._now()
            T.sweep()
            B.BUS.wait(v, TICK)
        w("event: bye\ndata: {}\n\n")
        h.wfile.write(b"0\r\n\r\n")
        h.wfile.flush()
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError, OSError):
        pass
    except Exception as e:
        print("dispatch sse error:", e, flush=True)
    finally:
        try:
            unsub_delta()
        except Exception:
            pass
        with T._STATS_LOCK:
            T._STATS["sse"] -= 1
        B._SSE.release()
    return True


def _serve_doc(h, name):
    norm = os.path.normpath(name).lstrip("/")
    if norm.startswith(".."):
        return D._err(h, "非法路径", 400)
    base = T._doc_dir()
    candidates = [
        os.path.join(base, norm),
    ]
    if norm.startswith("client/"):
        candidates.append(os.path.join(base, norm[len("client/"):]))
        candidates.append(os.path.join(base, "scripts", norm[len("client/"):]))
    elif norm.startswith("scripts/"):
        candidates.append(os.path.join(base, norm))
        candidates.append(os.path.join(base, norm[len("scripts/"):]))
    else:
        candidates.append(os.path.join(base, "scripts", norm))
    if norm in ("PROTOCOL.md", "protocol.md"):
        candidates.append(os.path.join(base, "SOP.md"))
    # 回退兼容
    candidates.append(os.path.join(D.BASE, "docs", "dispatch", norm))

    target = None
    for p in candidates:
        if os.path.isfile(p):
            target = p
            break
    if not target:
        return D._err(h, "文档不存在: %s" % name, 404)
    ctype = "text/markdown; charset=utf-8" if target.endswith(".md") else "text/x-shellscript; charset=utf-8" if target.endswith(".sh") else "text/x-python; charset=utf-8"
    try:
        with open(target, "rb") as f:
            data = f.read()
        hdr = {"Cache-Control": "private, max-age=60"}
        v = T.doc_version(norm) or T.doc_version(os.path.basename(norm)) or {}
        if v.get("version"):
            hdr.update({"X-Dispatch-Doc-Version": v["version"], "X-Dispatch-Doc-Mtime": str(v.get("mtime_ts") or "")})
            dh = T.doc_header(target) if target.endswith(".md") else None
            if dh:
                hdr.update({"X-Dispatch-Doc-Name": dh.get("doc", "DISPATCH-SOP"), "X-Dispatch-Doc-Semver": dh.get("semver", "v4.0.0")})
        if hasattr(h, "_send"):
            h._send(data, ctype, 200, hdr)
        else:
            h.send_response(200)
            h.send_header("Content-Type", ctype)
            for k, val in hdr.items():
                h.send_header(k, str(val))
            h.send_header("Content-Length", str(len(data)))
            h.end_headers()
            h.wfile.write(data)
        return True
    except Exception as e:
        return D._err(h, str(e), 500)


def page(h, p):
    index_path = os.path.join(D.STATIC_DIR, "index.html")
    if not os.path.isfile(index_path):
        return D._err(h, "前端产物不存在，请先构建 dispatch-web", 404)
    with open(index_path, "rb") as f:
        html = f.read()
    if hasattr(h, "_send"):
        h._send(html, "text/html; charset=utf-8", 200, {"Cache-Control": "private, no-cache"})
    else:
        h.send_response(200)
        h.send_header("Content-Type", "text/html; charset=utf-8")
        h.send_header("Content-Length", str(len(html)))
        h.end_headers()
        h.wfile.write(html)
    return True


def handle_rest(h, method, p):
    qs = parse_qs(urlparse(h.path).query)
    sub = (p[len("/api/v1/dispatch"):] or "/").rstrip("/") or "/"

    if method == "GET":
        r, mid = _actor(h)
        if r == "none":
            return D._err(h, "login required", 401)
        if sub.startswith("/live"):
            from . import live_gateway
            return live_gateway.route(h, method, sub)
        if sub in ("/docs", "/docs/"):
            return D._json_out(h, T.docs_versions())
        if sub == "/protocol":
            return D._json_out(h, dict(T.protocol_doc(), you=T.proto_block(mid)["you"] if mid else None,
                                        docs={k: "/api/v1/dispatch/docs/" + k for k in T.DOC_FILES},
                                        versions=T.docs_versions()))
        if sub in ("/rt", "/rt/status"):
            return D._json_out(h, T.status())
        if sub in ("/fleet/audit", "/fleet/status"):
            return D._json_out(h, T.fleet_audit())
        if sub == "/machines":
            return D._json_out(h, T.machines_with_proto())
        if sub == "/tasks":
            m = qs.get("machine_id", [""])[0] or None
            if r == "machine":
                m = mid
            return D._json_out(h, T.list_turns(m, qs.get("status", [""])[0] or None,
                                              qs.get("limit", ["50"])[0]))
        if sub in ("/threads", "/overview"):
            if r not in ("browser", "admin"):
                return D._err(h, "只给登录用户", 403)
            if sub == "/threads":
                return D._json_out(h, A.list_threads(qs.get("machine_id", [""])[0] or None,
                                                    qs.get("include", [""])[0], qs.get("limit", ["300"])[0]))
            if sub == "/overview":
                return D._json_out(h, A.overview())
        if sub in ("/viewport/stream", "/viewport/stream/"):
            from . import live_gateway
            mid_param = qs.get("machine_id", [""])[0] or qs.get("mid", [""])[0] or M.get_default_machine()
            return live_gateway.handle_stream(h, mid_param)
        if sub in ("/viewport", "/viewport/"):
            from . import web_daemon
            mid_param = qs.get("machine_id", [""])[0] or qs.get("mid", [""])[0] or None
            img_bytes, ctype = web_daemon.get_screenshot_bytes(mid_param)
            if not img_bytes:
                return D._err(h, "无法获取浏览器视口", 503)
            etag = f'"{hashlib.md5(img_bytes).hexdigest()}"'
            if_none_match = h.headers.get("If-None-Match") or ""
            if if_none_match and if_none_match.strip() == etag:
                h.send_response(304)
                h.send_header("ETag", etag)
                h.send_header("Cache-Control", "no-cache, must-revalidate")
                h.end_headers()
                return True
            h.send_response(200)
            h.send_header("Content-Type", ctype or "image/jpeg")
            h.send_header("Content-Length", str(len(img_bytes)))
            h.send_header("ETag", etag)
            h.send_header("Cache-Control", "no-cache, must-revalidate")
            h.end_headers()
            h.wfile.write(img_bytes)
            return True
        if sub in ("/daemon/status", "/daemon/status/"):
            from . import web_daemon
            from . import routing
            from . import instabox_fleet
            mid_param = qs.get("machine_id", [""])[0] or qs.get("mid", [""])[0] or None
            payload = web_daemon.get_daemon_status(mid_param)
            if isinstance(payload, dict):
                # v2 §2.5.1/§2.7.2：附加故障转移状态与轮询失败信号（增量字段，
                # 原有 success/logged_in/busy 等字段原样保留）。
                payload["route_health"] = routing.route_health_snapshot(mid_param)
                payload["poll_state"] = routing.poll_state_snapshot(mid_param)
                cooling, rem_sec, until_str = instabox_fleet.is_machine_cooling(mid_param)
                payload["cooling"] = cooling
                payload["cooling_remaining_seconds"] = rem_sec
                payload["cooling_until"] = until_str
            return D._json_out(h, payload)
        if sub in ("/instabox", "/instabox/"):
            # InstaBox 舰队状态（面板「舰队」区域）：调度器状态文件 + 各账号
            # /api/status；与 /fleet/status（dispatch 任务舰队审计）不是一回事。
            from . import instabox_fleet
            return D._json_out(h, instabox_fleet.status())
        if sub in ("/stream", "/poll"):
            if r == "machine":
                return D._err(h, "机器请用 /wait 或 /claim?wait=", 403)
            raw = h.headers.get("Last-Event-ID") or qs.get("after", [""])[0]
            after = int(raw) if re.fullmatch(r"\d{1,15}", raw or "") else None
            if sub == "/stream":
                return sse(h, after)
            return D._json_out(h, poll(after, qs.get("wait", ["20"])[0]))
        if sub == "/runner":
            return D._err(h, "旧客户端拉取脚本已退役（已全面迁移至本地浏览器自动化直通）", 410)
        if sub.startswith("/docs/"):
            return _serve_doc(h, sub[len("/docs/"):])
        if sub.startswith("/files/"):
            fm = re.fullmatch(r"/files/(f_[0-9a-f]{16})", sub)
            if not fm:
                return D._err(h, "附件不存在", 404)
            return F.serve(h, fm.group(1), r, mid, qs)

        m = re.fullmatch(r"/threads/([A-Za-z0-9_-]+)", sub)
        if m:
            kw = {}
            if qs.get("tail", [""])[0].isdigit():
                kw["tail_turns"] = int(qs["tail"][0])
            if qs.get("before", [""])[0]:
                kw["before_id"] = qs["before"][0]
            if qs.get("since", [""])[0].isdigit():
                kw["since_id"] = int(qs["since"][0])
            if qs.get("after_turn", [""])[0]:
                kw["after_turn"] = qs["after_turn"][0]
            t = TH.get_thread(m.group(1), r, mid, **kw)
            return D._json_out(h, t) if t else D._err(h, "会话不存在", 404)

        m = re.fullmatch(r"/tasks/([A-Za-z0-9_-]+)", sub)
        if m:
            t = T.get_turn(m.group(1))
            return D._json_out(h, t) if t else D._err(h, "任务不存在", 404)
        m = re.fullmatch(r"/tasks/([A-Za-z0-9_-]+)/events", sub)
        if m:
            d = T.get_events(m.group(1), qs.get("after", ["0"])[0])
            return D._json_out(h, d) if d else D._err(h, "任务不存在", 404)
        return D._err(h, "not found", 404)

    if method != "POST":
        return D._err(h, "not found", 404)

    r0, _m0 = _actor(h)
    role, mid = r0, _m0
    if r0 == "none":
        return D._err(h, "login required", 401)
    if r0 == "browser":
        same_origin_fn = getattr(h, "_same_origin", lambda: True)
        if not same_origin_fn():
            return D._err(h, "跨站请求被拒绝", 403)
        if not _need_csrf(h):
            return D._err(h, "CSRF 校验失败，请刷新页面", 403)

    body, err = _read_body(h)
    if err:
        return D._err(h, err, 413 if err == "请求体过大" else 400)

    try:
        who = "人:" + getattr(h, "_entry", lambda: "admin")()
        if sub.startswith("/live"):
            from . import live_gateway
            return live_gateway.route(h, method, sub, body)

        if sub in ("/sync/handshake", "/sync/handshake/"):
            from . import web_daemon
            target_mid = body.get("machine_id") or mid or M.get_default_machine()
            res = web_daemon.reconcile_machine_on_reconnect(target_mid)
            return D._json_out(h, res)

        if sub in ("/click", "/click/"):
            from . import web_daemon
            # 面板审计 F15：旧代码不读 machine_id，恒点 agent-alpha/8920；现透传，缺省仍为 agent-alpha。
            return D._json_out(h, web_daemon.click_button(body.get("text", ""), mid=body.get("machine_id")))

        if sub == "/machines":
            a = _require(h, "admin")
            if not a:
                return D._err(h, "需要登录", 401)
            return D._json_out(h, T.register_machine(body.get("hostname"), body.get("display_name"), who))

        if sub == "/machines/order":
            a = _require(h, "admin")
            if not a:
                return D._err(h, "需要登录", 401)
            return D._json_out(h, A.machine_order(body.get("ids"), who))

        m = re.fullmatch(r"/machines/([A-Za-z0-9._-]+)/revoke", sub)
        if m:
            a = _require(h, "admin")
            if not a:
                return D._err(h, "需要登录", 401)
            return D._json_out(h, T.revoke_machine(m.group(1)))

        m = re.fullmatch(r"/machines/([A-Za-z0-9._-]+)/prefs", sub)
        if m:
            a = _require(h, "admin")
            if not a:
                return D._err(h, "需要登录", 401)
            return D._json_out(h, A.machine_prefs(m.group(1), body, who))

        m = re.fullmatch(r"/machines/([A-Za-z0-9._-]+)/remove", sub)
        if m:
            a = _require(h, "admin")
            if not a:
                return D._err(h, "需要登录", 401)
            return D._json_out(h, A.machine_remove(m.group(1), body, who))

        m = re.fullmatch(r"/machines/([A-Za-z0-9._-]+)/restore", sub)
        if m:
            a = _require(h, "admin")
            if not a:
                return D._err(h, "需要登录", 401)
            return D._json_out(h, A.machine_restore(m.group(1), who))

        m = re.fullmatch(r"/machines/([A-Za-z0-9._-]+)/hark_account", sub)
        if m:
            a = _require(h, "admin")
            if not a:
                return D._err(h, "需要登录", 401)
            val = body.get("hark_account") if body.get("hark_account") is not None else ""
            return D._json_out(h, {"ok": True, "machine_id": m.group(1), "hark_account": val})

        if sub in ("/threads", "/tasks"):
            a = _require(h, "admin")
            if not a:
                return D._err(h, "需要登录", 401)
            return D._json_out(h, T.start_thread(body.get("machine_id"), body.get("prompt"), body.get("title"), who))

        mt = re.fullmatch(r"/(?:tasks|threads)/([A-Za-z0-9_-]+)/(messages|message|decide|cancel|retry|note|meta|archive|reopen|delete|restore|pin|rename|close|action/[a-z]+)", sub)
        if mt:
            a = _require(h, "admin")
            if not a:
                return D._err(h, "需要登录", 401)
            tid, act = mt.group(1), mt.group(2)
            if act in ("messages", "message"):
                return D._json_out(h, TH.post_message(tid, body.get("text"), who))
            if act == "decide":
                return D._json_out(h, DEC.answer(tid, body.get("option_id"), body.get("text"), body.get("qid"), who))
            if act == "cancel":
                res = T.cancel_turn(tid, who)
                T.after_cancel(tid, who)
                return D._json_out(h, res)
            if act == "retry":
                return D._json_out(h, T.retry_turn(tid, who))
            if act == "note":
                return D._json_out(h, T.append_note(tid, body.get("text"), who))
            action_name = act[7:] if act.startswith("action/") else act
            return D._json_out(h, A.thread_action(tid, action_name, body, who))

        # 机器侧执行端接口
        if sub in ("/claim", "/heartbeat", "/append", "/complete", "/wait", "/reply", "/progress", "/ask", "/answer", "/handoff", "/release", "/delta", "/delegate", "/relay"):
            a = _require(h, "machine-or-admin")
            if not a:
                return D._err(h, "需要机器令牌（X-Dispatch-Key）", 401)
            role, mid = a
            if role == "admin":
                mid = (body.get("machine_id") or "").strip()
            T.note_client_info(h, mid, body)
            if sub == "/claim":
                wait_s = body.get("wait", 0)
                arole = body.get("role", "agent")
                if wait_s:
                    return D._json_out(h, T.claim_wait(mid, timeout=wait_s, role=arole))
                return D._json_out(h, T.claim_turn(mid, role=arole))
            if sub == "/heartbeat":
                return D._json_out(h, T.heartbeat(mid, body.get("task_id")))
            if sub == "/wait":
                return D._json_out(h, T.wait_message(body.get("task_id"), mid, role=role, after=body.get("after"), timeout=body.get("timeout", 20)))
            if sub == "/append":
                return D._json_out(h, T.append_output(body.get("task_id"), mid, body.get("text"), body.get("kind", "output")))
            if sub in ("/reply", "/progress"):
                kind = "output" if sub == "/reply" else "progress"
                return D._json_out(h, T.agent_append(body.get("task_id"), mid, body.get("text"), kind, blocks=body.get("blocks")))
            if sub == "/ask":
                return D._json_out(h, DEC.ask(body.get("task_id"), mid, body.get("question"), body.get("options"),
                                             allow_text=body.get("allow_text", False), expires_in_s=body.get("expires_in_s"),
                                             qid=body.get("qid"), role=role, style=body.get("style"), fields=body.get("fields")))
            if sub == "/answer":
                return D._json_out(h, DEC.answer(body.get("task_id"), option_id=body.get("option_id"), text=body.get("text"), qid=body.get("qid"), actor=who, wire="machine"))
            if sub == "/handoff":
                return D._json_out(h, T.handoff(body.get("task_id"), mid, reason=body.get("reason"), eta_s=body.get("eta_s")))
            if sub == "/release":
                return D._json_out(h, T.release(body.get("task_id"), mid, reason=body.get("reason"), to_agent=body.get("to_agent", True)))
            if sub == "/complete":
                res = T._complete(body.get("task_id"), mid, body.get("status", "done"), summary=body.get("summary"), error=body.get("error"))
                T.after_complete(body.get("task_id"))
                return D._json_out(h, res)
            if sub == "/delta":
                return D._json_out(h, TH.stream_delta(body.get("task_id"), mid, body.get("delta"), seq=body.get("seq"), done=body.get("done", False)))
            if sub in ("/delegate", "/relay"):
                return D._err(h, "Hark 中继与委托子任务已下线", 410)

        if sub == "/files/init":
            return D._json_out(h, F.upload_init(body.get("turn_id") or body.get("task_id"), mid if role == "machine" else who, role,
                                               body.get("name"), body.get("size"), body.get("sha256"),
                                               source=body.get("source"), caption=body.get("caption")))
        if sub == "/files/chunk":
            return D._json_out(h, F.upload_chunk(body.get("upload_id"), mid if role == "machine" else who, role,
                                                body.get("index"), body.get("data")))
        if sub == "/files/complete":
            return D._json_out(h, F.upload_complete(body.get("upload_id"), mid if role == "machine" else who, role))
    except (ValueError, LookupError, PermissionError) as e:
        status_code = 404 if isinstance(e, LookupError) else (403 if isinstance(e, PermissionError) else 400)
        return D._err(h, str(e), status_code)
    except D.Conflict as e:
        return D._err(h, str(e), 409)
    except Exception as e:
        return D._err(h, "%s: %s" % (type(e).__name__, e), 500)
    return D._err(h, "not found", 404)


def route(h, method):
    path_fn = getattr(h, "_path", None)
    p = path_fn() if path_fn else (urlparse(h.path).path if hasattr(h, "path") else "")
    if p == "/dispatch":
        raw_path = getattr(h, "path", "")
        qs = ("?" + urlparse(raw_path).query) if urlparse(raw_path).query else ""
        dest = ("/workbench/dispatch/" if raw_path.startswith("/workbench") else "/dispatch/") + qs
        if hasattr(h, "_send"):
            h._send("", "text/plain", 301, {"Location": dest})
        else:
            h.send_response(301)
            h.send_header("Location", dest)
            h.end_headers()
        return True
    if p == "/dispatch/":
        if method == "GET":
            return page(h, p)
        return False
    if p == "/mcp/dispatch":
        return handle_mcp(h, method)
    if p.startswith("/api/v1/dispatch"):
        return handle_rest(h, method, p)
    return False
