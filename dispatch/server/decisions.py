# -*- coding: utf-8 -*-
"""Dispatch 决策卡片：问答 (ask / answer)、过期判定、前序卡片同步。"""
import json
import secrets
import time

from . import db as D


def _recount_awaiting(c, turn_id):
    n = c.execute("SELECT COUNT(*) FROM decisions WHERE turn_id=? AND status='open'",
                  (turn_id,)).fetchone()[0]
    c.execute("UPDATE turns SET awaiting=? WHERE id=?", (1 if n else 0, turn_id))


def _parse_decision(text):
    try:
        d = json.loads(text)
    except (ValueError, TypeError):
        return None
    return d if isinstance(d, dict) and d.get("qid") and d.get("question") else None


def _sync_legacy(c, turn_id):
    """老协议（append kind=decision）发的卡片补登记到 decisions 表，统一答题逻辑。"""
    evs = c.execute("SELECT seq, kind, text, created_at FROM events WHERE turn_id=?"
                    " AND kind IN ('decision','decision_answer') ORDER BY seq", (turn_id,)).fetchall()
    answered = {}
    for e in evs:
        if e["kind"] == "decision_answer":
            try:
                d = json.loads(e["text"])
            except ValueError:
                d = {}
            if isinstance(d, dict) and d.get("qid"):
                answered[str(d["qid"])] = d
    changed = False
    for e in evs:
        if e["kind"] != "decision":
            continue
        d = _parse_decision(e["text"])
        if not d:
            continue
        qid = str(d["qid"])
        if c.execute("SELECT 1 FROM decisions WHERE turn_id=? AND qid=?", (turn_id, qid)).fetchone():
            continue
        a = answered.get(qid)
        try:
            exp = float(d.get("expires_ts") or 0) or None
        except (TypeError, ValueError):
            exp = None
        # 事件体里的 follow_up_task_id 是机器线缆键，读取后存入 follow_up_turn_id 列。
        c.execute("INSERT OR IGNORE INTO decisions(id, turn_id, qid, event_seq, question, options,"
                  " allow_text, expires_at, status, answer_option, answer_label, answer_text,"
                  " answered_by, answered_at, follow_up_turn_id, created_at)"
                  " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  ("dec_" + secrets.token_hex(6), turn_id, qid, e["seq"], str(d["question"])[:500],
                   json.dumps(d.get("options") or [], ensure_ascii=False),
                   1 if d.get("allow_text") else 0, exp,
                   "answered" if a else "open",
                   a and a.get("option_id"), a and a.get("label"), a and a.get("text"),
                   a and "legacy", a and e["created_at"], a and a.get("follow_up_task_id"),
                   e["created_at"]))
        changed = True
    if changed:
        _recount_awaiting(c, turn_id)
    return changed


def _norm_options(options):
    out = []
    for o in options or []:
        if isinstance(o, str):
            o = {"id": o, "label": o}
        if not isinstance(o, dict):
            raise ValueError("选项必须是 {id,label,detail?}")
        oid = str(o.get("id") or o.get("label") or "").strip()[:40]
        label = str(o.get("label") or oid).strip()[:80]
        if not oid or not label:
            raise ValueError("每个选项都要有 id 和 label")
        item = {"id": oid, "label": label}
        if o.get("detail"):
            item["detail"] = str(o["detail"])[:200]
        out.append(item)
    if len({o["id"] for o in out}) != len(out):
        raise ValueError("选项 id 不能重复")
    return out


def ask(turn_id, machine_id, question, options=None, allow_text=False, expires_in_s=None,
        qid=None, role="machine", source=None, style=None, fields=None):
    """agent 发决策卡片：轮次进入 input_required，前端渲染卡片，用户点选/输入后 agent 用 wait 立即拿到。"""
    question = (question or "").strip()
    if not question:
        raise ValueError("question 不能为空")
    if len(question) > 500:
        raise ValueError("question 太长（上限 500 字）")
    opts = _norm_options(options)
    if not opts and not allow_text:
        raise ValueError("至少要有 1 个选项，或 allow_text=true 允许自由输入")
    if len(opts) > 6:
        raise ValueError("选项最多 6 个")
    exp = None
    if expires_in_s:
        try:
            s = int(expires_in_s)
        except (TypeError, ValueError):
            raise ValueError("expires_in_s 必须是整数秒")
        if not 30 <= s <= 7 * 86400:
            raise ValueError("expires_in_s 范围 30 秒 – 7 天")
        exp = D._now() + s
    qid = (str(qid).strip() if qid else "q" + secrets.token_hex(4))[:40]
    with D._LOCK:
        c = D._db()
        try:
            r = D._row(c, turn_id)
            if not r:
                raise LookupError("轮次不存在")
            if role == "machine" and (r["claimed_by"] != machine_id or r["status"] != "running"):
                raise ValueError("只能在自己正在执行的轮次里提问（当前 %s）" % r["status"])
            if c.execute("SELECT 1 FROM decisions WHERE turn_id=? AND qid=?", (turn_id, qid)).fetchone():
                raise D.Conflict("qid %s 已用过，换一个" % qid)
            now = D._now()
            did = "dec_" + secrets.token_hex(6)
            payload = {"v": 2, "qid": qid, "decision_id": did, "question": question,
                       "options": opts, "allow_text": bool(allow_text),
                       "expires_at": exp and D._iso(exp), "expires_ts": exp,
                       "from": r["machine_id"]}
            if source:
                payload["source"] = source
            if style in ("approval",):
                payload["style"] = style
            if isinstance(fields, list):
                payload["fields"] = [{"label": str(f.get("label", ""))[:40], "value": str(f.get("value", ""))[:300]}
                                     for f in fields[:12] if isinstance(f, dict)]
            seq, eid = D._event(c, turn_id, "decision", json.dumps(payload, ensure_ascii=False))
            c.execute("INSERT INTO decisions(id, turn_id, qid, event_seq, question, options, allow_text,"
                      " expires_at, status, created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                      (did, turn_id, qid, seq, question, json.dumps(opts, ensure_ascii=False),
                       1 if allow_text else 0, exp, "open", now))
            c.execute("UPDATE turns SET awaiting=1, rt_live_at=?, lease_until=CASE WHEN status='running' AND COALESCE(kind,'')<>'relay'"
                      " THEN " + D._lease_sql() + " ELSE lease_until END WHERE id=?", (now, now, turn_id))
            c.execute("UPDATE machines SET last_heartbeat_at=?, last_seen_at=? WHERE id=?",
                      (now, now, r["machine_id"]))
            c.commit()
            D.BUS.bump()
        finally:
            c.close()
    # 机器-facing：task_id 线缆键保留。
    return {"ok": True, "task_id": turn_id, "qid": qid, "decision_id": did, "seq": seq,
            "event_id": eid, "expires_at": exp and D._iso(exp),
            "hint": "用 dispatch_wait_message 长轮询等答案（kind=decision_answer）"}


def answer(turn_id, option_id=None, text=None, qid=None, actor="", wire="panel"):
    """用户答决策卡片：只能答一次（条件 UPDATE），重复同一答案幂等返回，不同答案 409；过期拒绝。

    wire=\"panel\"（面板 /decide）返回 turn_id/follow_up_turn_id；
    wire=\"machine\"（机器 /answer）保持 task_id/follow_up_task_id 线缆兼容。"""
    id_key = "turn_id" if wire == "panel" else "task_id"
    fu_key = "follow_up_turn_id" if wire == "panel" else "follow_up_task_id"
    option_id = (option_id or "").strip() or None
    text = (text or "").strip() or None
    if text and len(text) > 2000:
        raise ValueError("补充文字太长（上限 2000 字）")
    if not option_id and not text:
        raise ValueError("没选选项也没填内容")
    with D._LOCK:
        c = D._db()
        try:
            r = D._row(c, turn_id)
            if not r:
                raise LookupError("轮次不存在")
            _sync_legacy(c, turn_id)
            if qid:
                d = c.execute("SELECT * FROM decisions WHERE turn_id=? AND qid=?", (turn_id, str(qid))).fetchone()
            else:
                d = c.execute("SELECT * FROM decisions WHERE turn_id=? AND status='open'"
                              " ORDER BY created_at DESC LIMIT 1", (turn_id,)).fetchone()
                if not d:
                    d = c.execute("SELECT * FROM decisions WHERE turn_id=? ORDER BY created_at DESC"
                                  " LIMIT 1", (turn_id,)).fetchone()
            if not d:
                c.commit()
                raise ValueError("这个轮次没有等你选的决策")
            d = dict(d)
            now = D._now()
            if d["status"] == "open" and d["expires_at"] and now > d["expires_at"]:
                c.execute("UPDATE decisions SET status='expired' WHERE id=? AND status='open'", (d["id"],))
                D._event(c, turn_id, "decision_expired",
                         json.dumps({"qid": d["qid"], "reason": "过期未答"}, ensure_ascii=False))
                _recount_awaiting(c, turn_id)
                c.commit()
                raise D.Conflict("这个决策已过期，agent 已不再等待")
            if d["status"] == "answered":
                c.commit()
                if (d["answer_option"] or None) == option_id and (d["answer_text"] or None) == text:
                    return {"ok": True, id_key: turn_id, "qid": d["qid"], "option_id": option_id,
                            "label": d["answer_label"], "text": text, "already": True,
                            fu_key: d["follow_up_turn_id"]}
                raise D.Conflict("已经回答过了（选了「%s」），每张卡只能答一次" %
                                 (d["answer_label"] or d["answer_text"] or ""))
            if d["status"] != "open":
                c.commit()
                raise D.Conflict("这个决策已%s，不能再答" % {"expired": "过期", "closed": "关闭"}.get(d["status"], d["status"]))
            opts = json.loads(d["options"] or "[]")
            label = None
            detail = None
            if option_id:
                for o in opts:
                    if str(o.get("id")) == option_id:
                        label = str(o.get("label") or option_id)
                        detail = o.get("detail")
                        break
                else:
                    raise ValueError("选项不存在")
            if text and not d["allow_text"] and not option_id:
                raise ValueError("这张卡不接受自由输入，请点一个选项")
            if text and not d["allow_text"]:
                text = None
            c.execute("UPDATE decisions SET status='answered', answer_option=?, answer_label=?,"
                      " answer_text=?, answered_by=?, answered_at=? WHERE id=? AND status='open'",
                      (option_id, label, text, actor, now, d["id"]))
            if c.execute("SELECT changes()").fetchone()[0] != 1:
                c.commit()
                raise D.Conflict("已经被回答过了")
            siblings = [row[0] for row in c.execute(
                "SELECT DISTINCT turn_id FROM decisions WHERE qid=? AND status='open' AND id!=?",
                (d["qid"], d["id"])).fetchall()]
            c.execute("UPDATE decisions SET status='answered', answer_option=?, answer_label=?,"
                      " answer_text=?, answered_by=?, answered_at=? WHERE qid=? AND status='open' AND id!=?",
                      (option_id, label, text, actor, now, d["qid"], d["id"]))
            for _tid in siblings:
                _recount_awaiting(c, _tid)
            live = r["status"] == "running" and not r.get("cancel_requested") and (now - (r.get("rt_live_at") or 0) <= 35)
            follow = None
            if not live:
                if r["status"] in ("done", "failed", "queued"):
                    said = ("选了「%s」%s" % (label, ("（%s）" % detail) if option_id and detail else "")) if label else ""
                    if text:
                        said += ("，并补充：" if said else "回答：") + text
                    from . import turns as T
                    follow = T._new_turn(c, r, "【决策回答】你在轮次 %s（%s）里问用户「%s」，用户%s。请按这个选择继续，"
                                              "不要重复已经做完的部分。" % (turn_id, r["title"], d["question"], said),
                                         actor, display=(label or text or "已确认"), parent_keep=False)
                    c.execute("UPDATE decisions SET follow_up_turn_id=? WHERE id=?", (follow, d["id"]))
                elif r["status"] == "running":
                    c.execute("UPDATE turns SET taken_at=NULL, handoff_at=NULL, claimed_by=NULL WHERE id=?", (turn_id,))
            # decision_answer 事件体内的 follow_up_task_id 是机器线缆键，保留。
            D._event(c, turn_id, "decision_answer", json.dumps(
                {"qid": d["qid"], "option_id": option_id, "label": label, "text": text,
                 "by": actor, "mode": "in_session" if live else "follow_up",
                 "follow_up_task_id": follow}, ensure_ascii=False))
            _recount_awaiting(c, turn_id)
            c.commit()
            D.BUS.bump()
        finally:
            c.close()
    D._audit({"phase": "dispatch", "action": "decide-turn", "title": "分发：决策 %s 答 %s" % (turn_id, label or (text or "")[:40]),
              "params": {"turn_id": turn_id, "qid": d["qid"]}, "entry": actor, "result": "ok"})
    try:
        from . import web_daemon
        clicked = False
        if label:
            res = web_daemon.click_button(label, mid=r.get("machine_id"))
            clicked = bool(res.get("success") and res.get("clicked"))
        if follow and not clicked:
            prompt_to_send = (label or "") + (f"\n补充说明: {text}" if text else "")
            web_daemon.dispatch_chat_streaming(follow, r["machine_id"], prompt_to_send, r.get("thread_id") or r["id"])
    except Exception as _m_err:
        pass
    return {"ok": True, id_key: turn_id, "qid": d["qid"], "option_id": option_id, "label": label,
            "text": text, "mode": "in_session" if live else "follow_up", fu_key: follow}


def decide_turn(turn_id, option_id, actor="", qid=None):
    return answer(turn_id, option_id=option_id, qid=qid, actor=actor)