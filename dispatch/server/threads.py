# -*- coding: utf-8 -*-
"""Dispatch 会话管道：续聊追加、读取会话树、Token Delta 广播与实时推流。"""
import json
import logging
import threading
import time

from . import db as D
from . import bus as B
from . import decisions as DEC
from . import turns as T

logger = logging.getLogger("dispatch.threads")

MAX_MSG = 8000


def _thread_of(r):
    try:
        return r["thread_id"] or r["id"]
    except Exception:
        return r["id"]


def _thread_tasks(c, thread):
    return [dict(x) for x in c.execute(
        "SELECT * FROM turns WHERE id=? OR thread_id=? ORDER BY created_at, rowid", (thread, thread)).fetchall()]


def post_message(turn_id, text, actor=""):
    """web 续聊：发到会话里。

    - 会话当前轮次正在执行且 agent 在线（rt）→ 直接注入（kind=user），agent 用 wait 秒级收到；
    - 当前轮次还在排队未认领 → 追加进它的 prompt，同时记一条 user 事件；
    - 其他（已结束 / 老 runner 正在跑）→ 同一会话开新一轮，排在后面执行。"""
    text = (text or "").strip()
    if not text:
        raise ValueError("消息不能为空")
    if len(text) > MAX_MSG:
        raise ValueError("消息太长（上限 %d 字）" % MAX_MSG)
    with D._LOCK:
        c = D._db()
        try:
            r = D._row(c, turn_id)
            if not r:
                raise LookupError("会话不存在")
            r = dict(r)
            thread = _thread_of(r)
            latest = c.execute("SELECT * FROM turns WHERE (id=? OR thread_id=?) AND parent_id IS NULL"
                               " ORDER BY created_at DESC, rowid DESC LIMIT 1", (thread, thread)).fetchone()
            latest = dict(latest) if latest else r
            now = D._now()
            mode = None
            tid = None
            from . import machines
            target_machine = latest.get("machine_id") or machines.get_default_machine()
            is_live_daemon = machines.is_local_daemon(target_machine)

            if latest["status"] == "queued" and not is_live_daemon:
                add = "\n\n【补充消息 %s】\n%s" % (time.strftime("%H:%M", time.localtime(now)), text)
                if len(latest["prompt"]) + len(add) <= D.MAX_PROMPT:
                    c.execute("UPDATE turns SET prompt=prompt||? WHERE id=? AND status='queued'", (add, latest["id"]))
                    if c.execute("SELECT changes()").fetchone()[0] == 1:
                        tid = latest["id"]
                        _, eid = D._event(c, tid, "user", text)
                        mode = "appended"
            if not mode:
                # 无论是历史轮次已完成（done）、失败、取消，还是上一轮正在执行中（running）
                # 续聊新消息必须作为新一轮（new_turn）独立开辟，彻底避免覆盖历史 prompt 或破坏已生成 output 结果
                tid = T._new_turn(c, latest, text, actor)
                mode = "new_turn"
                eid = None
            c.commit()
            B.BUS.bump()
        finally:
            c.close()
    try:
        from . import web_daemon
        from . import machines
        target_machine = latest.get("machine_id") or machines.get_default_machine()
        web_daemon.dispatch_chat_streaming(tid, target_machine, text, thread)
    except Exception as _d_err:
        if is_live_daemon:
            logger.info("Live daemon dispatch exception suppressed: %s", _d_err)
        else:
            with D._LOCK:
                c = D._db()
                try:
                    D._event(c, tid, "error", "自动化调度异常：%s" % _d_err)
                    c.commit()
                    B.BUS.bump()
                finally:
                    c.close()
            raise ValueError("自动化调度异常：%s" % _d_err)
    D._audit({"phase": "dispatch", "action": "thread-message", "title": "分发：续聊 %s（%s）" % (thread, mode),
              "params": {"id": tid, "thread_id": thread}, "entry": actor, "result": "ok"})
    return {"ok": True, "mode": mode, "turn_id": tid, "task_id": tid, "thread_id": thread,
            "note": {"in_session": "已直接送达正在执行的 agent",
                     "appended": "已追加到排队中的这一轮，认领时一起看到",
                     "new_turn": "已在同一会话开新一轮，等机器认领"}[mode]}


def get_thread(turn_id, role="browser", mid=None, events_per_turn=800, wire="panel",
               tail_turns=None, before_id=None, since_id=None, after_turn=None):
    """读取会话树。panel 返回 turns/turn_id；machine（MCP dispatch_get_thread）
    保持 tasks/task_id 与事件 task_id/task 线缆兼容。
    面板可传窗口参数走快速路径（尾窗 tail_turns / 往前翻页 before_id / 重开增量
    since_id+after_turn）：只组装窗口内的轮次与事件，内容对齐改为后台异步。"""
    if wire == "panel" and role in ("browser", "admin") and (tail_turns or before_id or since_id is not None):
        return _get_thread_window(turn_id, role, mid, events_per_turn, tail_turns=tail_turns,
                                  before_id=before_id, since_id=since_id, after_turn=after_turn)
    id_key = "turn_id" if wire == "panel" else "task_id"
    fu_key = "follow_up_turn_id" if wire == "panel" else "follow_up_task_id"
    list_key = "turns" if wire == "panel" else "tasks"
    with D._LOCK:
        c = D._db()
        try:
            r = D._row(c, turn_id)
            if not r:
                # 兼容按 thread_id 查询：若非轮次 ID，从 thread_id 索引首个轮次
                row = c.execute("SELECT * FROM turns WHERE thread_id=? ORDER BY created_at ASC LIMIT 1", (turn_id,)).fetchone()
                if row:
                    r = dict(row)
            if not r:
                return None
            if not D._can_see(c, r, role, mid):
                raise PermissionError("无权查看这个会话")
            thread = _thread_of(r)
            changed = False
            turns = _thread_tasks(c, thread)
            now_t = D._now()
            latest_turn_id = turns[-1]["id"] if turns else None
            for t in turns:
                changed = DEC._sync_legacy(c, t["id"]) or changed
                is_latest = (t["id"] == latest_turn_id)
                if t.get("status") == "running":
                    try:
                        from . import web_daemon
                        if web_daemon.reconcile_orphaned_turn(c, t["id"]):
                            changed = True
                    except Exception:
                        pass
                elif (now_t - (t.get("finished_at") or 0)) < 600 or t.get("error") == "服务重启或流式通信中断":
                    try:
                        from . import web_daemon
                        if web_daemon.reconcile_turn_content(c, t["id"]):
                            changed = True
                    except Exception:
                        pass
            if changed:
                c.commit()
                turns = _thread_tasks(c, thread)
            out = []
            for t in turns:
                if role == "machine" and not D._can_see(c, t, role, mid):
                    continue
                p = D._pub(t)
                evs = c.execute("SELECT id, turn_id, seq, kind, text, created_at FROM events WHERE turn_id=?"
                                " ORDER BY seq DESC LIMIT ?", (t["id"], events_per_turn)).fetchall()
                p["events"] = [D._ev_out(e, wire=wire) for e in reversed(evs)]
                # 若当前轮次在内存中正处于流式推流中，合成临时输出事件，防止前端重查时气泡闪烁清空
                active_delta = B.get_active_deltas(t["id"])
                if active_delta and not any(e.get("kind") == "output" for e in p["events"]):
                    max_seq = max([e.get("seq", 0) for e in p["events"]], default=0)
                    p["events"].append({
                        "id": -1,
                        id_key: t["id"],
                        "seq": max_seq + 1,
                        "kind": "output",
                        "text": active_delta,
                        "created_at": D._iso(),
                    })
                ds = c.execute("SELECT qid, status, answer_option, answer_label, answer_text, expires_at,"
                               " follow_up_turn_id FROM decisions WHERE turn_id=?", (t["id"],)).fetchall()
                p["decisions"] = {d["qid"]: {"status": d["status"], "option_id": d["answer_option"],
                                             "label": d["answer_label"], "text": d["answer_text"],
                                             "expires_at": d["expires_at"] and D._iso(d["expires_at"]),
                                             fu_key: d["follow_up_turn_id"]} for d in ds}
                out.append(p)
            cursor = D._max_id(c)
        finally:
            c.close()
    res = {"thread_id": thread, list_key: out, "cursor": cursor, "generated_at": D._iso()}
    if wire != "panel":
        res["task_id"] = turn_id
    return res


# ── 面板快速路径：窗口读取 + 后台对齐 ────────────────────────────────────
_RECONCILE_INFLIGHT = set()
_RECONCILE_LAST = {}
_RECONCILE_GUARD = threading.Lock()


def _schedule_reconcile(thread, turn_ids):
    """把内容对齐挪出读路径：后台线程在锁内对指定轮次做 orphan/content 对齐，
    有变化时 commit 并 bump，面板经 SSE/增量拉取自行愈合。同一会话同时只跑一个，
    且两次调度至少间隔 2 秒。"""
    if not turn_ids:
        return
    now_t = time.time()
    with _RECONCILE_GUARD:
        if thread in _RECONCILE_INFLIGHT or now_t - _RECONCILE_LAST.get(thread, 0) < 2:
            return
        _RECONCILE_INFLIGHT.add(thread)
        _RECONCILE_LAST[thread] = now_t

    def run():
        try:
            with D._LOCK:
                c = D._db()
                try:
                    turns = _thread_tasks(c, thread)
                    by_id = {t["id"]: t for t in turns}
                    changed = False
                    for tid in turn_ids:
                        t = by_id.get(tid)
                        if not t:
                            continue
                        try:
                            from . import web_daemon
                            if t.get("status") == "running":
                                if web_daemon.reconcile_orphaned_turn(c, tid):
                                    changed = True
                            elif web_daemon.reconcile_turn_content(c, tid):
                                changed = True
                        except Exception:
                            pass
                    if changed:
                        c.commit()
                        B.BUS.bump()
                finally:
                    c.close()
        except Exception:
            pass
        finally:
            with _RECONCILE_GUARD:
                _RECONCILE_INFLIGHT.discard(thread)

    threading.Thread(target=run, daemon=True, name="reconcile-" + thread).start()


def _get_thread_window(turn_id, role, mid, events_per_turn, tail_turns=None,
                       before_id=None, since_id=None, after_turn=None):
    """面板窗口读：尾窗 / before 往前翻页 / since 增量。响应在全量形状上加
    windowed/delta/has_more/oldest_turn_id；增量里老轮次只带 since 之后的新事件
    并标 _partial，新轮次带全量事件。读路径内不做任何 HTTP 对齐（见 _schedule_reconcile）。"""
    try:
        tail_turns = max(1, min(int(tail_turns or 10), 50))
    except (TypeError, ValueError):
        tail_turns = 10
    with D._LOCK:
        c = D._db()
        try:
            r = D._row(c, turn_id)
            if not r:
                row = c.execute("SELECT * FROM turns WHERE thread_id=? ORDER BY created_at ASC LIMIT 1", (turn_id,)).fetchone()
                if row:
                    r = dict(row)
            if not r:
                return None
            if not D._can_see(c, r, role, mid):
                raise PermissionError("无权查看这个会话")
            thread = _thread_of(r)
            turns = _thread_tasks(c, thread)
            now_t = D._now()
            latest_turn_id = turns[-1]["id"] if turns else None
            changed = False
            eligible = []
            for t in turns:
                changed = DEC._sync_legacy(c, t["id"]) or changed
                if t.get("status") == "running" \
                        or (now_t - (t.get("finished_at") or 0)) < 600 \
                        or t.get("error") == "服务重启或流式通信中断":
                    eligible.append(t["id"])
            if changed:
                c.commit()
            _schedule_reconcile(thread, eligible)

            idx = {t["id"]: i for i, t in enumerate(turns)}
            delta = since_id is not None
            partial_from = {}
            if delta and after_turn in idx:
                ai = idx[after_turn]
                new_ids = {t["id"] for t in turns[ai + 1:]}
                changed_ids = {row[0] for row in c.execute(
                    "SELECT DISTINCT turn_id FROM events WHERE id>? AND turn_id IN"
                    " (SELECT id FROM turns WHERE id=? OR thread_id=?)",
                    (since_id, thread, thread)).fetchall()}
                win = [t for t in turns if t["id"] in new_ids or t["id"] in changed_ids]
                partial_from = {t["id"]: since_id for t in win if t["id"] not in new_ids}
            elif before_id and before_id in idx:
                bi = idx[before_id]
                win = turns[max(0, bi - tail_turns):bi]
                delta = False
            else:
                win = turns[-tail_turns:]
                delta = False
            out = []
            for t in win:
                p = D._pub(t)
                if t["id"] in partial_from:
                    evs = c.execute("SELECT id, turn_id, seq, kind, text, created_at FROM events"
                                    " WHERE turn_id=? AND id>? ORDER BY seq DESC LIMIT ?",
                                    (t["id"], partial_from[t["id"]], events_per_turn)).fetchall()
                    p["_partial"] = True
                else:
                    evs = c.execute("SELECT id, turn_id, seq, kind, text, created_at FROM events"
                                    " WHERE turn_id=? ORDER BY seq DESC LIMIT ?",
                                    (t["id"], events_per_turn)).fetchall()
                p["events"] = [D._ev_out(e, wire="panel") for e in reversed(evs)]
                active_delta = B.get_active_deltas(t["id"])
                if active_delta and not any(e.get("kind") == "output" for e in p["events"]):
                    max_seq = max([e.get("seq", 0) for e in p["events"]], default=0)
                    p["events"].append({
                        "id": -1, "turn_id": t["id"], "seq": max_seq + 1,
                        "kind": "output", "text": active_delta, "created_at": D._iso(),
                    })
                ds = c.execute("SELECT qid, status, answer_option, answer_label, answer_text, expires_at,"
                               " follow_up_turn_id FROM decisions WHERE turn_id=?", (t["id"],)).fetchall()
                p["decisions"] = {d["qid"]: {"status": d["status"], "option_id": d["answer_option"],
                                             "label": d["answer_label"], "text": d["answer_text"],
                                             "expires_at": d["expires_at"] and D._iso(d["expires_at"]),
                                             "follow_up_turn_id": d["follow_up_turn_id"]} for d in ds}
                out.append(p)
            has_more = idx[out[0]["id"]] > 0 if out else False
            cursor = D._max_id(c)
        finally:
            c.close()
    return {"thread_id": thread, "turns": out, "cursor": cursor, "generated_at": D._iso(),
            "windowed": True, "delta": bool(delta), "has_more": has_more,
            "oldest_turn_id": out[0]["id"] if out else None}


def stream_delta(turn_id, machine_id, delta, seq=None, done=False, full_text=None):
    """Token delta 增量推流：内存高速缓冲与 SSE 广播，done=True 时单次安全合并落盘。"""
    delta = delta or ""
    now = D._now()
    thread_id = None
    with D._LOCK:
        c = D._db()
        try:
            r = D._row(c, turn_id)
            if not r:
                raise LookupError("轮次不存在")
            r = dict(r)
            # 对话流式推流：自动保证处于 running 状态并绑定当前机器，不因历史终态或所有权校验拦截推流
            if r.get("status") != "running" or r.get("claimed_by") != machine_id:
                c.execute("UPDATE turns SET status='running', claimed_by=?, started_at=COALESCE(started_at, ?), finished_at=NULL, error=NULL WHERE id=?",
                          (machine_id, now, turn_id))
            tid = r["id"]
            thread_id = _thread_of(r)
            # 节流更新心跳与租期：done=True 或与上次更新相隔超过 3 秒时才写库，消除高频微 Token 的磁盘瓶颈
            last_rt = r.get("rt_live_at") or 0
            if done or (now - last_rt >= 3):
                c.execute("UPDATE turns SET rt_live_at=?, lease_until=CASE WHEN kind IN ('relay', 'turn') THEN NULL ELSE " + D._lease_sql() + " END"
                          " WHERE id=?", (now, now, turn_id))
                c.execute("UPDATE machines SET last_heartbeat_at=?, last_seen_at=? WHERE id=?", (now, now, machine_id))
                accum = B.get_active_deltas(turn_id)
                if accum and not done:
                    out_row = c.execute("SELECT id FROM events WHERE turn_id=? AND kind='output' ORDER BY seq DESC LIMIT 1", (turn_id,)).fetchone()
                    if out_row:
                        c.execute("UPDATE events SET text=? WHERE id=?", (accum, out_row["id"]))
                    else:
                        D._event(c, turn_id, "output", accum)
                c.commit()
        finally:
            c.close()

    merged_text = None
    callbacks = []
    global_cbs = []
    with B._ACTIVE_DELTAS_LOCK:
        info = B._ACTIVE_DELTAS.setdefault(turn_id, {"chunks": [], "seq": 0, "last_at": now})
        if delta:
            info["chunks"].append(delta)
        info["seq"] += 1
        info["last_at"] = now

        callbacks = list(B._DELTA_SUBSCRIBERS.get(turn_id, []))
        global_cbs = list(B._DELTA_GLOBAL_LISTENERS)

        if done:
            merged_text = "".join(info["chunks"]) or (full_text or "")
            B._ACTIVE_DELTAS.pop(turn_id, None)

    for cb in callbacks:
        try:
            cb(delta, done)
        except Exception:
            pass
    for gcb in global_cbs:
        try:
            gcb(turn_id, delta, done, thread_id)
        except Exception:
            pass

    if done:
        text_to_save = merged_text or (full_text or "")
        eid = None
        seq = None
        with D._LOCK:
            c = D._db()
            try:
                c.execute(
                    "UPDATE turns SET status='done', finished_at=?, lease_until=NULL, result_summary=? WHERE id=?",
                    (now, (text_to_save[:D.MAX_TITLE] if text_to_save else None), turn_id),
                )
                if text_to_save:
                    out_row = c.execute("SELECT id, seq FROM events WHERE turn_id=? AND kind='output' ORDER BY seq DESC LIMIT 1", (turn_id,)).fetchone()
                    if out_row:
                        c.execute("UPDATE events SET text=? WHERE id=?", (text_to_save, out_row["id"]))
                        seq, eid = out_row["seq"], out_row["id"]
                    else:
                        seq, eid = D._event(c, turn_id, "output", text_to_save)
                c.commit()
            finally:
                c.close()
        B.BUS.bump()
        return {"ok": True, "done": True, "merged_len": len(text_to_save), "event_id": eid, "seq": seq}

    return {"ok": True, "done": False, "chunk_len": len(delta)}


def subscribe_deltas(turn_id, callback):
    return B.subscribe_deltas(turn_id, callback)


def get_active_deltas(turn_id):
    return B.get_active_deltas(turn_id)