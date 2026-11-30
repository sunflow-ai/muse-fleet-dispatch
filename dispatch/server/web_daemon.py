# -*- coding: utf-8 -*-
"""Client bridge to the local Web Auto Daemon (127.0.0.1:8920).

负责将 Dispatch 的发信请求直连至无头浏览器守护服务，
并捕获 real-time SSE delta 流推入 Dispatch 内存总线与数据库。

v2 gateway bridge (see docs/architecture.md):
- 路由走 routing.py 单一路由表 + 健康感知自动故障转移；不再持有硬编码
  路由 map (C10)。
- turns 发信带 client_msg_id (=turn_id, C14) 与 trace_id；显式处理
  `interrupted` 终结事件；流无终结结束时先查 turn-state 再结算（内容启
  发式只作回退）；读侧 60s 看门狗；click 超时 15s -> 45s (N1)。
"""
import json
import logging
import threading
import time
import urllib.error
import urllib.request
from typing import Optional, Tuple, Dict, Any, List

from . import routing

# controller-local daemon base (kept as a deprecated alias; routing.py owns the
# single routing table, v2 §2.5.1 / contract C10).
DAEMON_URL = routing.LOCAL_DAEMON_BASE
# Deprecated alias for the old per-machine primary map (no external
# importers remain; kept so old imports don't break).
DAEMON_URL_BY_MACHINE = dict(routing.PRIMARY_BASES)


def daemon_url(mid=None):
    """Daemon base URL serving `mid` (migrated machines live on InstaBox).

    v2: delegates to the health-aware router (failover selects between the
    Tailscale primary and the SSH-tunnel fallback; default is primary).
    """
    return routing.get_daemon_base(mid)


logger = logging.getLogger("dispatch.web_daemon")

from . import machines

# SSOT: 统一由 machines.json 声明式配置驱动，动态代理保证完全兼容 tuple/in 操作
class _LocalMachinesProxy(tuple):
    def __contains__(self, item):
        return machines.is_local_daemon(item)
    def __iter__(self):
        return iter(machines.get_local_daemon_machines())
    def __len__(self):
        return len(machines.get_local_daemon_machines())
    def __repr__(self):
        return repr(machines.get_local_daemon_machines())
    def __getitem__(self, index):
        return machines.get_local_daemon_machines()[index]

LOCAL_DAEMON_MACHINES = _LocalMachinesProxy()

# 强制直连 127.0.0.1，绕过外部 Clash / HTTP 代理，避免误被代理转发产生 502 Bad Gateway
_direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


POSITIVE_KEYWORDS = (
    "允许", "始终允许", "总是允许", "同意", "授权", "批准", "信任",
    "allow", "approve", "grant", "authorize", "accept", "permit", "yes",
)
NEGATIVE_KEYWORDS = (
    "拒绝", "禁止", "阻止", "不允许", "不批准", "取消",
    "deny", "reject", "decline", "block", "disallow", "cancel", "no", "dont allow", "don't allow",
)


def maybe_register_decision_card(turn_id: str, mid: str, buttons: List[str], approval_question: str = "") -> bool:
    """若检测到页面存在待决交互卡片（权限审批、站点访问或多选确认），且尚未登记有效卡片，立即注册决策卡"""
    if not buttons:
        return False
    IGNORE_WIDGET_BUTTONS = (
        "copy response", "reply", "react", "打开浏览器", "打开预览", "查看详情",
        "查看预定任务", "展开", "折叠", "运行中", "open browser", "open preview",
    )
    clean_buttons = [b.strip() for b in buttons if b.strip().lower() not in IGNORE_WIDGET_BUTTONS]
    if not clean_buttons:
        return False

    has_pos = any(any(kw in b.lower() for kw in POSITIVE_KEYWORDS) for b in clean_buttons)
    has_neg = any(any(kw in b.lower() for kw in NEGATIVE_KEYWORDS) for b in clean_buttons)
    # 单个按钮且无明确授权/拒绝关键词（如「做一个公网静态版给我链接」或「打开预览」），
    # 属于纯气泡建议或页面控件，绝不应误判为阻塞式权限决策卡
    if not (has_pos or has_neg or (approval_question and len(clean_buttons) >= 2)):
        return False

    from . import db as D
    with D._LOCK:
        c_db = D._db()
        try:
            # 1. 该轮次已存在开着的决策卡，不要重复开
            has_open = c_db.execute(
                "SELECT 1 FROM decisions WHERE turn_id=? AND status='open' LIMIT 1",
                (turn_id,)
            ).fetchone()
            if has_open:
                return False

            # 2. 检查是否已有相同选项的决策卡（无论 status 是 answered 还是 closed），避免死灰复燃
            existing = c_db.execute(
                "SELECT options, question FROM decisions WHERE turn_id=?",
                (turn_id,)
            ).fetchall()
            clean_btn_set = set(clean_buttons)
            for ex in existing:
                try:
                    ex_opts = json.loads(ex["options"]) if ex["options"] else []
                    ex_labels = {o.get("label", "").strip() for o in ex_opts if isinstance(o, dict)}
                    if ex_labels == clean_btn_set:
                        return False
                except Exception:
                    pass
        finally:
            c_db.close()

    try:
        from . import decisions as DEC
        opts = [{"id": f"opt_{i}", "label": btn} for i, btn in enumerate(clean_buttons[:6])]
        q_text = (approval_question or "").strip()
        if not q_text:
            is_en = all(b.isascii() for b in clean_buttons)
            if has_pos or has_neg:
                q_text = "Permission requested, please select:" if is_en else "请求人工权限确认，请选择："
            else:
                q_text = "Action options proposed, please choose:" if is_en else "提出了交互操作选项，请选择："
        elif not (q_text.endswith("？") or q_text.endswith("?") or q_text.endswith("：") or q_text.endswith(":")):
            q_text += ":" if q_text.isascii() else "："
        DEC.ask(
            turn_id=turn_id,
            machine_id=mid,
            question=q_text,
            options=opts,
            allow_text=True,
            role="system",
            source="Browser",
        )
        logger.info("Auto-registered permission decision card for turn %s with %d options: %s (question: %s)", turn_id, len(opts), clean_buttons, q_text)
        return True
    except Exception as _e:
        logger.warning("Failed to auto-register decision card for turn %s: %s", turn_id, _e)
        return False


def _urlopen(req, timeout=None):
    """直接直连本机 Daemon，绕过系统代理；若被测试框架 mock 则走测试 mock"""
    if hasattr(urllib.request.urlopen, "return_value") or hasattr(urllib.request.urlopen, "side_effect"):
        return urllib.request.urlopen(req, timeout=timeout)
    if not req.has_header("Authorization"):
        for k, v in routing.daemon_headers().items():
            req.add_header(k, v)
    return _direct_opener.open(req, timeout=timeout)


def get_daemon_status(mid: Optional[str] = None) -> Dict[str, Any]:
    """获取指定账号常驻浏览器的运行态与登录信息"""
    base = daemon_url(mid)
    try:
        url = f"{base}/api/status" + (f"?machine_id={mid}" if mid else "")
        req = urllib.request.Request(url)
        with _urlopen(req, timeout=routing.STATUS_TIMEOUT_TURNS) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        routing.record_request(mid, base, True)
        return data
    except Exception as e:
        routing.record_request(mid, base, False)
        logger.debug(f"Daemon status check failed for {mid}: {e}")
        # 面板审计 F14：传输失败时 busy 必须为 True，与 daemon 自身 /api/status
        # 异常分支的契约一致（"拿不准就当忙，避免下游误杀轮次"）。
        return {"success": False, "error": str(e), "logged_in": False, "busy": True}


_LAST_SCREENSHOT_CACHE: Dict[str, Tuple[bytes, str, float]] = {}
_SCREENSHOT_REFRESHING: set = set()
_SCREENSHOT_LOCK = threading.Lock()


def _async_refresh_screenshot(mid: Optional[str]):
    target_key = mid or machines.get_default_machine()
    with _SCREENSHOT_LOCK:
        if target_key in _SCREENSHOT_REFRESHING:
            return
        _SCREENSHOT_REFRESHING.add(target_key)

    def _worker():
        try:
            base = daemon_url(mid)
            params = f"?machine_id={mid}" if mid else ""
            if not machines.is_local_daemon(mid):
                params += ("&" if params else "?") + "scale=0.6&quality=40&fmt=webp"
            url = f"{base}/api/screenshot{params}"
            req = urllib.request.Request(url)
            with _urlopen(req, timeout=SCREENSHOT_TIMEOUT) as resp:
                data = resp.read()
                ctype = resp.headers.get("Content-Type", "image/jpeg")
                if data:
                    _LAST_SCREENSHOT_CACHE[target_key] = (data, ctype, time.time())
                routing.record_request(mid, base, True)
        except Exception as e:
            routing.record_request(mid, base, False)
            logger.debug(f"Async screenshot refresh failed for {mid}: {e}")
        finally:
            with _SCREENSHOT_LOCK:
                _SCREENSHOT_REFRESHING.discard(target_key)

    t = threading.Thread(target=_worker, name=f"snap-refresh-{target_key}", daemon=True)
    t.start()


def get_screenshot_bytes(mid: Optional[str] = None) -> Tuple[Optional[bytes], Optional[str]]:
    """获取指定账号无头浏览器的真实视口图像（供画中画使用），带容灾内存快照兜底与低延迟缓存"""
    target_key = mid or machines.get_default_machine()
    now = time.time()

    # 若缓存存在
    if target_key in _LAST_SCREENSHOT_CACHE:
        entry = _LAST_SCREENSHOT_CACHE[target_key]
        cached_data, cached_ctype = entry[0], entry[1]
        cached_time = entry[2] if len(entry) > 2 else 0.0
        age = now - cached_time
        # 远端机器由于 WAN 延迟较大（2~4s），只要有缓存即异步后台刷新，立即返回现有帧（毫秒瞬开）
        if not machines.is_local_daemon(mid):
            if age >= 1.5:
                _async_refresh_screenshot(mid)
            return cached_data, cached_ctype
        elif age < 1.5:
            return cached_data, cached_ctype

    base = daemon_url(mid)
    try:
        params = f"?machine_id={mid}" if mid else ""
        if not machines.is_local_daemon(mid):
            params += ("&" if params else "?") + "scale=0.6&quality=40&fmt=webp"
        url = f"{base}/api/screenshot{params}"
        req = urllib.request.Request(url)
        with _urlopen(req, timeout=5) as resp:
            data = resp.read()
            ctype = resp.headers.get("Content-Type", "image/jpeg")
            if data:
                _LAST_SCREENSHOT_CACHE[target_key] = (data, ctype, now)
            routing.record_request(mid, base, True)
            return data, ctype
    except Exception as e:
        routing.record_request(mid, base, False)
        logger.debug(f"Failed to fetch screenshot from daemon ({mid}): {e}")
        if target_key in _LAST_SCREENSHOT_CACHE:
            entry = _LAST_SCREENSHOT_CACHE[target_key]
            return entry[0], entry[1]
        return None, None


def click_button(text: str, mid: Optional[str] = None) -> Dict[str, Any]:
    """拟人点击页面上的按钮

    v2 (§2.2.2, N1): 超时 15s -> 45s。旧 15s 会在 daemon 预算内 (排队 18s
    + 等锁 5s + 点击 + 校验 10s) 先超时，调用方报失败而点击实际落地。
    点击绝不重试（重试可能造成二次点击）。
    """
    base = daemon_url(mid)
    trace_id = routing.new_trace_id()
    try:
        req = urllib.request.Request(
            f"{base}/api/click",
            data=json.dumps({"text": text, "machine_id": mid or machines.get_default_machine()}).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Trace-Id": trace_id},
        )
        with _urlopen(req, timeout=routing.CLICK_TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        routing.record_request(mid, base, True)
        return data
    except Exception as e:
        routing.record_request(mid, base, False)
        logger.error(f"Click failed: {e}")
        return {"success": False, "error": str(e)}


def get_messages(mid: Optional[str] = None, limit: int = 25) -> List[Dict[str, Any]]:
    """获取指定账号无头浏览器中的最新消息列表"""
    base = daemon_url(mid)
    try:
        url = f"{base}/api/messages?limit={limit}" + (f"&machine_id={mid}" if mid else "")
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        with _urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        routing.record_request(mid, base, True)
        return data.get("messages", [])
    except Exception as e:
        routing.record_request(mid, base, False)
        logger.warning(f"Failed to fetch messages from daemon for {mid}: {e}")
        return []


def is_turn_streaming(turn_id: str) -> bool:
    """检查指定轮次当前是否在常驻推流线程中活动"""
    return any(th.name == f"daemon-chat-{turn_id}" for th in threading.enumerate())


def cancel_daemon_stream(mid: str) -> bool:
    """向本地 Daemon 发送取消请求，强行打断正在执行的流式任务"""
    target = mid or machines.get_default_machine()
    base = daemon_url(mid)
    try:
        req = urllib.request.Request(
            f"{base}/api/cancel",
            data=json.dumps({"machine_id": target}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with _urlopen(req, timeout=routing.INTERRUPT_TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        routing.record_request(mid, base, True)
        return bool(data.get("cancelled"))
    except Exception as e:
        routing.record_request(mid, base, False)
        logger.debug(f"Failed to cancel daemon stream for {target}: {e}")
        return False


def _trigger_next_queued_turn(mid: str):
    """当一轮完成或失败后，若该机器存在处于 queued 的轮次，立即启动下一轮推流"""
    from . import instabox_fleet
    cooling, _, _ = instabox_fleet.is_machine_cooling(mid)
    if cooling:
        logger.info("Machine %s is cooling down; skipping next queued turn trigger", mid)
        return

    from . import db as D
    with D._LOCK:
        c = D._db()
        try:
            has_running = c.execute(
                "SELECT id FROM turns WHERE machine_id=? AND status='running' LIMIT 1",
                (mid,)
            ).fetchone()
            if has_running:
                return
            nxt = c.execute(
                "SELECT id, prompt, thread_id FROM turns WHERE machine_id=? AND status='queued' ORDER BY created_at ASC LIMIT 1",
                (mid,)
            ).fetchone()
            if not nxt:
                return
            nxt_id = nxt["id"]
            nxt_prompt = nxt["prompt"]
            nxt_th = nxt["thread_id"]
        finally:
            c.close()
    if nxt_id and not is_turn_streaming(nxt_id):
        logger.info(f"Triggering next queued turn {nxt_id} for {mid}")
        dispatch_chat_streaming(nxt_id, mid, nxt_prompt, nxt_th)


def reconcile_machine_on_reconnect(mid: str) -> Dict[str, Any]:
    """边缘节点恢复联机或冷却结束时的握手对账协议。
    1. 扫描并自愈该机器处于 running 态的孤儿轮次；
    2. 若未处于冷却中，自动按 FIFO 触发最早的 queued 任务；
    3. 返回对账结果元数据。
    """
    from . import instabox_fleet
    from . import db as D

    cooling, rem_sec, until_str = instabox_fleet.is_machine_cooling(mid)

    reconciled_count = 0
    with D._LOCK:
        c = D._db()
        try:
            running_rows = c.execute(
                "SELECT id FROM turns WHERE machine_id=? AND status='running'",
                (mid,)
            ).fetchall()
            for r in running_rows:
                tid = r["id"]
                if not is_turn_streaming(tid):
                    if reconcile_orphaned_turn(c, tid):
                        reconciled_count += 1
            if reconciled_count > 0:
                c.commit()
        finally:
            c.close()

    next_triggered = False
    if not cooling:
        with D._LOCK:
            c = D._db()
            try:
                has_running = c.execute(
                    "SELECT id FROM turns WHERE machine_id=? AND status='running' LIMIT 1",
                    (mid,)
                ).fetchone()
                nxt = None
                if not has_running:
                    nxt = c.execute(
                        "SELECT id, prompt, thread_id FROM turns WHERE machine_id=? AND status='queued' ORDER BY created_at ASC LIMIT 1",
                        (mid,)
                    ).fetchone()
            finally:
                c.close()

        if nxt and not is_turn_streaming(nxt["id"]):
            next_triggered = True
            logger.info("Reconnect handshake: triggering next queued turn %s for %s", nxt["id"], mid)
            dispatch_chat_streaming(nxt["id"], mid, nxt["prompt"], nxt["thread_id"])

    return {
        "success": True,
        "machine_id": mid,
        "reconciled_turns": reconciled_count,
        "cooling": bool(cooling),
        "cooling_remaining_seconds": rem_sec,
        "cooling_until": until_str,
        "next_triggered": next_triggered,
    }


def _prompt_matches(prompt: str, u_text: str) -> bool:
    """严格判定用户提示词与浏览器消息是否属于同一发起。
    杜绝短消息（如“好”、“确认”）由于任意子串包含错配到长提示词。"""
    p = (prompt or "").replace("你：", "").strip()
    u = (u_text or "").replace("你：", "").strip()
    if not p or not u:
        return False
    # 1. 规范化后完全相同
    if p == u:
        return True
    # 2. 浏览器消息包含完整的 prompt 前缀（例如末尾带 emoji、标点或空格）
    if u.startswith(p):
        return True
    # 3. prompt 包含浏览器消息前缀（例如 prompt 在排队期间追加了内容，或被截断）：
    # 要求匹配部分至少 20 字符，或占原 prompt 80% 以上，防止单字/短词误命中
    if p.startswith(u) and (len(u) >= 20 or len(u) >= len(p) * 0.8):
        return True
    return False


def reconcile_orphaned_turn(c, turn_id: str) -> bool:
    """自愈孤儿轮次：当轮次处于 running 但没有任何后台推流线程存在时，
    自动从真实浏览器视口抽取最新消息回填 events 并标记终态，杜绝面板假死不回显。"""
    if is_turn_streaming(turn_id):
        return False

    from . import db as D
    from . import bus as B

    r = D._row(c, turn_id)
    if not r:
        return False
    r = dict(r)
    if r.get("status") != "running":
        return False

    mid = r.get("machine_id") or machines.get_default_machine()
    prompt = (r.get("prompt") or "").strip()
    last_active = r.get("rt_live_at") or r.get("started_at") or r.get("created_at") or 0
    now = D._now()
    age = now - last_active

    msgs = get_messages(mid, limit=25)
    matched_asst = None
    if msgs and prompt:
        for i, m in enumerate(msgs):
            if m.get("role") == "user":
                u_text = m.get("text") or ""
                if _prompt_matches(prompt, u_text):
                    # 找到了该提示词对应的用户消息，检查其后的助手回复（跳过多重连续用户消息）
                    for next_m in msgs[i + 1:]:
                        if next_m.get("role") == "assistant" and next_m.get("text"):
                            matched_asst = next_m
                            break
                    if matched_asst:
                        break

    if matched_asst:
        full_text = matched_asst.get("text", "")
        buttons = matched_asst.get("buttons") or []
        summary = full_text[:D.MAX_TITLE] if full_text else None
        c.execute(
            "UPDATE turns SET status='done', error=NULL, finished_at=?, lease_until=NULL, result_summary=? WHERE id=?",
            (now, summary, turn_id),
        )
        has_out = c.execute("SELECT 1 FROM events WHERE turn_id=? AND kind IN ('output', 'assistant') LIMIT 1", (turn_id,)).fetchone()
        if not has_out and full_text:
            D._event(c, turn_id, "output", full_text)
        c.commit()
        logger.info(f"Reconciled orphaned turn {turn_id} with browser assistant reply ({len(full_text)} chars)")

        if buttons:
            maybe_register_decision_card(turn_id, mid, buttons, "")
        return True

    # 仅当确认 daemon 在线（success=True）、确实空闲（busy=False）且已至少 120 秒没有任何推流活动时，才标记中断
    if age > 120:
        st = get_daemon_status(mid)
        if st.get("success") and not st.get("busy"):
            c.execute(
                "UPDATE turns SET status='failed', error=?, finished_at=? WHERE id=? AND status='running'",
                ("服务重启或流式通信中断", now, turn_id),
            )
            has_err = c.execute("SELECT 1 FROM events WHERE turn_id=? AND kind='error' LIMIT 1", (turn_id,)).fetchone()
            if not has_err:
                D._event(c, turn_id, "error", "服务重启或流式通信中断")
            c.commit()
            logger.info(f"Marked orphaned turn {turn_id} as failed (daemon idle, age={age:.1f}s)")
            return True

    return False


ORPHAN_SWEEP_INTERVAL_S = 60      # 孤儿巡检周期
ORPHAN_SWEEP_BATCH = 10           # 每轮最多处理条数
STRANDED_QUEUED_AGE_S = 60        # queued 超过 60 秒仍无推流线程即判定为遗留（避开建单瞬间竞态）


def sweep_orphaned_turns():
    """周期巡检（常驻线程每分钟调一次），补启动自愈只跑一次的缺：
    1) running 但无推流线程 → reconcile（先匹配浏览器回复，匹配不到且 daemon 空闲超 120 秒则标 failed）；
    2) queued 超过 60 秒仍无推流线程的 daemon 机器轮次 → 重新 dispatch（兜底崩溃/重试遗留）。
    返回 (reconciled, redispatched)。单条异常隔离，不中断整轮。"""
    from . import db as D
    from . import bus as B

    now = D._now()
    with D._LOCK:
        c = D._db()
        try:
            running_ids = [r["id"] for r in c.execute(
                "SELECT id FROM turns WHERE status='running' ORDER BY created_at ASC LIMIT ?",
                (ORPHAN_SWEEP_BATCH,)).fetchall()]
            placeholders = ",".join("?" for _ in LOCAL_DAEMON_MACHINES)
            queued_rows = c.execute(
                f"""SELECT id, machine_id, prompt, thread_id FROM turns
                    WHERE status='queued' AND machine_id IN ({placeholders}) AND created_at < ?
                    ORDER BY created_at ASC LIMIT ?""",
                (*LOCAL_DAEMON_MACHINES, now - STRANDED_QUEUED_AGE_S, ORPHAN_SWEEP_BATCH)).fetchall()
            queued = [dict(r) for r in queued_rows]
        finally:
            c.close()

    reconciled = 0
    for tid in running_ids:
        if is_turn_streaming(tid):
            continue
        try:
            with D._LOCK:
                c = D._db()
                try:
                    if reconcile_orphaned_turn(c, tid):
                        reconciled += 1
                        c.commit()
                finally:
                    c.close()
        except Exception as err:
            logger.warning("Orphan sweep reconcile failed for %s: %s", tid, err)

    redispatched = 0
    for q in queued:
        if is_turn_streaming(q["id"]):
            continue
        from . import instabox_fleet
        cooling, _, _ = instabox_fleet.is_machine_cooling(q["machine_id"])
        if cooling:
            continue
        try:
            dispatch_chat_streaming(q["id"], q["machine_id"], q["prompt"], q["thread_id"])
            redispatched += 1
        except Exception as err:
            logger.warning("Orphan sweep redispatch failed for %s: %s", q["id"], err)

    if reconciled or redispatched:
        logger.info("Orphan sweep: reconciled=%d redispatched=%d", reconciled, redispatched)
        B.BUS.bump()
    return reconciled, redispatched


_LAST_RECONCILE_TIME: Dict[str, float] = {}


def reconcile_turn_content(c, turn_id: str) -> bool:
    """对齐轮次最新内容：若浏览器中助手消息在工具执行完毕后追加/扩展了更长更完整的最终报告，
    自动将更完整的内容增量回填至 events 表并更新 result_summary，彻底杜绝面板停留于早期过渡句。"""
    if is_turn_streaming(turn_id):
        return False
    from . import db as D
    from . import bus as B

    now = D._now()
    if (now - _LAST_RECONCILE_TIME.get(turn_id, 0.0)) < 2.5:
        return False
    _LAST_RECONCILE_TIME[turn_id] = now

    r = D._row(c, turn_id)
    if not r:
        return False
    r = dict(r)

    # 硬防线：已完成/已取消且结束超过 600 秒的轮次属于不可篡改的历史事实，严禁反向被浏览器覆盖
    if r.get("status") in ("done", "cancelled"):
        fin = r.get("finished_at") or 0
        if fin and (now - fin) > 600:
            return False

    mid = r.get("machine_id") or machines.get_default_machine()
    prompt = (r.get("prompt") or "").strip()
    if not prompt:
        return False

    msgs = get_messages(mid, limit=25)
    if not msgs:
        return False

    user_idx = -1
    # 从最新的消息往回严格匹配，确保匹配到对应的同一轮对话，绝不错配历史同名/简短消息
    for i in range(len(msgs) - 1, -1, -1):
        m = msgs[i]
        if m.get("role") == "user":
            u_text = m.get("text") or ""
            if _prompt_matches(prompt, u_text):
                user_idx = i
                break

    if user_idx < 0:
        return False

    asst_chunks = []
    buttons = []
    for next_m in msgs[user_idx + 1:]:
        if next_m.get("role") == "assistant":
            t = (next_m.get("text") or "").strip()
            if t and not (t.startswith("浏览器已") and len(t) < 50):
                asst_chunks.append(t)
            for b in next_m.get("buttons") or []:
                if b not in buttons:
                    buttons.append(b)
        elif next_m.get("role") == "user":
            if asst_chunks:
                break

    browser_text = "\n\n".join(asst_chunks).strip()
    if not browser_text:
        return False

    q = ""
    lines = [l.strip() for l in browser_text.splitlines() if l.strip()]
    if lines:
        q = lines[-1]
        if len(q) > 100:
            q = q[:100] + "..."

    out_row = c.execute(
        "SELECT id, text, kind FROM events WHERE turn_id=? AND kind IN ('output', 'assistant') ORDER BY seq DESC LIMIT 1",
        (turn_id,)
    ).fetchone()

    db_text = (out_row["text"] if out_row else "").strip()
    had_error = bool(r.get("error"))
    has_streaming_cruft = bool("浏览器已" in db_text or db_text.endswith("...") or db_text.endswith("…"))
    is_continuation = bool(
        len(browser_text) > len(db_text) + 20 and
        (not db_text or browser_text.startswith(db_text[:min(50, len(db_text))]))
    )
    should_update = (
        not out_row
        or had_error
        or has_streaming_cruft
        or is_continuation
    )
    if should_update:
        if out_row:
            c.execute("UPDATE events SET text=?, kind='output' WHERE id=?", (browser_text, out_row["id"]))
        else:
            D._event(c, turn_id, "output", browser_text)
        summary = browser_text[:D.MAX_TITLE]
        c.execute("DELETE FROM events WHERE turn_id=? AND kind='error'", (turn_id,))
        c.execute(
            "UPDATE turns SET status='done', error=NULL, finished_at=COALESCE(finished_at, ?), result_summary=? WHERE id=?",
            (now, summary, turn_id)
        )
        c.commit()
        B.BUS.bump()
        logger.info(
            f"Synced late content expansion for turn {turn_id} on {mid}: {len(db_text)} -> {len(browser_text)} chars"
        )
        return True

    return False


def _async_reconcile(turn_id: str, delay: float = 3.5):
    """异步延迟从浏览器 DOM 对齐轮次消息，用于流式中断或服务重启后的自愈"""
    def _rec():
        time.sleep(delay)
        from . import db as D
        from . import bus as B
        try:
            with D._LOCK:
                c = D._db()
                reconcile_turn_content(c, turn_id)
                c.commit()
            B.BUS.bump()
        except Exception as err:
            logger.debug(f"Async reconcile failed for {turn_id}: {err}")

    t = threading.Thread(target=_rec, name=f"reconcile-{turn_id}", daemon=True)
    t.start()


def _settle_terminated_stream(turn_id: str, mid: str, full_text: str, err_msg: str):
    """面板审计 F1：流异常结束（连接失败 / 流中断未收到 done）时的统一结算。

    旧行为：本地 daemon 机器一律标 done，零产出也不写错误，任务静默丢失
    （实证 trn_c5d09129ba4f：hark 提问零回复却显示 done，且无法重试）。
    新行为按产出区分：
    - 已收到 delta 内容：落盘为 output 事件，标 done（用户打断 / 发新消息导致
      的自然结束仍走这条路，行为不变）；
    - 零产出：标 failed + 写 error 事件（可重试）；随后 _async_reconcile 仍会
      尝试从 DOM 找回迟到回复，找到则翻正为 done。
    - 用户已取消（cancel_requested）：结算为 cancelled + system 事件（先例：
      turns._complete；retry_turn 允许重试 cancelled）；有已收到的 delta 内容
      时先落盘（与 done 分支同款，清掉 _ACTIVE_DELTAS 条目），且不走
      _async_reconcile——reconcile_turn_content 无状态守卫，DOM 有更长回复时
      会把 cancelled 翻回 done。
    已被平滑结算为 done 的轮次不回写。结算后触发同机排队下一轮（F16）。
    """
    from . import db as D
    from . import bus as B
    from . import threads as TH

    cancelled = False
    with D._LOCK:
        c = D._db()
        try:
            cur_row = D._row(c, turn_id)
            if cur_row and cur_row["status"] == "done":
                logger.info("Turn %s is already settled as done, ignoring terminated-stream settle",
                            turn_id)
                return
            if cur_row and cur_row["cancel_requested"]:
                # 面板审计 D1（v2 修复）：用户主动取消的轮次不能直接 return——
                # v1 的守卫会让它卡在 running，数分钟后被孤儿巡检误标 failed
                # （文案还是"服务重启或流式通信中断"）。此处结算为 cancelled，
                # 先例：turns._complete 对 cancel_requested 的 running 轮次同样
                # 标 cancelled；retry_turn 允许重试 cancelled，语义闭合。
                if full_text:
                    # 有已收到的 delta 内容先落盘（与 done 分支同款），清掉
                    # _ACTIVE_DELTAS 里悬着的条目；随后的 UPDATE 再把状态
                    # 覆盖为 cancelled。
                    TH.stream_delta(turn_id, mid, "", done=True, full_text=full_text)
                c.execute(
                    "UPDATE turns SET status='cancelled', finished_at=?, lease_until=NULL, result_summary=? WHERE id=?",
                    (D._now(), full_text[:D.MAX_TITLE] if full_text else None, turn_id),
                )
                D._event(c, turn_id, "system", "已取消：已按你的取消请求停止")
                cancelled = True
            elif full_text:
                TH.stream_delta(turn_id, mid, "", done=True, full_text=full_text)
                c.execute(
                    "UPDATE turns SET status='done', finished_at=?, result_summary=? WHERE id=?",
                    (D._now(), full_text[:D.MAX_TITLE], turn_id),
                )
            else:
                c.execute(
                    "UPDATE turns SET status='failed', error=?, finished_at=? WHERE id=?",
                    (err_msg, D._now(), turn_id),
                )
                D._event(c, turn_id, "error", err_msg)
            c.commit()
        finally:
            c.close()
    B.BUS.bump()
    if not cancelled:
        # 取消的轮次不走 _async_reconcile：reconcile_turn_content 无状态守卫，
        # DOM 有更长回复时会把 cancelled 翻回 done（见 D1 修复说明）。
        _async_reconcile(turn_id, delay=1.5)
    _trigger_next_queued_turn(mid)


def _settle_output_text(turn_id: str, mid: str, text: str):
    """把权威最终文本落盘为轮次的 output 事件。

    TH.stream_delta(done=True) 的合并规则是 `"".join(chunks) or full_text`：
    只要内存里还有已流式收到的 delta，传进去的 full_text 就会被静默丢弃。
    turn-state 的文本是权威答案（daemon 的 DOM 裁决，可能比 gateway 收到
    的更长），必须先清掉 bus 里的累积器，full_text 才会真正生效。
    调用点都是流已结束之后，不会再有新 delta 到达，清累积器是安全的。
    （threads.py 是 lane B 的禁区，改不动合并规则，只能在调用侧清。）
    """
    from . import bus as B
    from . import threads as TH

    with B._ACTIVE_DELTAS_LOCK:
        B._ACTIVE_DELTAS.pop(turn_id, None)
    TH.stream_delta(turn_id, mid, "", done=True, full_text=text)


def _settle_interrupted_stream(turn_id: str, mid: str, full_text: str):
    """v2 §2.3.3：daemon 明确发了 `interrupted` 终结事件（显式打断）。

    turns 表没有 'interrupted' 状态，映射到现有的可重试终态 'cancelled'
    （"未完成即停"，与用户取消同义），部分回复照常落盘为 output 事件，
    并写一条 system 事件让面板显示"已打断"而不是静默停住。
    不走 _async_reconcile：reconcile 无状态守卫，会把 cancelled 翻回 done
    （与 _settle_terminated_stream 的 cancelled 分支同理，见 D1）。
    """
    from . import db as D
    from . import bus as B

    with D._LOCK:
        c = D._db()
        try:
            cur_row = D._row(c, turn_id)
            if cur_row and cur_row["status"] == "done":
                logger.info("Turn %s is already settled as done, ignoring interrupted settle",
                            turn_id)
                return
            if full_text:
                _settle_output_text(turn_id, mid, full_text)
            c.execute(
                "UPDATE turns SET status='cancelled', finished_at=?, lease_until=NULL, result_summary=? WHERE id=?",
                (D._now(), full_text[:D.MAX_TITLE] if full_text else None, turn_id),
            )
            note = "已打断：生成被打断" + ("，已保留部分回复" if full_text else "")
            D._event(c, turn_id, "system", note)
            c.commit()
        finally:
            c.close()
    B.BUS.bump()
    logger.info("Turn %s settled as interrupted (cancelled)%s",
                turn_id, f" with {len(full_text)} chars kept" if full_text else "")
    _trigger_next_queued_turn(mid)


def _settle_via_turn_state(turn_id: str, mid: str, full_text: str) -> bool:
    """v2 §2.3.3：流无终结结束时，先问 daemon 的 turn-state 再结算。

    turn-state 是权威答案（它就是 DOM 裁决，不用再猜内容）：
    - done -> 按 turn-state 的文本结算 done（避开 F5 的陈旧 full_text 陷阱）；
    - error -> 有文本则 done（与流内 error 分支一致），否则 failed；
    - interrupted -> 走 _settle_interrupted_stream；
    - active (queued/typing/streaming) 或查不到 (pre-A1 404 /  daemon 不可达)
      -> 返回 False，调用方回退到原有的内容启发式结算。
    """
    from . import db as D
    from . import bus as B

    trace_id = routing.trace_id_for_turn(turn_id)
    status, data = routing.get_turn_state(mid, turn_id, trace_id=trace_id)
    if status != 200 or not isinstance(data, dict):
        return False
    state = data.get("state")
    text = data.get("text") or full_text
    if state == "interrupted":
        _settle_interrupted_stream(turn_id, mid, text)
        return True
    if state == "done":
        with D._LOCK:
            c = D._db()
            try:
                cur_row = D._row(c, turn_id)
                if cur_row and cur_row["status"] == "done":
                    return True
                _settle_output_text(turn_id, mid, text)
                c.execute(
                    "UPDATE turns SET status='done', finished_at=?, result_summary=? WHERE id=?",
                    (D._now(), text[:D.MAX_TITLE] if text else None, turn_id),
                )
                c.commit()
            finally:
                c.close()
        B.BUS.bump()
        logger.info("Turn %s settled as done via turn-state", turn_id)
        _trigger_next_queued_turn(mid)
        return True
    if state == "error":
        err = data.get("error") or {}
        err_msg = err.get("message") or err.get("code") or "turn failed"
        with D._LOCK:
            c = D._db()
            try:
                cur_row = D._row(c, turn_id)
                if cur_row and cur_row["status"] == "done":
                    return True
                if text:
                    _settle_output_text(turn_id, mid, text)
                    c.execute(
                        "UPDATE turns SET status='done', finished_at=?, result_summary=? WHERE id=?",
                        (D._now(), text[:D.MAX_TITLE], turn_id),
                    )
                else:
                    c.execute(
                        "UPDATE turns SET status='failed', error=?, finished_at=? WHERE id=?",
                        (err_msg, D._now(), turn_id),
                    )
                    D._event(c, turn_id, "error", err_msg)
                c.commit()
            finally:
                c.close()
        B.BUS.bump()
        logger.info("Turn %s settled as error via turn-state: %s", turn_id, err_msg)
        _async_reconcile(turn_id, delay=3.5)
        _trigger_next_queued_turn(mid)
        return True
    return False  # active: leave it to the content-heuristic fallback


def dispatch_chat_streaming(turn_id: str, mid: str, text: str, thread_id: str):
    """异步向常驻 Daemon 发送消息，捕获 SSE 增量并透传至 Dispatch 总线。"""
    if is_turn_streaming(turn_id):
        logger.info("Turn %s is already streaming, ignoring duplicate dispatch", turn_id)
        return

    from . import instabox_fleet
    cooling, rem_sec, until_str = instabox_fleet.is_machine_cooling(mid)
    if cooling:
        logger.info(
            "Machine %s is cooling down (remaining %ss, until %s). Turn %s held in queue.",
            mid, rem_sec, until_str, turn_id
        )
        from . import db as D
        with D._LOCK:
            c = D._db()
            try:
                c.execute(
                    "UPDATE turns SET status='queued', cooldown_until=? WHERE id=?",
                    (until_str, turn_id)
                )
                c.commit()
            finally:
                c.close()
        return

    def _run():
        from . import db as D
        from . import bus as B
        from . import threads as TH

        # v2 (C14/§2.6): turns 发信带 client_msg_id (=turn_id) 与 trace_id
        # （同轮重试建新轮次、故新 key；重试即新发送，语义正确）。
        trace_id = routing.trace_id_for_turn(turn_id)
        chat_payload = json.dumps({
            "text": text, "machine_id": mid, "interrupt": True,
            "client_msg_id": turn_id, "trace_id": trace_id,
        }).encode("utf-8")
        full_text = ""
        buttons = []
        approval_question = ""
        try:
            now = D._now()
            with D._LOCK:
                c = D._db()
                other_running = c.execute(
                    "SELECT id FROM turns WHERE machine_id=? AND status='running' AND id != ?",
                    (mid, turn_id)
                ).fetchall()
                for old in other_running:
                    # 新消息到达：前序轮次自动平滑结算为 done，绝不堆叠排队
                    c.execute(
                        "UPDATE turns SET status='done', finished_at=? WHERE id=? AND status='running'",
                        (now, old["id"])
                    )
                c.execute(
                    "UPDATE turns SET status='running', acked_at=NULL, started_at=?, claimed_by=?, claimed_at=? WHERE id=?",
                    (now, mid, now, turn_id),
                )
                c.commit()
            B.BUS.bump()

            # 建立直连：连接超时 5s (§2.2.2)，最多重试 3 次；每次重试重新
            # 解析路由（故障转移可能已切换）。重试只发生在"请求确定未送达"
            # 时：daemon 明确拒绝的 5xx/429（未打字），或连接压根没建起来
            # （拒绝/DNS/不可达）；TimeoutError 不重试——超时不能证明未送
            # 达：A1 daemon 接到 POST 即回 StreamingResponse（daemon.py:2027，
            # 冷启动在生成器内、响应头已发出），5s 无头只说明事件循环卡住；
            # pre-A1 daemon 则是冷启动已握着 POST。两种情况重试都可能重复
            # 发送，重试决定权在持 cid 的客户端（幂等/重挂），不在网关猜测
            # （见 routing.is_connect_failure）。
            stream_ctx = None
            max_retries = 3
            for attempt in range(1, max_retries + 1):
                try:
                    req = urllib.request.Request(
                        f"{daemon_url(mid)}/api/chat",
                        data=chat_payload,
                        headers={"Content-Type": "application/json",
                                 "X-Trace-Id": trace_id},
                    )
                    stream_ctx = _urlopen(req, timeout=routing.CHAT_CONNECT_TIMEOUT)
                    routing.record_request(mid, daemon_url(mid), True)
                    break
                except Exception as conn_err:
                    # 面板审计 F11：HTTPError 是 URLError 的子类，必须先判 HTTPError，
                    # 否则 (502, 503, 504) 白名单永不生效、一切 HTTP 错误都会被重试。
                    # 只有网关类 5xx / 429 才值得重试；4xx（423 锁定/404/400）是持久态。
                    if isinstance(conn_err, urllib.error.HTTPError):
                        routing.record_request(mid, daemon_url(mid), True)
                        is_transient = conn_err.code in (502, 503, 504, 429)
                    else:
                        routing.record_request(mid, daemon_url(mid), False)
                        is_transient = routing.is_connect_failure(conn_err)
                    if is_transient and attempt < max_retries:
                        logger.warning(
                            "Daemon chat connection attempt %d failed (%s), retrying in 2s...",
                            attempt, conn_err
                        )
                        time.sleep(2)
                        continue
                    raise

            # 读侧看门狗：60s 无字节即判定流已死（daemon 心跳 25s，60s = 两次
            # 以上心跳丢失），TimeoutError 抛到外层 except，走 turn-state 结算；
            # 不再无限等待。
            routing.set_response_read_timeout(stream_ctx, routing.GATEWAY_WATCHDOG_SEC)
            got_done = False
            got_interrupted = False
            with stream_ctx as resp:
                for raw_line in resp:
                    line = raw_line.decode("utf-8").strip()
                    if not line.startswith("data:"):
                        continue
                    payload_str = line[5:].strip()
                    if not payload_str:
                        continue
                    try:
                        data = json.loads(payload_str)
                    except Exception:
                        continue

                    msg_type = data.get("type")
                    if data.get("buttons") or msg_type == "approval_required":
                        maybe_register_decision_card(
                            turn_id,
                            mid,
                            data.get("buttons") or [],
                            data.get("approval_question") or "",
                        )

                    if msg_type == "delta":
                        chunk = data.get("text", "")
                        if chunk:
                            full_text += chunk
                            TH.stream_delta(turn_id, mid, chunk, done=False)
                    elif msg_type == "status":
                        status_val = data.get("status")
                        now_t = D._now()
                        if status_val == "sent":
                            # v2 §2.2：sent 是唯一的发送回执（不再与 typing
                            # 混为一谈）；记 trace 日志，状态更新仍走下面分支。
                            logger.info(routing.tfmt(
                                trace_id, mid,
                                f"send receipt for turn {turn_id}: "
                                f"dom_msg_id={data.get('dom_msg_id')} "
                                f"seq={data.get('seq')}"))
                        if status_val == "queued" and mid not in LOCAL_DAEMON_MACHINES:
                            with D._LOCK:
                                c = D._db()
                                c.execute("UPDATE turns SET status='queued', acked_at=? WHERE id=?", (now_t, turn_id))
                                c.commit()
                            B.BUS.bump()
                        elif status_val in ("typing", "sent") or (status_val == "queued" and mid in LOCAL_DAEMON_MACHINES):
                            with D._LOCK:
                                c = D._db()
                                c.execute(
                                    "UPDATE turns SET status='running', acked_at=NULL, started_at=COALESCE(started_at, ?) WHERE id=?",
                                    (now_t, turn_id)
                                )
                                c.commit()
                            B.BUS.bump()
                            B.BUS.bump()
                        elif status_val == "thinking":
                            with D._LOCK:
                                c = D._db()
                                c.execute("UPDATE turns SET rt_live_at=? WHERE id=?", (now_t, turn_id))
                                c.commit()
                            B.BUS.bump()
                    elif msg_type == "done":
                        full_text = data.get("full_text") or full_text
                        buttons = data.get("buttons") or []
                        approval_question = data.get("approval_question") or ""
                        TH.stream_delta(turn_id, mid, "", done=True, full_text=full_text)
                        got_done = True
                        break
                    elif msg_type == "interrupted":
                        # v2 §2.3.3：daemon 明确说被打断——终结事件，不再
                        # 靠 EOF + 内容启发式猜测。跳出循环走专用结算。
                        got_interrupted = True
                        break
                    elif msg_type == "error":
                        err_msg = data.get("message", "Unknown error")
                        logger.warning(f"Daemon chat note for turn {turn_id}: {err_msg}")
                        if full_text:
                            TH.stream_delta(turn_id, mid, "", done=True, full_text=full_text)
                        with D._LOCK:
                            c = D._db()
                            if full_text:
                                c.execute(
                                    "UPDATE turns SET status='done', finished_at=?, result_summary=? WHERE id=?",
                                    (D._now(), full_text[:D.MAX_TITLE], turn_id),
                                )
                            else:
                                c.execute(
                                    "UPDATE turns SET status='failed', error=?, finished_at=? WHERE id=?",
                                    (err_msg, D._now(), turn_id),
                                )
                                D._event(c, turn_id, "error", err_msg)
                            c.commit()
                        B.BUS.bump()
                        _async_reconcile(turn_id, delay=3.5)
                        return

            if got_interrupted:
                _settle_interrupted_stream(turn_id, mid, full_text)
                return

            if not got_done:
                # 常驻 live 浏览器账号：纯实时流，连接关闭（被打断、页面停止或发新消息）即自然结束。
                # 面板审计 F1：旧代码一律标 done；现按产出结算（有内容 done，零产出 failed 可重试）。
                if mid in LOCAL_DAEMON_MACHINES:
                    # v2 §2.3.3：先问 turn-state（权威答案），查不到才按产出猜。
                    try:
                        if _settle_via_turn_state(turn_id, mid, full_text):
                            return
                    except Exception as _tse:
                        logger.debug(f"Turn-state settle failed for {turn_id}: {_tse}")
                    logger.info("Live daemon stream ended without done for turn %s on %s", turn_id, mid)
                    _settle_terminated_stream(
                        turn_id, mid, full_text,
                        "流式连接结束，未收到回复内容（可能被打断或守护进程中断）",
                    )
                    return

                with D._LOCK:
                    c = D._db()
                    cur_row = D._row(c, turn_id)
                # 若已被后续新消息平滑结算为 done，或已被外部打断/取消，正常收尾，绝不误报连接意外断开
                if cur_row and (cur_row["status"] == "done" or cur_row["cancel_requested"]):
                    logger.info("Turn %s was smoothly completed or interrupted, closing worker", turn_id)
                    return

                raise RuntimeError("自动化连接意外断开，未收到完成信号")

            # 接收完毕，更新终态入库（TH.stream_delta(done=True) 已自动将 merged_text 作为 output 事件安全落盘）
            with D._LOCK:
                c = D._db()
                c.execute(
                    "UPDATE turns SET status='done', finished_at=?, result_summary=? WHERE id=?",
                    (D._now(), (full_text[:D.MAX_TITLE] if full_text else None), turn_id),
                )
                c.commit()
            B.BUS.bump()
            logger.info("Successfully completed streaming chat for turn %s", turn_id)
            _trigger_next_queued_turn(mid)

        except Exception as e:
            if mid in LOCAL_DAEMON_MACHINES:
                logger.warning(f"Live daemon stream failed for {turn_id} on {mid}: {e}")
                # v2 §2.3.3：流异常（含 60s 看门狗超时）先问 turn-state 再结算。
                try:
                    if _settle_via_turn_state(turn_id, mid, full_text):
                        return
                except Exception as _tse:
                    logger.debug(f"Turn-state settle failed for {turn_id}: {_tse}")
                _settle_terminated_stream(turn_id, mid, full_text, f"流式通信异常：{e}")
                return

            logger.exception(f"Streaming chat worker failed for turn {turn_id}: {e}")
            with D._LOCK:
                c = D._db()
                cur_row = D._row(c, turn_id)
                # 关键防护：如果该轮次已被后续新轮次平滑结算为 done，或已被取消，绝对不能回写成 failed 抛出假报错
                if cur_row and (cur_row["status"] == "done" or cur_row["cancel_requested"]):
                    logger.info("Turn %s is already settled as %s, ignoring exception handler", turn_id, cur_row["status"])
                    return

                if full_text:
                    TH.stream_delta(turn_id, mid, "", done=True, full_text=full_text)
                    c.execute(
                        "UPDATE turns SET status='done', finished_at=?, result_summary=? WHERE id=?",
                        (D._now(), full_text[:D.MAX_TITLE], turn_id),
                    )
                else:
                    c.execute(
                        "UPDATE turns SET status='failed', error=?, finished_at=? WHERE id=?",
                        (str(e), D._now(), turn_id),
                    )
                    D._event(c, turn_id, "error", f"回复异常：{e}")
                c.commit()
            B.BUS.bump()
            _async_reconcile(turn_id, delay=3.5)
            _trigger_next_queued_turn(mid)

    t = threading.Thread(target=_run, name=f"daemon-chat-{turn_id}", daemon=True)
    t.start()
