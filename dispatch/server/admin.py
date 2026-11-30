# -*- coding: utf-8 -*-
"""Dispatch 管理层：会话管理（标题/置顶/归档/软删除/恢复）、机器偏好（别名/置顶/排序/静音/移除/恢复）、总览。"""
import json
import time

from . import db as D

RESTORE_S = 7 * 86400


def migrate(c):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS thread_meta(
      thread_id TEXT PRIMARY KEY, title TEXT, pinned INTEGER NOT NULL DEFAULT 0, pin_order REAL,
      archived_at REAL, deleted_at REAL, deleted_by TEXT, updated_at REAL);
    CREATE TABLE IF NOT EXISTS machine_prefs(
      machine_id TEXT PRIMARY KEY, alias TEXT, pinned INTEGER NOT NULL DEFAULT 0, sort_order REAL,
      muted INTEGER NOT NULL DEFAULT 0, removed_at REAL, removed_by TEXT, updated_at REAL);
    """)


def _now():
    return time.time()


def _bucket(latest, awaiting, meta):
    if meta and meta.get("archived_at"):
        return "closed"
    if awaiting:
        return "awaiting"
    st = latest["status"]
    if st in ("running", "queued"):
        return "active"
    if st == "failed":
        return "failed"
    return "done"


def _ui_state(latest, awaiting):
    """面板会话状态：等你拍板 > 正在操作浏览器 > 回复出错 > 空闲。"""
    if awaiting > 0:
        return "needs_you", "等你拍板"
    st = latest["status"]
    if st in ("running", "queued"):
        return "working", "正在操作浏览器"
    if st == "failed":
        return "error", "回复出错"
    return "idle", "空闲"


def list_threads(machine_id=None, include=None, limit=300):
    """按会话聚合：根轮次 + 各轮 + 子轮次。返回最近活动排序；deleted/archived 由 include 控制。"""
    include = set((include or "").split(",")) - {""}
    c = D._db()
    try:
        rows = [dict(r) for r in c.execute(
            "SELECT id, machine_id, title, status, created_at, finished_at, thread_id, parent_id, kind, awaiting,"
            " cancel_requested, result_summary, error, relay_target FROM turns ORDER BY created_at").fetchall()]
        last = {r["turn_id"]: r for r in c.execute(
            "SELECT e.turn_id, e.id, e.kind, e.text, e.created_at FROM events e JOIN"
            " (SELECT turn_id, MAX(id) AS mid FROM events GROUP BY turn_id) m ON e.id=m.mid").fetchall()}
        metas = {m["thread_id"]: dict(m) for m in c.execute("SELECT * FROM thread_meta").fetchall()}
    finally:
        c.close()
    th = {}
    for r in rows:
        k = r["thread_id"] or r["id"]
        th.setdefault(k, []).append(r)
    out = []
    now = _now()
    for k, ts in th.items():
        root = next((t for t in ts if t["id"] == k), ts[0])
        meta = metas.get(k) or {}
        if meta.get("deleted_at") and "deleted" not in include:
            continue
        if not meta.get("deleted_at") and include == {"deleted"}:
            continue
        if meta.get("archived_at") and "archived" not in include and "deleted" not in include:
            continue
        if machine_id and root["machine_id"] != machine_id:
            continue
        main = [t for t in ts if not t["parent_id"]]
        latest = main[-1] if main else root
        awaiting = sum(1 for t in ts if t["awaiting"])
        running_children = [t for t in ts if t["parent_id"] and t["status"] in ("queued", "running")]
        ev = None
        for t in ts:
            e = last.get(t["id"])
            if e and (ev is None or e["id"] > ev["id"]):
                ev = dict(e, turn_id=t["id"])
        la = max([t["created_at"] for t in ts] + ([ev["created_at"]] if ev else []))
        prev = None
        if ev:
            txt = ev["text"] or ""
            if ev["kind"] in ("decision",):
                try:
                    txt = "❓ " + json.loads(txt).get("question", "")
                except ValueError:
                    pass
            elif ev["kind"] in ("decision_answer", "child", "child_done", "meta", "file"):
                try:
                    j = json.loads(txt)
                    txt = {"decision_answer": "已答：" + str(j.get("label") or j.get("text") or ""),
                           "child": "委托 → " + str(j.get("machine_id") or ""),
                           "child_done": "子任务%s" % ("完成" if j.get("status") == "done" else "结束"),
                           "meta": "会话已更新", "file": "📎 " + str(j.get("name") or "附件")}[ev["kind"]]
                except (ValueError, KeyError):
                    pass
            prev = {"kind": ev["kind"], "text": D._clip(txt.replace("\n", " "), 140), "turn_id": ev["turn_id"],
                    "at": D._iso(ev["created_at"])}
        ui_state, reason = _ui_state(latest, awaiting)
        out.append({
            "thread_id": k, "machine_id": root["machine_id"],
            "title": meta.get("title") or root["title"], "auto_title": root["title"],
            "pinned": bool(meta.get("pinned")), "pin_order": meta.get("pin_order"),
            "archived": bool(meta.get("archived_at")), "deleted": bool(meta.get("deleted_at")),
            "deleted_at": meta.get("deleted_at") and D._iso(meta["deleted_at"]),
            "restorable": bool(meta.get("deleted_at") and now - meta["deleted_at"] < RESTORE_S),
            "bucket": _bucket(latest, awaiting, meta), "status": latest["status"],
            "ui_state": ui_state, "reason": reason,
            "latest_turn_id": latest["id"], "turns": len(main), "children": len(ts) - len(main),
            "children_active": len(running_children), "awaiting": awaiting,
            "cancel_requested": bool(latest["cancel_requested"]),
            "created_at": D._iso(root["created_at"]), "last_activity": D._iso(la), "last_ts": la,
            "cursor": ev["id"] if ev else 0, "preview": prev,
            "relay": any(t["relay_target"] for t in ts)})
    out.sort(key=lambda x: (not x["pinned"], -(x["last_ts"] or 0)))
    return {"threads": out[:max(1, min(int(limit or 300), 1000))], "generated_at": D._iso()}


def _root(c, any_id):
    r = c.execute("SELECT id, thread_id FROM turns WHERE id=?", (any_id,)).fetchone()
    if not r:
        r = c.execute("SELECT id, thread_id FROM turns WHERE thread_id=? ORDER BY created_at ASC LIMIT 1", (any_id,)).fetchone()
    if not r:
        raise LookupError("会话不存在")
    return r["thread_id"] or r["id"]


def _meta_upsert(c, tid, **kv):
    c.execute("INSERT OR IGNORE INTO thread_meta(thread_id, updated_at) VALUES(?,?)", (tid, _now()))
    sets = ", ".join("%s=?" % k for k in kv)
    c.execute("UPDATE thread_meta SET %s, updated_at=? WHERE thread_id=?" % sets, list(kv.values()) + [_now(), tid])


def _meta_event(c, tid, action, actor, extra=None):
    d = {"action": action, "by": actor}
    d.update(extra or {})
    D._event(c, tid, "meta", json.dumps(d, ensure_ascii=False))


def _bump():
    D.BUS.bump()


def thread_action(any_id, action, body, actor):
    body = body or {}
    with D._LOCK:
        c = D._db()
        try:
            tid = _root(c, any_id)
            m = c.execute("SELECT * FROM thread_meta WHERE thread_id=?", (tid,)).fetchone()
            m = dict(m) if m else {}
            res = {"ok": True, "thread_id": tid, "action": action}
            if action == "meta":
                kv = {}
                if "title" in body:
                    t = (body.get("title") or "").strip()
                    if len(t) > 80:
                        raise ValueError("标题最多 80 字")
                    kv["title"] = t or None
                if "pinned" in body:
                    kv["pinned"] = 1 if body.get("pinned") else 0
                    kv["pin_order"] = _now() if body.get("pinned") else None
                if not kv:
                    raise ValueError("没有要改的字段（title / pinned）")
                _meta_upsert(c, tid, **kv)
                _meta_event(c, tid, "meta", actor, {k: v for k, v in kv.items() if k != "pin_order"})
            elif action == "archive":
                _meta_upsert(c, tid, archived_at=_now())
                _meta_event(c, tid, "archive", actor)
            elif action == "reopen":
                if m.get("deleted_at"):
                    raise ValueError("会话已删除，请先恢复")
                _meta_upsert(c, tid, archived_at=None)
                _meta_event(c, tid, "reopen", actor)
            elif action == "delete":
                active = [r["id"] for r in c.execute(
                    "SELECT id FROM turns WHERE (id=? OR thread_id=?) AND status IN ('queued','running')",
                    (tid, tid)).fetchall()]
                if active and not body.get("cancel_running"):
                    c.commit()
                    raise D.Conflict("会话里还有 %d 个进行中的轮次，先取消再删除（cancel_running=true）" % len(active))
                res["cancelled"] = active
                _meta_upsert(c, tid, deleted_at=_now(), deleted_by=actor)
                _meta_event(c, tid, "delete", actor, {"cancelled": active})
            elif action == "restore":
                if not m.get("deleted_at"):
                    raise ValueError("会话没有被删除")
                if _now() - m["deleted_at"] > RESTORE_S:
                    raise D.Conflict("已超过 7 天恢复期")
                _meta_upsert(c, tid, deleted_at=None, deleted_by=None)
                _meta_event(c, tid, "restore", actor)
            else:
                raise ValueError("未知操作")
            c.commit()
        finally:
            c.close()
    for x in res.get("cancelled") or []:
        try:
            from . import turns as T
            T.cancel_turn(x, actor)
            T.after_cancel(x, actor)
        except Exception:
            pass
    D._audit({"phase": "dispatch", "action": "thread-" + action, "title": "分发：会话 %s %s" % (tid, action),
              "params": {"id": tid}, "entry": actor, "result": "ok"})
    return res


def prefs_map(c):
    return {r["machine_id"]: dict(r) for r in c.execute("SELECT * FROM machine_prefs").fetchall()}


def _prefs_upsert(c, mid, **kv):
    c.execute("INSERT OR IGNORE INTO machine_prefs(machine_id, updated_at) VALUES(?,?)", (mid, _now()))
    sets = ", ".join("%s=?" % k for k in kv)
    c.execute("UPDATE machine_prefs SET %s, updated_at=? WHERE machine_id=?" % sets, list(kv.values()) + [_now(), mid])


def machine_prefs(mid, body, actor):
    kv = {}
    if "alias" in body:
        a = (body.get("alias") or "").strip()
        if len(a) > 40:
            raise ValueError("别名最多 40 字")
        kv["alias"] = a or None
    if "pinned" in body:
        kv["pinned"] = 1 if body.get("pinned") else 0
    if "muted" in body:
        kv["muted"] = 1 if body.get("muted") else 0
    if "sort_order" in body:
        kv["sort_order"] = float(body["sort_order"]) if body["sort_order"] is not None else None
    if not kv:
        raise ValueError("没有要改的字段（alias / pinned / muted / sort_order）")
    with D._LOCK:
        c = D._db()
        try:
            _prefs_upsert(c, mid, **kv)
            c.commit()
        finally:
            c.close()
    _bump()
    D._audit({"phase": "dispatch", "action": "machine-prefs", "title": "分发：机器 %s 偏好" % mid,
              "params": {"id": mid, "fields": sorted(kv)}, "entry": actor, "result": "ok"})
    return {"ok": True, "machine_id": mid, "updated": sorted(kv)}


def machine_order(ids, actor):
    if not isinstance(ids, list) or not all(isinstance(x, str) for x in ids) or len(ids) > 200:
        raise ValueError("ids 必须是机器 id 列表")
    with D._LOCK:
        c = D._db()
        try:
            for i, mid in enumerate(ids):
                _prefs_upsert(c, mid, sort_order=float(i))
            c.commit()
        finally:
            c.close()
    _bump()
    return {"ok": True, "order": ids}


def machine_remove(mid, body, actor):
    """移除 = 吊销 token + 从列表隐藏（软删除）。必须回填机器名确认；进行中的轮次按 running=cancel|keep 处理。"""
    if (body.get("confirm") or "").strip() != mid:
        raise ValueError("请输入机器名「%s」确认移除" % mid)
    mode = body.get("running") or ""
    with D._LOCK:
        c = D._db()
        try:
            row = c.execute("SELECT id FROM machines WHERE id=?", (mid,)).fetchone()
            active = [r["id"] for r in c.execute(
                "SELECT id FROM turns WHERE machine_id=? AND status IN ('queued','running')", (mid,)).fetchall()]
            if active and mode not in ("cancel", "keep"):
                raise D.Conflict("这台机器还有 %d 个进行中/排队的轮次：选择 running=cancel（取消）或 keep（保留在历史里）" % len(active))
            if row:
                import secrets as _s
                c.execute("UPDATE machines SET token_hash=?, revoked=1 WHERE id=?",
                          (D._hash_secret(_s.token_urlsafe(32)), mid))
            _prefs_upsert(c, mid, removed_at=_now(), removed_by=actor)
            c.commit()
        finally:
            c.close()
    cancelled = []
    if mode == "cancel":
        for x in active:
            try:
                from . import turns as T
                T.cancel_turn(x, actor)
                T.after_cancel(x, actor)
                cancelled.append(x)
            except Exception:
                pass
    _bump()
    D._audit({"phase": "dispatch", "action": "machine-remove", "title": "分发：移除机器 " + mid,
              "params": {"id": mid, "running": mode, "cancelled": cancelled}, "entry": actor, "result": "ok"})
    return {"ok": True, "machine_id": mid, "revoked": bool(row), "cancelled": cancelled,
            "kept": active if mode == "keep" else [],
            "note": "令牌已吊销、已从列表隐藏；会话与审计都保留。恢复后需重新「生成令牌」。"}


def machine_restore(mid, actor):
    with D._LOCK:
        c = D._db()
        try:
            r = c.execute("SELECT removed_at FROM machine_prefs WHERE machine_id=?", (mid,)).fetchone()
            if not r or not r["removed_at"]:
                raise ValueError("这台机器没有被移除")
            _prefs_upsert(c, mid, removed_at=None, removed_by=None)
            c.commit()
        finally:
            c.close()
    _bump()
    D._audit({"phase": "dispatch", "action": "machine-restore", "title": "分发：恢复机器 " + mid,
              "params": {"id": mid}, "entry": actor, "result": "ok"})
    return {"ok": True, "machine_id": mid, "note": "已回到列表；令牌仍是吊销状态，点「生成令牌」重新接入"}


def decorate_machines(res):
    """把偏好合并进 /machines：别名、置顶、排序、静音；已移除的挪到 res.removed。"""
    c = D._db()
    try:
        pm = prefs_map(c)
    finally:
        c.close()
    keep, removed = [], []
    for m in res.get("machines", []):
        p = pm.get(m["id"]) or {}
        m["alias"] = p.get("alias")
        m["pinned"] = bool(p.get("pinned"))
        m["sort_order"] = p.get("sort_order")
        m["muted"] = bool(p.get("muted"))
        if p.get("removed_at"):
            m["removed_at"] = D._iso(p["removed_at"])
            removed.append(m)
        else:
            keep.append(m)
    seen = {m["id"] for m in keep + removed}
    for mid, p in pm.items():
        if p.get("removed_at") and mid not in seen:
            removed.append({"id": mid, "display_name": mid, "alias": p.get("alias"), "registered": False,
                            "removed_at": D._iso(p["removed_at"]), "heartbeat_live": False, "tailnet_online": False})
    keep.sort(key=lambda m: (not m["pinned"], m["sort_order"] if m["sort_order"] is not None else 1e9,
                             not m.get("registered"), not m.get("heartbeat_live"), m["id"]))
    res["machines"] = keep
    res["removed"] = removed
    return res


def overview():
    from . import turns as T
    ms = T.machines_with_proto() if hasattr(T, "machines_with_proto") else {"machines": []}
    c = D._db()
    try:
        now = _now()
        running = c.execute("SELECT COUNT(DISTINCT COALESCE(thread_id,id)) FROM turns WHERE status='running'").fetchone()[0]
        queued = c.execute("SELECT COUNT(*) FROM turns WHERE status='queued'").fetchone()[0]
        awaiting = c.execute("SELECT COUNT(*) FROM decisions WHERE status='open'").fetchone()[0]
        failed = c.execute("SELECT COUNT(*) FROM turns WHERE status='failed' AND COALESCE(finished_at,created_at)>?",
                           (now - 86400,)).fetchone()[0]
        done = c.execute("SELECT COUNT(*) FROM turns WHERE status='done' AND COALESCE(finished_at,created_at)>?",
                         (now - 86400,)).fetchone()[0]
        feed = [dict(r) for r in c.execute(
            "SELECT e.id, e.turn_id, e.seq, e.kind, e.text, e.created_at, t.machine_id, t.title,"
            " COALESCE(t.thread_id, t.id) AS thread_id FROM events e JOIN turns t ON t.id=e.turn_id"
            " WHERE e.kind NOT IN ('meta') ORDER BY e.id DESC LIMIT 40").fetchall()]
        cursor = D._max_id(c)
    finally:
        c.close()
    for f in feed:
        f["created_at"] = D._iso(f["created_at"])
        f["text"] = D._clip(f["text"] or "", 300)
    live = sum(1 for m in ms.get("machines", []) if m.get("heartbeat_live"))
    reg = sum(1 for m in ms.get("machines", []) if m.get("registered"))
    rt_st = T.status() if hasattr(T, "status") else {}
    return {"machines": ms.get("machines", []), "removed": ms.get("removed", []),
            "server_protocol": ms.get("server_protocol"),
            "stats": {"machines_live": live, "machines_registered": reg, "sessions_running": running,
                      "turns_queued": queued, "decisions_open": awaiting, "failed_24h": failed, "done_24h": done},
            "feed": feed, "cursor": cursor, "rt": rt_st, "generated_at": D._iso()}
