# -*- coding: utf-8 -*-
"""Dispatch 服务端核心模块聚合入口"""
from . import db
from . import bus
from . import files
from . import decisions
from . import turns
from . import admin
from . import threads
from . import routes
from . import live_gateway
from . import web_daemon

# 导出核心顶层 API 与常量
from .db import (
    DATA_DIR, DB_PATH, STATIC_DIR, PAGE_PATH, _LOCK, _db, _now, _iso, _hash_secret,
    _audit, _clip, _can_see, Conflict, TooMany, _json_out, _err, _row, _turn_row,
    _public_turn, _pub, _turn_summary, _ev_out, _event, _max_id, _lease_sql,
    LEASE_S, AGENT_LEASE_S, HEARTBEAT_S, MAX_PROMPT, MAX_CHUNK, MAX_TITLE, ENABLED
)
from .bus import BUS, _LP, _SSE, subscribe_deltas, get_active_deltas, _ACTIVE_DELTAS
from .files import save_file_direct, upload_init, upload_chunk, upload_complete, serve, list_for_turns
from .decisions import ask, answer, decide_turn
from .turns import (
    start_thread, list_turns, get_turn, get_events, claim_turn, _claim, claim_wait,
    heartbeat, append_output, append_note, agent_append, complete_turn, _complete,
    after_complete, cancel_turn, _force_cancel, after_cancel, retry_turn,
    _reap_rt, _reap, sweep, register_machine, list_machines, revoke_machine,
    machines_with_proto, docs_versions, doc_version, doc_header, _doc_dir,
    proto_block, protocol_doc, CAPS,
    handoff, release, _mark_taken, wait_message, _wait_pass, status,
    extend_public, fleet_clean_worker, _live, _new_turn, fleet_sync, fleet_audit,
    VERSION, PROTOCOL, TAKE_LEASE_S, HANDOFF_LEASE
)
from .admin import (
    list_threads, thread_action, machine_prefs, machine_order,
    machine_remove, machine_restore, overview, decorate_machines
)
from .threads import post_message, get_thread, stream_delta, _thread_of, _thread_tasks
from .routes import route, handle_rest, handle_mcp, page, sse, poll, drain_sse, reset_drain_sse

_ORPHAN_SWEEP_STARTED = False  # 防 init() 重复调用时起两个孤儿巡检线程


def init(g=None):
    """服务端初始化入口"""
    global _ORPHAN_SWEEP_STARTED
    if g:
        db.S.update(g)
    db._init_db()
    # 启动时异步巡检并自愈孤儿 running 轮次（非阻塞后台执行，确保端口秒级监听）
    def _bg_startup_reconcile():
        try:
            from . import web_daemon
            from . import db as D
            to_dispatch = []
            with db._LOCK:
                c = db._db()
                try:
                    running_turns = c.execute("SELECT id FROM turns WHERE status='running'").fetchall()
                    changed = False
                    for rt in running_turns:
                        if web_daemon.reconcile_orphaned_turn(c, rt["id"]):
                            changed = True
                    # 巡检最近 10 分钟内完成的轮次，自动对齐真实浏览器中延迟展开的完整内容
                    cutoff = D._now() - 600
                    recent_turns = c.execute(
                        "SELECT id FROM turns WHERE finished_at > ? ORDER BY finished_at DESC LIMIT 10",
                        (cutoff,)
                    ).fetchall()
                    for rt in recent_turns:
                        if web_daemon.reconcile_turn_content(c, rt["id"]):
                            changed = True
                    if changed:
                        c.commit()

                    # 自动恢复最近 1 小时内因服务重启遗留的未执行排队轮次
                    local_machines = web_daemon.LOCAL_DAEMON_MACHINES
                    placeholders = ",".join("?" for _ in local_machines)
                    unhandled = c.execute(f"""
                        SELECT id, machine_id, prompt, thread_id FROM turns
                        WHERE status='queued' AND machine_id IN ({placeholders}) AND created_at > ?
                        ORDER BY created_at ASC
                    """, (*local_machines, D._now() - 3600)).fetchall()
                    for u in unhandled:
                        if not web_daemon.is_turn_streaming(u["id"]):
                            to_dispatch.append(dict(u))
                finally:
                    c.close()

            for item in to_dispatch:
                web_daemon.dispatch_chat_streaming(item["id"], item["machine_id"], item["prompt"], item["thread_id"])

            # 预热机器健康与 Tailscale 状态，确保首屏毫秒级响应
            from . import turns
            turns.list_machines()
        except Exception:
            pass

    import threading
    threading.Thread(target=_bg_startup_reconcile, name="dispatch-startup-reconcile", daemon=True).start()
    # 常驻孤儿巡检：启动自愈只跑一次，重启/崩溃后产生的孤儿 running 与遗留 queued
    # 靠它每分钟自愈（2026-11-12 教训：18:10:58 重启杀死推流线程后两条轮次永久卡 running）。
    if not _ORPHAN_SWEEP_STARTED:
        _ORPHAN_SWEEP_STARTED = True

        def _bg_orphan_sweep():
            import time as _time
            from . import web_daemon as _md
            _md.logger.info("Orphan sweeper started (interval=%ss)", _md.ORPHAN_SWEEP_INTERVAL_S)
            _time.sleep(30)  # 让启动自愈先跑完
            while True:
                try:
                    _md.sweep_orphaned_turns()
                except Exception:
                    pass
                _time.sleep(_md.ORPHAN_SWEEP_INTERVAL_S)

        threading.Thread(target=_bg_orphan_sweep, name="dispatch-orphan-sweep", daemon=True).start()
    # 旧式磁盘信箱轮询 worker 与 trace 诊断已退役，通信全面由常驻 web_daemon 接管
    db.ENABLED["ok"] = True
    db.ENABLED["error"] = None
    return db.ENABLED


__all__ = [
    "db", "bus", "files", "decisions", "turns", "admin", "threads", "routes",
    "init", "route", "handle_rest", "handle_mcp", "page", "sse", "poll",
    "start_thread", "list_turns", "get_turn", "get_events", "claim_turn", "_claim", "claim_wait",
    "heartbeat", "append_output", "append_note", "agent_append", "complete_turn", "_complete",
    "after_complete", "cancel_turn", "_force_cancel", "after_cancel", "retry_turn",
    "_reap_rt", "_reap", "sweep", "register_machine", "list_machines", "revoke_machine",
    "machines_with_proto", "docs_versions", "doc_version", "doc_header", "_doc_dir",
    "proto_block", "protocol_doc", "CAPS",
    "handoff", "release", "_mark_taken", "wait_message", "_wait_pass", "status",
    "extend_public", "fleet_clean_worker", "fleet_sync", "fleet_audit", "_live", "_new_turn",
    "post_message", "get_thread", "stream_delta", "subscribe_deltas", "get_active_deltas", "_ACTIVE_DELTAS",
    "list_threads", "thread_action", "machine_prefs", "machine_order", "machine_remove",
    "machine_restore", "overview", "decorate_machines",
    "save_file_direct", "upload_init", "upload_chunk", "upload_complete", "serve", "list_for_turns",
    "ask", "answer", "decide_turn", "Conflict", "TooMany", "BUS", "_LOCK", "_db", "_now", "_iso", "_hash_secret",
    "_pub", "_turn_summary", "_ev_out", "_event", "_max_id", "_row", "_turn_row", "_public_turn",
    "LEASE_S", "AGENT_LEASE_S", "TAKE_LEASE_S", "HANDOFF_LEASE", "HEARTBEAT_S", "MAX_PROMPT", "MAX_CHUNK", "MAX_TITLE",
    "DATA_DIR", "DB_PATH", "STATIC_DIR", "PAGE_PATH", "VERSION", "PROTOCOL", "ENABLED"
]