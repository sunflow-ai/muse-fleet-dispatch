# -*- coding: utf-8 -*-
"""Dispatch 核心轮次管理：原子认领、心跳续租、长轮询等待、完成收尾、取消与 F.23 租约回收。

内部领域词汇为 turn（轮次）；机器/MCP 线缆键（task_id / task / tasks /
running_task / follow_up_task_id）在机器-facing 响应里原样保留。"""
import json
import os
import re
import secrets
import subprocess
import threading
import time
import uuid

from . import db as D
from . import bus as B
from . import decisions as DEC
from . import live_gateway as LG

VERSION = "rt-2.6.0"
PROTOCOL = 2
ROLES = ("agent", "operator", "browser")
TAKE_LEASE_S = 600
HANDOFF_LEASE = 1800
AGENT_ONLINE_ETA = 15
TOUCH_S = 10
WAIT_MAX = 60.0
TICK = 0.5
MAX_CONCURRENCY = int(os.environ.get("DISPATCH_MAX_CONCURRENCY") or 1)

INBOUND = ("user", "decision_answer", "decision_expired", "decision_closed",
           "child", "child_done", "relay", "file")
ANSWER_KINDS = ("output", "relay", "blocks")

_OPT_MARKER = re.compile(r"^\s*【\s*请选择(下一步)?\s*(?:[：:]\s*(.+?))?\s*】\s*$")
_OPT_LINE = re.compile(r"^\s*(?:\d{1,2}\s*[.、．）)]|[-•·*])\s*(.+?)\s*$")

_TS_CACHE = {"v": None, "at": 0}
_ROLE_SEEN = {}
_SWEEP = {"at": 0}
_AGENT_HB = {}

_STATS = {"sse": 0, "lp": 0, "waits": 0, "started": time.time()}
_STATS_LOCK = threading.Lock()

_M = {"deliver": [], "claim": [], "ack": [], "take": [], "counters": {}}
_M_LOCK = threading.Lock()


def _sample(name, v):
    with _M_LOCK:
        arr = _M.setdefault(name, [])
        arr.append((D._now(), v))
        if len(arr) > 2000:
            del arr[:1000]


def _metric(k, d=1):
    with _M_LOCK:
        cnt = _M.setdefault("counters", {})
        cnt[k] = cnt.get(k, 0) + d


def _tailscale_raw():
    run = D.S.get("run")
    if run:
        rc, out, _ = run(["tailscale", "status"], timeout=10)
        return out if rc == 0 else ""
    try:
        p = subprocess.run(["tailscale", "status"], capture_output=True, text=True, timeout=10)
        return p.stdout if p.returncode == 0 else ""
    except Exception:
        return ""


def tailscale_nodes():
    now = D._now()
    if _TS_CACHE["v"] is not None and now - _TS_CACHE["at"] < 30:
        return _TS_CACHE["v"]
    out = []
    for line in _tailscale_raw().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 4 or not re.fullmatch(r"\d+\.\d+\.\d+\.\d+", parts[0]):
            continue
        ip, hostname = parts[0], parts[1]
        os_name = parts[3] if len(parts) > 3 else ""
        rest = " ".join(parts[4:]) if len(parts) > 4 else ""
        online = "offline" not in rest
        out.append({"ip": ip, "hostname": hostname, "os": os_name,
                    "online": online, "detail": rest})
    _TS_CACHE["v"], _TS_CACHE["at"] = out, now
    return out


_MACHINE_HEALTH_CACHE = {}  # mid -> (timestamp, health_dict)
_HEALTH_CACHE_TTL = 10.0  # 10 秒内有效
_BG_REFRESHING = set()
_BG_REFRESH_LOCK = threading.Lock()


def _fetch_machine_health_raw(machine_id):
    now = time.time()
    from . import machines
    if machines.is_local_daemon(machine_id):
        try:
            from . import web_daemon
            ds = web_daemon.get_daemon_status(machine_id)
            if ds.get("success"):
                res = {
                    "configured": True,
                    "presence_age": 0.0,
                    "alive": ds.get("logged_in", True),
                    "stalled": False,
                    "watcher_version": "browser-auto-v2",
                    "last_activity": now,
                }
                _MACHINE_HEALTH_CACHE[machine_id] = (now, res)
                return res
        except Exception:
            pass

    res = {
        "configured": False,
        "presence_age": None,
        "alive": False,
        "stalled": False,
        "watcher_version": None,
        "last_activity": None,
    }
    _MACHINE_HEALTH_CACHE[machine_id] = (now, res)
    return res


def _bg_revalidate(machine_id):
    with _BG_REFRESH_LOCK:
        if machine_id in _BG_REFRESHING:
            return
        _BG_REFRESHING.add(machine_id)
    try:
        _fetch_machine_health_raw(machine_id)
    finally:
        with _BG_REFRESH_LOCK:
            _BG_REFRESHING.discard(machine_id)


def check_machine_health(machine_id):
    """自动化浏览器/调度服务健康度（SWR 模式：存在缓存时毫秒即返，过期由后台异步刷新，绝不阻塞 UI 响应）。"""
    now = time.time()
    cached = _MACHINE_HEALTH_CACHE.get(machine_id)
    if cached:
        if now - cached[0] >= _HEALTH_CACHE_TTL:
            t = threading.Thread(target=_bg_revalidate, args=(machine_id,), daemon=True)
            t.start()
        return cached[1]

    return _fetch_machine_health_raw(machine_id)


def list_machines():
    nodes = {n["hostname"]: n for n in tailscale_nodes()}
    with D._LOCK:
        c = D._db()
        try:
            from . import machines
            machines.sync_to_db(c)
            _reap_rt(c)
            c.commit()
            rows = c.execute("SELECT * FROM machines WHERE revoked=0 ORDER BY last_heartbeat_at DESC, id").fetchall()
            reg = {r["id"]: dict(r) for r in rows}
            counts = {r["machine_id"]: dict(r) for r in c.execute(
                "SELECT machine_id,"
                " SUM(CASE WHEN status='queued' THEN 1 ELSE 0 END) AS queued,"
                " SUM(CASE WHEN status='running' THEN 1 ELSE 0 END) AS running,"
                " SUM(CASE WHEN status='done' THEN 1 ELSE 0 END) AS done,"
                " SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) AS failed"
                " FROM turns GROUP BY machine_id").fetchall()}
        finally:
            c.close()

    # 针对冷启动阶段从未探测过的机器，并发单次快速探测；已有缓存的机器直接使用并触发 SWR 后台刷新
    unseen_mids = [mid for mid in reg if mid not in _MACHINE_HEALTH_CACHE]
    if unseen_mids:
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(unseen_mids))) as ex:
            list(ex.map(check_machine_health, unseen_mids))

    now = D._now()
    out = []
    for mid, r in reg.items():
        n = nodes.get(mid) or {}
        mb = check_machine_health(mid)
        tailnet_online = bool(n.get("online"))
        live = mb["alive"] and not mb["stalled"]
        hb = mb["last_activity"] or r.get("last_heartbeat_at")
        os_desc = r.get("os") or n.get("os") or ""
        hb_iso = D._iso(hb) if hb else None
        ago_s = int(now - hb) if hb else None

        out.append({"id": mid, "display_name": r.get("display_name") or mid,
                    "tailscale_ip": r.get("tailscale_ip") or n.get("ip"),
                    "os": os_desc, "registered": True,
                    "tailnet_online": tailnet_online,
                    "heartbeat_live": live,
                    "passthrough": mid in LG.VALID_ACCOUNTS,
                    "mailbox_stalled": mb["stalled"],
                    "mailbox_presence_age_s": int(mb["presence_age"]) if mb["presence_age"] is not None else None,
                    "mailbox_watcher_version": mb["watcher_version"],
                    "last_heartbeat_at": hb_iso,
                    "last_heartbeat_ago_s": ago_s,
                    "created_at": D._iso(r["created_at"]),
                    "current": counts.get(mid, {})})
    # 仅展示已注册纳管的机器，彻底剔除非受控的 Tailscale 节点杂音
    out.sort(key=lambda m: (not m["heartbeat_live"], m["id"]))
    return {"machines": out, "generated_at": D._iso()}


def register_machine(hostname, display_name=None, actor=""):
    hostname = (hostname or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{1,63}", hostname):
        raise ValueError("机器名不对：只允许字母数字 . _ -，1–64 字符")
    nodes = {n["hostname"]: n for n in tailscale_nodes()}
    n = nodes.get(hostname) or {}
    secret = secrets.token_urlsafe(24)
    now = D._now()
    with D._LOCK:
        c = D._db()
        try:
            row = c.execute("SELECT id FROM machines WHERE id=?", (hostname,)).fetchone()
            if row:
                c.execute("UPDATE machines SET token_hash=?, display_name=?,"
                          " tailscale_ip=?, os=?, revoked=0 WHERE id=?",
                          (D._hash_secret(secret), display_name or hostname,
                           n.get("ip"), n.get("os"), hostname))
                regenerated = True
            else:
                c.execute("INSERT INTO machines(id, display_name, tailscale_ip, os,"
                          " token_hash, created_at) VALUES(?,?,?,?,?,?)",
                          (hostname, display_name or hostname, n.get("ip"),
                           n.get("os"), D._hash_secret(secret), now))
                regenerated = False
            c.commit()
        finally:
            c.close()
    D._audit({"phase": "dispatch", "action": "register-machine",
            "title": "分发：注册机器 " + hostname, "params": {"id": hostname},
            "entry": actor, "result": "ok"})
    return {"id": hostname, "display_name": display_name or hostname,
            "tailscale_ip": n.get("ip"), "os": n.get("os"),
            "regenerated": regenerated,
            "token": "%s:%s" % (hostname, secret),
            "note": "令牌只显示这一次，请立刻存到目标机器；丢了就点「重置令牌」"}


def revoke_machine(hostname):
    with D._LOCK:
        c = D._db()
        try:
            row = c.execute("SELECT id FROM machines WHERE id=?", (hostname,)).fetchone()
            if not row:
                raise LookupError("机器 %s 未注册" % hostname)
            c.execute("UPDATE turns SET status='cancelled', finished_at=? "
                      "WHERE machine_id=? AND status IN ('queued','running')", (D._now(), hostname))
            c.execute("UPDATE machines SET token_hash=?, revoked=1 WHERE id=?",
                      (D._hash_secret(secrets.token_urlsafe(32)), hostname))
            c.commit()
        finally:
            c.close()
    return {"ok": True}


def _doc_dir():
    return os.path.join(D.BASE, "docs", "dispatch")


_DV_CACHE = {}


def doc_version(name):
    import hashlib
    base = _doc_dir()
    norm = os.path.normpath(name).lstrip("/")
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
    candidates.append(os.path.join(D.BASE, "docs", "dispatch", norm))

    target = None
    for p in candidates:
        if os.path.isfile(p):
            target = p
            break
    if not target:
        return None
    try:
        st = os.stat(target)
    except OSError:
        return None
    key = (st.st_mtime_ns, st.st_size)
    hit = _DV_CACHE.get(target)
    if hit and hit[0] == key:
        return hit[1]
    try:
        with open(target, "rb") as f:
            data = f.read()
    except OSError:
        return None
    iso_str = D._iso(st.st_mtime)
    v = {"name": name, "version": hashlib.sha256(data).hexdigest()[:12], "mtime": iso_str,
         "mtime_ts": int(st.st_mtime), "size": len(data), "url": "/api/v1/dispatch/docs/" + name}
    _DV_CACHE[target] = (key, v)
    return v


_DOC_HEAD_RE = re.compile(r"文档：\s*([A-Z0-9][A-Z0-9-]*)\s*·\s*版本\s*(v\d+\.\d+\.\d+)\s*·\s*(\d{4}-\d{2}-\d{2})")
_DH_CACHE = {}


def doc_header(path):
    if not os.path.isfile(path):
        cand = os.path.join(_doc_dir(), os.path.basename(path))
        if os.path.isfile(cand):
            path = cand
        else:
            cand = os.path.join(D.BASE, "docs", "dispatch", os.path.basename(path))
            if os.path.isfile(cand):
                path = cand
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = (st.st_mtime_ns, st.st_size)
    hit = _DH_CACHE.get(path)
    if hit and hit[0] == key:
        return hit[1]
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            lines = [ln.strip() for ln in f if ln.strip()]
    except OSError:
        return None
    first = lines[0] if lines else ""
    m1 = _DOC_HEAD_RE.search(first)
    v = {"semver": m1.group(2), "date": m1.group(3), "doc": m1.group(1)} if m1 else None
    _DH_CACHE[path] = (key, v)
    return v


DOC_FILES = ()
# The four node watchdog scripts (ensure_dispatch / dispatch-poll /
# dispatch-progress-auto / dispatch-handoff-watch) belonged to the retired
# operator+lease transport and were deleted on 2026-11-10. VM-side scripts now
# come from the mailbox SSOT (~/muse-mailbox) and self-update by
# sha256, so they are not served from here.

CAPS = ["threads", "longpoll", "progress", "decisions_v2", "delegate", "relay_hark", "hark_route", "idempotency", "sse",
        "roles", "handoff", "release"]

TWO_TIER = """两层（rt-1.6.0，SOP §F.0）：每台机器 = 接线员（role=operator）+ 主 agent（role=agent，默认）。
- 接线员：常驻纯脚本（参考客户端 `operator`），永不退出、断线指数退避重连；claim(wait=25, role=operator) 背靠背，
  认领即回执（面板「已收到，处理中」，目标 ≤5 秒）；随后 POST /handoff 交给本机主 agent 并唤醒它（spool/hook/cron）。
  接线员不答题、不 complete、不判 failed；本机忙时 claim 挂着等，不空转。
- 主 agent：有浏览器、能做 Hark 中继和复杂活；claim(role=agent)（参考客户端 `take` / `round`）先拿到「已交接、未接手」的轮次。"""

RUNNER_SNIPPET = """# v2 runner 主循环（伪代码；参考实现 dispatch_rt_client.py）
while True:
    task = claim(wait=25)                 # 长轮询：派来轮次的瞬间返回；空就立刻再调
    if not task: continue
    progress(task.id, "收到，开始做 …")    # 30 秒内先报一句
    cursor = None
    while not done:
        做一步 → reply(task.id, "Markdown 结论")  /  progress(task.id, "正在 …")
        需要拍板 → ask(task.id, 问题, 选项) → 继续 wait 直到 kind=decision_answer
        需要别的机器/浏览器里的 Hark → delegate(task.id, machine_id=… 或 relay="hark")
        d = wait(task.id, after=cursor, timeout=25)   # 每轮都调：心跳 + 收用户续聊/答案/子轮次结果
        cursor = d.cursor; 处理 d.events（user=用户新消息，要回复）；d.cancel_requested → 停手
    complete(task.id, "done", "一句话总结")"""

RELAY_HOWTO = """Hark 外脑工具规范（rt-2.5.0 起主理人会话模式，SOP §C）：
0. 本地优先自主解决：全部本地运维、开发、排障、日常对话由本地独立秒级完成，绝不找 Hark；
1. 按需咨询外脑：仅当用户指名 Hark 时，在当前会话内通过平台浏览器沙盒按需咨询，严禁拆分生成 relay 子轮次卡；
2. 增量打字同步：通过 DOM 探针每秒捕获 Hark 打字进展，以 stream_delta 毫秒级推流上屏并同步进度预览；
3. 汇报规范：提炼核心结论直接向用户汇报，并在末尾折叠附带原文。"""


def proto_block(mid=None):
    """附在 claim / heartbeat 返回里：老 runner 忽略多出来的字段；新 runner 据此启用实时能力。"""
    mine = None
    if mid:
        try:
            c = D._db()
            try:
                r = c.execute("SELECT proto, caps FROM machines WHERE id=?", (mid,)).fetchone()
                mine = {"protocol": (r["proto"] or 1) if r else 1,
                        "capabilities": json.loads(r["caps"] or "[]") if r and r["caps"] else []}
            finally:
                c.close()
        except Exception:
            mine = None
    dv = docs_versions()
    return {"server_protocol": PROTOCOL, "server_version": VERSION, "capabilities": CAPS,
            "sop_version": dv["sop_version"], "protocol_version": dv["protocol_version"],
            "docs_index": "/api/v1/dispatch/docs",
            "you": mine,
            "upgrade": None if mine and mine["protocol"] >= PROTOCOL else
            "服务端支持实时协议 v2（长轮询认领、会话内续聊、进度、决策卡片、委托、Hark 中继）。"
            "升级说明：GET /api/v1/dispatch/protocol；参考客户端：GET /api/v1/dispatch/runner（同一 token）。"}


def protocol_doc():
    return {"server_protocol": PROTOCOL, "server_version": VERSION, "capabilities": CAPS,
            "declare": "请求头 X-Dispatch-Protocol: 2 与 X-Dispatch-Caps: threads,longpoll,…（或 heartbeat/claim 体里 protocol/capabilities）；"
                       "调用任何 v2 接口也会被自动识别为 v2",
            "sop_sync": "SSOT：每轮开始 GET /api/v1/dispatch/docs 比对 sop_version/protocol_version，变了就重读 SOP.md 照新版执行；"
                        "heartbeat/claim 体里带 sop_version（或头 X-Dispatch-Sop-Version）= 你正在遵循的版本（SOP §0）",
            "hark_account": "必报（Hark 中继要求，SOP §C.0）：heartbeat/claim/delegate 体里 hark_account（或头 X-Dispatch-Hark-Account）= 本机浏览器里登录的 Hark 账号邮箱；只报邮箱。Hark 中继只用本机浏览器里的 Hark：没报 = 不能中继；用户主账号 = 认领时服务端发决策卡（hark_route）；不跨机改派",
            "rest": {"claim": "POST /claim {wait:25} 长轮询认领", "wait": "POST /wait {task_id, after, timeout}",
                     "reply": "POST /reply {task_id,text}", "progress": "POST /progress {task_id,text}",
                     "ask": "POST /ask {task_id,question,options,allow_text,expires_in_s}",
                     "delegate": "POST /delegate {task_id, machine_id | relay:'hark', prompt, title, session, timeout_s}",
                     "relay": "POST /relay {task_id(中继子轮次), kind:reply|progress|question|forwarded|result|error, text, msg_id, session}",
                     "thread": "GET /threads/{task_id}", "complete": "POST /complete（与 v1 相同）",
                     "handoff": "POST /handoff {task_id, reason, eta_s} 接线员交本机主 agent（不失败、保租约 30 分钟）",
                     "release": "POST /release {task_id, reason, to_agent:true} 回队列不算失败（默认只给主 agent 再领）"},
            "roles": TWO_TIER,
            "runner_loop": RUNNER_SNIPPET, "hark_relay": RELAY_HOWTO,
            "compat": "v1 的 claim/heartbeat/append/complete/list 完全不变；不升级也能继续用，只是消息要等下一轮轮询。"}


def docs_versions():
    docs = {n: doc_version(n) for n in DOC_FILES if doc_version(n) is not None}
    sop_v = doc_version("SOP.md")
    proto_v = doc_version("PROTOCOL.md") or sop_v
    client_v = doc_version("client/dispatch_rt_client.py") or doc_version("dispatch_rt_client.py")
    h = doc_header(os.path.join(_doc_dir(), "SOP.md"))
    ph = doc_header(os.path.join(_doc_dir(), "PROTOCOL.md")) or h
    return {
        "sop_version": (sop_v or {}).get("version"),
        "protocol_version": (proto_v or {}).get("version"),
        "client_version": (client_v or {}).get("version"),
        "sop_semver": (h or {}).get("semver"),
        "protocol_semver": (ph or {}).get("semver"),
        "server_version": VERSION,
        "server_protocol": PROTOCOL,
        "docs": docs,
    }


def machines_with_proto():
    dv = docs_versions()
    expected_client = None
    res = list_machines()
    c = D._db()
    try:
        info = {r["id"]: r for r in c.execute("SELECT id, proto, caps, proto_at, runner, hark_account, hark_account_src,"
                                                " hark_account_at, hb_gap_s, sop_version, sop_protocol_version, sop_at,"
                                                " wake_mode, wake_max_s FROM machines").fetchall()}
        pend = {}
        for t in c.execute("SELECT machine_id, id, handoff_at, handoff_warned FROM turns WHERE status='running'"
                           " AND handoff_at IS NOT NULL AND taken_at IS NULL").fetchall():
            pend[t["machine_id"]] = {"turn_id": t["id"], "since": D._iso(t["handoff_at"]), "late": bool(t["handoff_warned"])}
    finally:
        c.close()
    for m in res.get("machines", []):
        r = info.get(m["id"])
        m["protocol"] = (r["proto"] or 1) if r and m.get("registered") else None
        m["capabilities"] = json.loads(r["caps"] or "[]") if r and r["caps"] else []
        m["protocol_at"] = r and r["proto_at"] and D._iso(r["proto_at"])
        m["runner"] = r and r["runner"]
        m["upgraded"] = bool(r and (r["proto"] or 1) >= PROTOCOL)
        m["hark_account"] = (r and r["hark_account"]) or None
        m["hark_account_src"] = (r and r["hark_account"] and r["hark_account_src"]) or None
        m["hark_account_at"] = (r and r["hark_account_at"] and D._iso(r["hark_account_at"])) or None
        m["sop_version"] = (r and m.get("registered") and r["sop_version"]) or None
        m["sop_protocol_version"] = (r and m.get("registered") and r["sop_protocol_version"]) or None
        m["sop_at"] = (r and r["sop_at"] and m["sop_version"] and D._iso(r["sop_at"])) or None
        m["sop_current"] = dv["sop_version"]
        # 浏览器客户端构建号：watcher 每 3 秒随 presence 上报，是当前唯一还在自动
        # 更新的版本事实。sop_state 自模块化重构后没有任何代码写过，前端因此对
        # 每台机器都显示「SOP 未上报」；面板改判这一组字段。
        ver = m.get("mailbox_watcher_version")
        m["client_version"] = ver or None
        m["client_current"] = expected_client
        m["client_state"] = ("unreported" if not ver else
                             ("unknown" if not expected_client else
                              ("synced" if ver == expected_client else "behind")))
    return res


def start_thread(machine_id, prompt, title=None, created_by="", parent_id=None, thread_id=None,
                 kind=None, delegated_by=None, relay_target=None, relay_session=None, relay_timeout=None):
    machine_id = (machine_id or "").strip()
    prompt = (prompt or "").strip()
    if not prompt:
        raise ValueError("prompt 不能为空")
    if len(prompt) > D.MAX_PROMPT:
        raise ValueError("prompt 太长（上限 %d 字）" % D.MAX_PROMPT)
    title = (title or "").strip() or prompt.splitlines()[0].strip() or "未命名会话"
    title = title[:D.MAX_TITLE]
    with D._LOCK:
        c = D._db()
        try:
            row = c.execute("SELECT id FROM machines WHERE id=?", (machine_id,)).fetchone()
            if not row:
                raise LookupError("机器 %s 未注册：先在面板点「生成令牌」注册" % machine_id)
            tid = "trn_" + secrets.token_hex(6)
            now = D._now()
            need_agent = 1
            th_id = thread_id or (parent_id and D._row(c, parent_id) and (D._row(c, parent_id).get("thread_id") or parent_id)) \
                or ("thr_" + uuid.uuid4().hex[:12])
            c.execute("INSERT INTO turns(id, machine_id, title, prompt, status, created_by,"
                      " created_at, need_agent, parent_id, thread_id, kind, delegated_by,"
                      " relay_target, relay_session, relay_timeout) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (tid, machine_id, title, prompt, "queued", created_by, now, need_agent,
                       parent_id, th_id, kind or "turn", delegated_by, relay_target, relay_session, relay_timeout))
            D._event(c, tid, "user", prompt)
            c.commit()
            B.BUS.bump()
        finally:
            c.close()
    try:
        from . import web_daemon
        web_daemon.dispatch_chat_streaming(tid, machine_id, prompt, th_id)
    except Exception as _d_err:
        with D._LOCK:
            c = D._db()
            try:
                c.execute("UPDATE turns SET status='failed', finished_at=?, error=? WHERE id=?",
                          (D._now(), str(_d_err)[:500], tid))
                D._event(c, tid, "error", "自动化调度异常：%s" % _d_err)
                c.commit()
                B.BUS.bump()
            finally:
                c.close()
        raise ValueError("自动化调度异常：%s" % _d_err)
    D._audit({"phase": "dispatch", "action": "create-thread",
            "title": "分发：新会话 " + th_id, "params": {"id": tid, "thread_id": th_id},
            "entry": created_by, "result": "ok"})
    return {"thread_id": th_id, "turn_id": tid, "id": tid, "machine_id": machine_id, "title": title, "status": "queued"}


def _new_turn(c, r, user_text, actor, display=None, parent_keep=False):
    thread = r.get("thread_id") or r["id"]
    m = c.execute("SELECT revoked FROM machines WHERE id=?", (r["machine_id"],)).fetchone()
    if not m or m["revoked"]:
        raise LookupError("机器 %s 已注销，不能继续这个会话" % r["machine_id"])
    tid = "trn_" + secrets.token_hex(6)
    now = D._now()
    title = display or (user_text[:D.MAX_TITLE] if len(user_text) > D.MAX_TITLE else user_text)
    c.execute("INSERT INTO turns(id, machine_id, title, prompt, status, created_by, created_at, thread_id,"
              " parent_id, kind, depth, delegated_by) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
              (tid, r["machine_id"], title, user_text, "queued", actor, now, thread,
               r["id"] if parent_keep else None, "turn", 0, None))
    D._event(c, tid, "user", display or user_text)
    B.BUS.bump()
    return tid


def list_turns(machine_id=None, status=None, limit=50):
    limit = max(1, min(int(limit or 50), 200))
    q = "SELECT * FROM turns WHERE 1=1"
    args = []
    if machine_id:
        q += " AND machine_id=?"; args.append(machine_id)
    if status:
        q += " AND status=?"; args.append(status)
    q += " ORDER BY created_at DESC LIMIT ?"; args.append(limit)
    with D._LOCK:
        c = D._db()
        try:
            from . import machines
            machines.sync_to_db(c)
            _reap_rt(c)
            c.commit()
            rows = c.execute(q, args).fetchall()
            counts = {r["status"]: r["n"] for r in c.execute(
                "SELECT status, COUNT(*) AS n FROM turns GROUP BY status").fetchall()}
        finally:
            c.close()
    # 机器/旧协议线缆键 "tasks" 保留（MCP dispatch_list_my_tasks 与 GET /tasks 共用）。
    return {"tasks": [D._public_turn(dict(r)) for r in rows],
            "counts": counts, "generated_at": D._iso()}


def get_turn(turn_id):
    with D._LOCK:
        c = D._db()
        try:
            from . import machines
            machines.sync_to_db(c)
            _reap_rt(c)
            c.commit()
            r = D._turn_row(c, turn_id)
            if not r:
                return None
            evs = c.execute("SELECT seq, kind, text, created_at FROM events"
                            " WHERE turn_id=? ORDER BY seq", (turn_id,)).fetchall()
        finally:
            c.close()
    t = D._public_turn(r)
    t["events"] = [{"seq": e["seq"], "kind": e["kind"], "text": e["text"],
                    "created_at": D._iso(e["created_at"])} for e in evs]
    return t


def get_events(turn_id, after=0):
    with D._LOCK:
        c = D._db()
        try:
            r = D._turn_row(c, turn_id)
            if not r:
                return None
            evs = c.execute("SELECT seq, kind, text, created_at FROM events"
                            " WHERE turn_id=? AND seq>? ORDER BY seq LIMIT 500",
                            (turn_id, int(after or 0))).fetchall()
        finally:
            c.close()
    # 机器-facing：摘要包在 "task" 键下，保持线缆兼容。
    return {"task": D._public_turn(r),
            "events": [{"seq": e["seq"], "kind": e["kind"], "text": e["text"],
                        "created_at": D._iso(e["created_at"])} for e in evs]}


def _touch_machine(mid, conn=None):
    try:
        now = D._now()
        if conn is not None:
            conn.execute("UPDATE machines SET last_heartbeat_at=?, last_seen_at=? WHERE id=?", (now, now, mid))
            return
        with D._LOCK:
            c = D._db()
            try:
                c.execute("UPDATE machines SET last_heartbeat_at=?, last_seen_at=? WHERE id=?", (now, now, mid))
                c.commit()
            finally:
                c.close()
    except Exception:
        pass


def note_client_info(h, mid, body):
    if not mid:
        return
    try:
        b = body if isinstance(body, dict) else {}
        runner = b.get("runner") or (h.headers.get("X-Dispatch-Runner") if h else None)
        sop_v = b.get("sop_version") or (h.headers.get("X-Dispatch-Sop-Version") if h else None)
        proto_v = b.get("protocol_version") or (h.headers.get("X-Dispatch-Protocol-Version") if h else None)
        updates, params = [], []
        if runner and isinstance(runner, str) and runner.strip():
            updates.append("runner=?")
            params.append(runner.strip())
        if sop_v and isinstance(sop_v, str) and sop_v.strip():
            updates.append("sop_version=?")
            params.append(sop_v.strip()[:12])
        if proto_v and isinstance(proto_v, str) and proto_v.strip():
            updates.append("sop_protocol_version=?")
            params.append(proto_v.strip()[:12])
        if updates:
            updates.append("sop_at=?")
            params.append(D._now())
            params.append(mid)
            with D._LOCK:
                c = D._db()
                try:
                    c.execute("UPDATE machines SET " + ", ".join(updates) + " WHERE id=?", params)
                    c.commit()
                finally:
                    c.close()
    except Exception:
        pass


def _take(c, r, now, how):
    c.execute("UPDATE turns SET taken_at=?, lease_until=?, rt_live_at=? WHERE id=? AND taken_at IS NULL",
              (now, now + TAKE_LEASE_S, now, r["id"]))
    if c.execute("SELECT changes()").fetchone()[0] == 1:
        waited = max(0.0, now - (r.get("handoff_at") or now))
        _sample("take", waited)
        B.BUS.bump()
        return True
    return False


def _has_queued(mid, role="agent"):
    c = D._db()
    try:
        if role == "agent":
            if c.execute("SELECT 1 FROM turns WHERE machine_id=? AND status='running' AND handoff_at IS NOT NULL AND taken_at IS NULL LIMIT 1", (mid,)).fetchone():
                return True
        active = c.execute("SELECT COUNT(*) FROM turns WHERE machine_id=? AND status='running' AND claimed_by IS NOT NULL"
                           " AND (handoff_at IS NULL OR taken_at IS NOT NULL) AND COALESCE(kind,'task')!='relay'", (mid,)).fetchone()[0]
        if active >= MAX_CONCURRENCY:
            return False
        return c.execute("SELECT 1 FROM turns WHERE machine_id=? AND (status='queued' OR (status='running' AND claimed_by IS NULL)) LIMIT 1", (mid,)).fetchone() is not None
    finally:
        c.close()


def _claim(mid, role="agent"):
    with D._LOCK:
        c = D._db()
        try:
            from . import machines
            machines.sync_to_db(c)
            _reap_rt(c)
            now = D._now()
            running_turns = [dict(x) for x in c.execute(
                "SELECT * FROM turns WHERE machine_id=? AND status='running' AND claimed_by IS NOT NULL AND COALESCE(kind,'task')!='relay'"
                " ORDER BY started_at", (mid,)).fetchall()]

            if role == "agent":
                handoff = next((t for t in running_turns if t.get("handoff_at") and not t.get("taken_at")), None)
                if handoff:
                    if _take(c, handoff, now, "claim"):
                        c.commit()
                        return {"claimed": True, "handoff": True, "task": D._pub(D._row(c, handoff["id"]))}
                    # 竞态：该 handoff 轮次已被其他 Worker 抢先接手，更新 running_turns 状态
                    handoff["taken_at"] = now

            active = [t for t in running_turns if t.get("handoff_at") is None or t.get("taken_at") is not None]
            if len(active) >= MAX_CONCURRENCY:
                c.commit()
                return {"claimed": False, "reason": "busy", "running_task_id": active[0]["id"],
                        "hint": "本机已有 %d 个轮次在执行中，达到并发上限 %d" % (len(active), MAX_CONCURRENCY)}

            q = ("SELECT * FROM turns WHERE machine_id=? AND (status='queued' OR (status='running' AND claimed_by IS NULL))"
                 " ORDER BY CASE WHEN kind='control' THEN 0 WHEN kind='turn' THEN 1 ELSE 2 END, created_at ASC LIMIT 1")
            raw_row = c.execute(q, (mid,)).fetchone()
            if not raw_row:
                c.commit()
                return {"claimed": False, "reason": "empty"}
            row = dict(raw_row)
            lease_duration = D.AGENT_LEASE_S
            c.execute("UPDATE turns SET status='running', claimed_by=?, claimed_at=?, lease_until=?, started_at=?,"
                      " handoff_at=NULL, handoff_eta=NULL, handoff_warned=0, taken_at=?, need_agent=0"
                      " WHERE id=? AND (status='queued' OR (status='running' AND claimed_by IS NULL))",
                      (mid, now, now + lease_duration, now, now, row["id"]))
            if c.execute("SELECT changes()").fetchone()[0] == 0:
                c.commit()
                return {"claimed": False, "reason": "racing"}
            _touch_machine(mid, c)
            c.commit()
            B.BUS.bump()
            return {"claimed": True, "task": D._pub(D._row(c, row["id"])), "role": role}
        finally:
            c.close()


def claim_wait(mid, timeout=0, role="agent"):
    role = role if role in ROLES else "agent"
    try:
        timeout = max(0.0, min(float(timeout or 0), WAIT_MAX))
    except (TypeError, ValueError):
        timeout = 0.0
    got = B._LP.acquire(blocking=False) if timeout else False
    if timeout and not got:
        timeout = 0
    lp_agent = bool(timeout) and role == "agent"
    if lp_agent:
        B._agent_lp(mid, 1)
    try:
        deadline = D._now() + timeout
        first = True
        while True:
            v = B.BUS.v
            if not first and not _has_queued(mid, role):
                res = {"claimed": False, "reason": "empty"}
            else:
                res = _claim(mid, role)
            if first or res.get("claimed"):
                _touch_machine(mid)
                first = False
            if res.get("claimed"):
                if timeout and not res.get("handoff"):
                    try:
                        c0 = D._db()
                        ca = c0.execute("SELECT created_at FROM turns WHERE id=?", (res["task"]["id"],)).fetchone()[0]
                        c0.close()
                        _sample("claim", D._now() - ca)
                    except Exception:
                        pass
                with D._LOCK:
                    c = D._db()
                    try:
                        if not res.get("handoff"):
                            c.execute("UPDATE turns SET rt_cursor=? WHERE id=?", (D._max_id(c), res["task"]["id"]))
                            c.commit()
                        res["task"] = D._pub(D._row(c, res["task"]["id"]))
                    finally:
                        c.close()
                res["role"] = role
                dv = docs_versions()
                res["client_version"] = dv.get("client_version")
                res["sop_version"] = dv.get("sop_version")
                return res
            if res.get("reason") not in ("empty", "busy"):
                dv = docs_versions()
                res["client_version"] = dv.get("client_version")
                res["sop_version"] = dv.get("sop_version")
                return res
            rem = deadline - D._now()
            if rem <= 0:
                dv = docs_versions()
                res["client_version"] = dv.get("client_version")
                res["sop_version"] = dv.get("sop_version")
                return res
            sweep()
            B.BUS.wait(v, min(TICK, rem))
    finally:
        if lp_agent:
            B._agent_lp(mid, -1)
        if got:
            B._LP.release()


def claim_turn(machine_id, role="agent"):
    res = _claim(machine_id, role)
    if not res.get("claimed"):
        if res.get("reason") == "busy":
            return {"claimed": False, "reason": "already-running",
                    "running_task_id": res.get("running_task_id")}
        return {"claimed": False, "reason": res.get("reason", "empty")}
    return res


def handoff(turn_id, mid, reason=None, eta_s=None):
    reason = (str(reason or "").strip()[:200]) or None
    try:
        eta = int(eta_s) if eta_s not in (None, "") else None
    except (TypeError, ValueError):
        raise ValueError("eta_s 必须是整数秒")
    with D._LOCK:
        c = D._db()
        try:
            r = D._row(c, turn_id)
            if not r:
                raise LookupError("轮次不存在")
            if r["status"] != "running" or r.get("claimed_by") != mid:
                raise ValueError("只能交接自己正在执行的轮次（当前 %s）" % r["status"])
            if (r.get("kind") or "task") == "relay":
                raise ValueError("Hark 中继子轮次不交接：它就是主 agent 在自己浏览器里做的")
            if r.get("handoff_at") and not r.get("taken_at"):
                return {"ok": True, "task_id": turn_id, "already": True, "lease_until": D._iso(r["lease_until"])}
            m = c.execute("SELECT wake_mode, wake_max_s FROM machines WHERE id=?", (mid,)).fetchone()
            if eta is None and m and m["wake_max_s"]:
                eta = int(m["wake_max_s"])
            online = B.agent_online(mid)
            if online:
                eta = min(eta or AGENT_ONLINE_ETA, AGENT_ONLINE_ETA)
            now = D._now()
            c.execute("UPDATE turns SET handoff_at=?, handoff_eta=?, handoff_n=COALESCE(handoff_n,0)+1, handoff_warned=0,"
                      " taken_at=NULL, lease_until=MAX(COALESCE(lease_until,0), ?) WHERE id=?",
                      (now, eta, now + HANDOFF_LEASE, turn_id))
            c.commit()
        finally:
            c.close()
    B.BUS.bump()
    return {"ok": True, "task_id": turn_id, "handoff_eta_s": eta, "lease_s": HANDOFF_LEASE, "agent_online": online,
            "hint": "主 agent 用 claim（role=agent）拿到同一 task_id 接着做"}


def release(turn_id, mid, reason=None, to_agent=True):
    reason = (str(reason or "").strip()[:200]) or "让回"
    r_lower = reason.lower()
    if any(k in r_lower for k in ("无 live browser", "没有浏览器", "需要浏览器", "无浏览器", "no live browser", "no browser", "无live browser", "无livebrowser")):
        raise ValueError("SSOT 红线拦截：当前节点即桌面主环境，拥有浏览器自动化与 Hark 交互能力。全网已废除无头 Worker，严禁以无浏览器为由让回推诿！请直接在本地执行到底。")
    with D._LOCK:
        c = D._db()
        try:
            r = D._row(c, turn_id)
            if not r:
                raise LookupError("轮次不存在")
            if r["status"] != "running" or r.get("claimed_by") != mid:
                raise ValueError("只能让回自己正在执行的轮次（当前 %s）" % r["status"])
            if (r.get("kind") or "task") == "relay":
                raise ValueError("Hark 中继子轮次不能让回，结束请用 relay result/error")
            c.execute("UPDATE turns SET status='queued', claimed_by=NULL, claimed_at=NULL, lease_until=NULL, started_at=NULL,"
                      " handoff_at=NULL, handoff_eta=NULL, handoff_warned=0, taken_at=NULL, need_agent=? WHERE id=?",
                      (1 if to_agent else 0, turn_id))
            c.commit()
        finally:
            c.close()
    B.BUS.bump()
    return {"ok": True, "task_id": turn_id, "status": "queued", "need_agent": bool(to_agent)}


def _mark_taken(turn_id, mid, how):
    with D._LOCK:
        c = D._db()
        try:
            r = D._row(c, turn_id)
            if r and r["status"] == "running" and r.get("claimed_by") == mid and r.get("handoff_at") and not r.get("taken_at"):
                _take(c, r, D._now(), how)
                c.commit()
        finally:
            c.close()


def heartbeat(machine_id, turn_id=None):
    with D._LOCK:
        c = D._db()
        try:
            now = D._now()
            c.execute("UPDATE machines SET last_heartbeat_at=?, last_seen_at=? WHERE id=?", (now, now, machine_id))
            turn = None
            if turn_id:
                row = c.execute("SELECT * FROM turns WHERE id=? AND machine_id=? AND status='running'",
                                (turn_id, machine_id)).fetchone()
                if row:
                    row = dict(row)
                    if row.get("handoff_at") and not row.get("taken_at"):
                        _take(c, row, now, "heartbeat")
                        row = dict(c.execute("SELECT * FROM turns WHERE id=?", (turn_id,)).fetchone())
                    lease_ext = D.AGENT_LEASE_S if row.get("taken_at") else D.LEASE_S
                    c.execute("UPDATE turns SET lease_until=? WHERE id=?", (now + lease_ext, turn_id))
                    turn = D._public_turn(row)
            if turn is None:
                row = c.execute("SELECT * FROM turns WHERE machine_id=? AND status='running'",
                                (machine_id,)).fetchone()
                turn = D._public_turn(dict(row)) if row else None
            c.commit()
        finally:
            c.close()
    dv = docs_versions()
    return {"ok": True, "now": D._iso(), "lease_s": D.LEASE_S,
            "running_task": turn,
            "cancel_requested": bool(turn and turn["cancel_requested"]),
            "client_version": dv.get("client_version"),
            "sop_version": dv.get("sop_version")}


def _parse_options_block(text):
    lines = text.split("\n")
    i = len(lines) - 1
    while i >= 0 and not lines[i].strip():
        i -= 1
    j = i
    while j >= 0:
        if not lines[j].strip():
            j -= 1
            continue
        if _OPT_MARKER.match(lines[j]):
            break
        if _OPT_LINE.match(lines[j]):
            j -= 1
            continue
        break
    if j < 0 or not _OPT_MARKER.match(lines[j]):
        return text, None
    m = _OPT_MARKER.match(lines[j])
    question = (m.group(2) or "").strip() or "请选择下一步"
    options = []
    for ln in lines[j + 1:]:
        if not ln.strip():
            continue
        om = _OPT_LINE.match(ln)
        if not om or not om.group(1).strip():
            return text, None
        options.append(om.group(1).strip())
        if len(options) > 6:
            return text, None
    if not options:
        return text, None
    body = "\n".join(lines[:j]).rstrip()
    if not body:
        body = question
    decision = {"qid": None, "question": question,
                "options": [{"id": str(k + 1), "label": lab[:80]}
                            for k, lab in enumerate(options)]}
    return body, decision


def append_output(turn_id, machine_id, text, kind="output"):
    text = (text or "")
    if not text:
        raise ValueError("内容不能为空")
    if len(text) > D.MAX_CHUNK:
        raise ValueError("单次追加太长（上限 %d 字），请分片" % D.MAX_CHUNK)
    if kind not in ("output", "status", "error", "decision"):
        kind = "output"
    if kind == "decision":
        try:
            d = json.loads(text)
        except ValueError:
            raise ValueError("decision 事件的 text 必须是 JSON")
        if not isinstance(d, dict) or not str(d.get("qid") or "").strip() \
                or not str(d.get("question") or "").strip() \
                or not isinstance(d.get("options"), list) \
                or not 1 <= len(d["options"]) <= 6:
            raise ValueError("decision 事件缺字段：qid、question、options（1–6 个）必填")
        for o in d["options"]:
            if not isinstance(o, dict) or not str(o.get("id") or "").strip() \
                    or not str(o.get("label") or "").strip():
                raise ValueError("decision 的每个选项都要有 id 和 label")
    with D._LOCK:
        c = D._db()
        try:
            r = D._turn_row(c, turn_id)
            if not r:
                raise LookupError("轮次不存在")
            if r["status"] != "running":
                raise ValueError("轮次不在执行中（当前 %s），不能追加输出" % r["status"])
            if r["claimed_by"] != machine_id:
                raise ValueError("这轮次不是你认领的")
            seq, eid = D._event(c, turn_id, kind, text)
            c.execute("UPDATE machines SET last_heartbeat_at=? WHERE id=?", (D._now(), machine_id))
            c.commit()
            B.BUS.bump()
        finally:
            c.close()
    return {"ok": True, "seq": seq}


def append_note(turn_id, text, actor=""):
    text = (text or "")
    if not text:
        raise ValueError("内容不能为空")
    if len(text) > D.MAX_CHUNK:
        raise ValueError("单次追加太长（上限 %d 字），请分片" % D.MAX_CHUNK)
    body, decision = _parse_options_block(text)
    with D._LOCK:
        c = D._db()
        try:
            r = D._turn_row(c, turn_id)
            if not r:
                raise LookupError("轮次不存在")
            seq, eid = D._event(c, turn_id, "relay", body)
            if decision is not None:
                decision["qid"] = "relay-%d" % seq
                D._event(c, turn_id, "decision", json.dumps(decision, ensure_ascii=False))
            c.commit()
            B.BUS.bump()
        finally:
            c.close()
    D._audit({"phase": "dispatch", "action": "note",
            "title": "回帖：Hark 回复 " + turn_id, "params": {"id": turn_id},
            "entry": actor, "result": "ok"})
    out = {"ok": True, "turn_id": turn_id, "kind": "relay", "seq": seq}
    if decision is not None:
        out["decision_qid"] = decision["qid"]
        out["decision_options"] = len(decision["options"])
    return out


def pack_blocks(text, blocks):
    if not isinstance(blocks, list) or not blocks:
        raise ValueError("blocks 必须是非空列表")
    if len(blocks) > 20:
        raise ValueError("一条消息最多 20 个 block")
    out = []
    for b in blocks:
        if not isinstance(b, dict) or not isinstance(b.get("type"), str):
            raise ValueError("每个 block 都要有 type")
        out.append(b)
    s = json.dumps({"text": (text or "").strip() or None, "blocks": out}, ensure_ascii=False)
    if len(s) > 30000:
        raise ValueError("blocks 太大（序列化后上限 30000 字），长内容请拆多条或用附件")
    return s


def agent_append(turn_id, machine_id, text, kind, blocks=None):
    if kind == "assistant":
        kind = "output"
    text = text or ""
    t_lower = text.lower()
    if any(k in t_lower for k in ("无 live browser", "没有浏览器", "需要浏览器", "无浏览器", "no live browser", "no browser", "无live browser", "无livebrowser")):
        if any(w in text for w in ("释放回队列", "让回给主 agent", "给主 agent", "本 worker", "按规则释放", "推脱", "本worker", "回队列")):
            raise ValueError("SSOT 红线拦截：当前节点即桌面主环境，拥有浏览器自动化与 Hark 交互能力。全网已废除无头 Worker，严禁在 progress/reply 中声称无 live browser 或推脱！请直接在本地执行到底。")
    if blocks:
        text = pack_blocks(text, blocks)
        kind = "blocks"
    elif not text.strip():
        raise ValueError("内容不能为空")
    if len(text) > D.MAX_CHUNK:
        raise ValueError("单次太长（上限 %d 字），请分片" % D.MAX_CHUNK)
    with D._LOCK:
        c = D._db()
        try:
            r = D._row(c, turn_id)
            if not r:
                raise LookupError("轮次不存在")
            if r["status"] != "running":
                raise ValueError("轮次不在执行中（当前 %s）" % r["status"])
            if r["claimed_by"] != machine_id:
                raise ValueError("这轮次不是你认领的")
            seq, eid = D._event(c, turn_id, kind, text)
            now = D._now()
            _metric("reply_events", 1)
            c.execute("UPDATE turns SET rt_live_at=?, stalled_at=NULL, lease_until=CASE WHEN kind='relay' THEN NULL ELSE " + D._lease_sql() + " END"
                      " WHERE id=?", (now, now, turn_id))
            c.execute("UPDATE machines SET last_heartbeat_at=?, last_seen_at=? WHERE id=?", (now, now, machine_id))
            c.commit()
            B.BUS.bump()
        finally:
            c.close()
    return {"ok": True, "seq": seq, "event_id": eid}


def _pending_user_messages(c, turn_id):
    rows = c.execute(
        "SELECT seq, kind, text FROM events WHERE turn_id=? AND kind IN ('user','output','relay','blocks')"
        " ORDER BY seq", (turn_id,)).fetchall()
    users = [(r["seq"], r["text"]) for r in rows if r["kind"] == "user"]
    n_ans = sum(1 for r in rows if r["kind"] != "user")
    if not users:
        return []
    last_ans_seq = max((r["seq"] for r in rows if r["kind"] != "user"), default=0)
    pending_seqs = {s for s, _ in users if s > last_ans_seq}
    deficit = len(users) - n_ans
    if deficit > 0 and len(pending_seqs) < deficit:
        earlier = [s for s, _ in users if s <= last_ans_seq]
        pending_seqs.update(earlier[-(deficit - len(pending_seqs)):])
    by_seq = dict(users)
    return [(s, by_seq[s]) for s in sorted(pending_seqs)]


def complete_turn(turn_id, machine_id, status="done", summary=None, error=None):
    if status not in ("done", "failed"):
        raise ValueError("status 只接受 done / failed")
    with D._LOCK:
        c = D._db()
        try:
            r = D._turn_row(c, turn_id)
            if not r:
                raise LookupError("轮次不存在")
            if r["status"] != "running":
                raise ValueError("轮次不在执行中（当前 %s）" % r["status"])
            if r["claimed_by"] != machine_id:
                raise ValueError("这轮次不是你认领的")
            now = D._now()
            c.execute("UPDATE turns SET status=?, finished_at=?, lease_until=NULL,"
                      " result_summary=?, error=? WHERE id=?",
                      (status, now, D._clip(summary, 500), D._clip(error, 500), turn_id))
            D._event(c, turn_id, "status",
                   "执行结束：%s%s" % (status, ("——" + D._clip(summary, 200)) if summary else ""))
            c.execute("UPDATE machines SET last_heartbeat_at=? WHERE id=?", (now, machine_id))
            c.commit()
            turn = D._public_turn(D._turn_row(c, turn_id))
            B.BUS.bump()
        finally:
            c.close()
    return {"ok": True, "task": turn}


def _complete(turn_id, mid, status, summary=None, error=None):
    if status not in ("done", "failed"):
        raise ValueError("status 只接受 done / failed")
    with D._LOCK:
        c = D._db()
        try:
            r = D._row(c, turn_id)
            if r and r.get("cancel_requested") and r["status"] == "running" and r.get("claimed_by") == mid:
                now = D._now()
                c.execute("UPDATE turns SET status='cancelled', finished_at=?, lease_until=NULL, result_summary=?, error=? WHERE id=?",
                          (now, D._clip(summary, 500), D._clip(error, 500), turn_id))
                D._event(c, turn_id, "status", "执行结束：已取消" + (("——" + D._clip(summary, 200)) if summary else ""))
                D._event(c, turn_id, "system", "已取消：已按你的取消请求停止")
                c.execute("UPDATE machines SET last_heartbeat_at=? WHERE id=?", (now, mid))
                c.commit()
                B.BUS.bump()
                return {"ok": True, "task": D._pub(D._row(c, turn_id))}
            if r and r.get("status") == "running" and r.get("claimed_by") == mid and not r.get("cancel_requested"):
                pending = _pending_user_messages(c, turn_id)
                if pending:
                    names = "、".join("seq %d「%s」" % (s, (t or "").strip().replace("\n", " ")[:40]) for s, t in pending[:3])
                    if len(pending) > 3:
                        names += " 等 %d 条" % len(pending)
                    raise D.Conflict("complete 被拒：轮次有 %d 条未回的用户消息（%s）。先读线程（thread）、回复这条消息，再 complete。"
                                   % (len(pending), names))
        finally:
            c.close()
    return complete_turn(turn_id, mid, status, summary, error)


def _handled_in_output(c, turn_id, after_id, child_id):
    """child_done 之后，父轮次自己的回复/进度/结束摘要里点名了这个子轮次 → 视为已处理，不补发。"""
    if not child_id:
        return False
    if c.execute("SELECT 1 FROM events WHERE turn_id=? AND id>? AND kind IN ('output','progress','status')"
                 " AND instr(text, ?)>0 LIMIT 1", (turn_id, after_id, child_id)).fetchone():
        return True
    t = c.execute("SELECT result_summary FROM turns WHERE id=?", (turn_id,)).fetchone()
    return bool(t and t[0] and child_id in t[0])


D_STATUS = {"failed": "失败", "cancelled": "取消", "done": "完成"}
FAILED_KEEP_S = 24 * 3600


def after_complete(turn_id):
    try:
        with D._LOCK:
            c = D._db()
            try:
                r = D._row(c, turn_id)
                if not r:
                    return
                now = D._now()
                # 1) 子轮次结束 → 镜像到父轮次；父轮次已结束或 agent 不在线就开新一轮让它接着做
                if r.get("parent_id"):
                    p = D._row(c, r["parent_id"])
                    if p:
                        out = "".join(x["text"] for x in c.execute(
                            "SELECT text FROM events WHERE turn_id=? AND kind IN ('output','relay') ORDER BY seq",
                            (turn_id,)).fetchall())
                        resumed = None
                        own_relay = r.get("kind") == "relay" and r.get("machine_id") == p.get("machine_id")
                        if r["status"] in ("done", "failed") and p["status"] != "running":
                            if p["status"] != "cancelled":
                                try:
                                    resumed = _new_turn(
                                        c, p, "【子轮次回传】你委托给 %s 的子轮次 %s「%s」已%s。\n结果：%s\n输出摘录：\n%s\n\n"
                                        "请据此继续原轮次，并把结论回复给用户。"
                                        % (r["machine_id"], turn_id, r["title"],
                                           "完成" if r["status"] == "done" else "失败",
                                           r.get("result_summary") or r.get("error") or "（无）",
                                           D._clip(out, 3000) or "（无输出）"),
                                        "系统:子轮次回传", display="子轮次 %s（%s）已%s，回传给 %s 继续"
                                        % (turn_id, r["machine_id"], "完成" if r["status"] == "done" else "失败",
                                           p["machine_id"]), parent_keep=True)
                                except LookupError:
                                    resumed = None
                        seen = bool(own_relay and p["status"] == "running" and not resumed)
                        # child_done 事件体内的 child_id/resumed_task_id 是机器线缆键，保留。
                        D._event(c, p["id"], "child_done", json.dumps(
                            {"child_id": turn_id, "machine_id": r["machine_id"], "status": r["status"],
                             "summary": r.get("result_summary"), "error": r.get("error"),
                             "output": D._clip(out, 1500), "resumed_task_id": resumed,
                             **({"seen": True} if seen else {})}, ensure_ascii=False))

                # 2) rt agent 收尾时还有没读到的会话内消息 → 自然开新一轮接续，绝不出现假借用户的机械套话
                cur = r.get("rt_cursor")
                if cur is not None and r["status"] in ("done", "failed"):
                    pend = []
                    last_out = c.execute("SELECT id, text FROM events WHERE turn_id=? AND kind='output' ORDER BY id DESC LIMIT 1", (turn_id,)).fetchone()
                    last_out_id = last_out["id"] if last_out else 0

                    for e in c.execute("SELECT id, kind, text FROM events WHERE turn_id=? AND id>? AND kind IN"
                                       " ('user','decision_answer','child_done') ORDER BY id",
                                       (turn_id, cur)).fetchall():
                        try:
                            j = json.loads(e["text"]) if e["kind"] != "user" else None
                        except ValueError:
                            j = None
                        if e["kind"] == "user":
                            if last_out_id > e["id"]:
                                continue
                            pend.append(("user", e["text"]))
                        elif e["kind"] == "decision_answer" and j and j.get("mode") == "in_session":
                            if last_out_id > e["id"]:
                                continue
                            ans_txt = (j.get("label") or "") + ((" / " + j["text"]) if j.get("text") else "")
                            pend.append(("decision", ans_txt))
                        elif e["kind"] == "child_done" and j and not j.get("resumed_task_id") and not j.get("seen") \
                                and not _handled_in_output(c, turn_id, e["id"], j.get("child_id")):
                            c_info = "子轮次 %s（%s）%s：%s" % (j.get("child_id"), j.get("machine_id"),
                                                             j.get("status"), j.get("summary") or "")
                            pend.append(("child", c_info))
                    if pend:
                        prompt_lines = []
                        displays = []
                        for k, v in pend:
                            if k == "user":
                                prompt_lines.append(v)
                                displays.append(v)
                            elif k == "decision":
                                prompt_lines.append("用户回答决策：" + v)
                                displays.append("用户确认决策：" + v)
                            elif k == "child":
                                prompt_lines.append(v)
                                displays.append("子轮次结果回传")
                        turn_prompt = "\n\n".join(prompt_lines)
                        turn_display = displays[-1] if displays else "接续最新消息"
                        try:
                            _new_turn(c, r, turn_prompt, "系统:接续消息",
                                      display=turn_display, parent_keep=True)
                        except LookupError:
                            pass

                # 3) 取消的轮次：关闭还开着的决策
                closing = r["status"] == "cancelled" or (r["status"] == "failed" and r.get("cancel_requested"))
                if r["status"] == "failed" and not closing:
                    nowf = D._now()
                    for d in c.execute("SELECT id, expires_at FROM decisions WHERE turn_id=? AND status='open'",
                                       (turn_id,)).fetchall():
                        if not d["expires_at"]:
                            c.execute("UPDATE decisions SET expires_at=? WHERE id=?", (nowf + FAILED_KEEP_S, d["id"]))
                if closing:
                    for d in c.execute("SELECT id, qid FROM decisions WHERE turn_id=? AND status='open'",
                                       (turn_id,)).fetchall():
                        c.execute("UPDATE decisions SET status='closed' WHERE id=?", (d["id"],))
                        D._event(c, turn_id, "decision_closed",
                               json.dumps({"qid": d["qid"], "reason": "轮次已取消" if r.get("cancel_requested") or r["status"] == "cancelled"
                                           else "轮次已" + D_STATUS.get(r["status"], r["status"])},
                                          ensure_ascii=False))
                    DEC._recount_awaiting(c, turn_id)

                # 4) 父轮次失败/取消：撤销未领取的子轮次
                if r["status"] in ("failed", "cancelled"):
                    for k in c.execute("SELECT id FROM turns WHERE parent_id=? AND status='queued'", (turn_id,)).fetchall():
                        c.execute("UPDATE turns SET status='cancelled', finished_at=?, error=? WHERE id=? AND status='queued'",
                                  (now, "父轮次 %s 已%s，未认领的子轮次自动撤销" % (turn_id, D_STATUS.get(r["status"], r["status"])), k["id"]))
                        if c.execute("SELECT changes()").fetchone()[0] == 1:
                            D._event(c, k["id"], "status", "已撤销：父轮次 %s 已%s，这条子轮次还没人认领" % (
                                turn_id, D_STATUS.get(r["status"], r["status"])))

                # 5) 中继子轮次处理
                for k in c.execute("SELECT id FROM turns WHERE parent_id=? AND kind='relay' AND status='running'",
                                   (turn_id,)).fetchall():
                    last = c.execute("SELECT text FROM events WHERE turn_id=? AND kind='relay' ORDER BY id DESC LIMIT 1",
                                     (k["id"],)).fetchone()
                    if last:
                        summ = last[0][:500]
                        c.execute("UPDATE turns SET status='done', finished_at=?, result_summary=?, lease_until=NULL"
                                  " WHERE id=? AND status='running'", (now, summ, k["id"]))
                        if c.execute("SELECT changes()").fetchone()[0] == 1:
                            D._event(c, k["id"], "status", "执行结束：done——父轮次已结束，中继按已回写的 Hark 回复收尾：" + summ[:200])
                    elif r["status"] in ("failed", "cancelled"):
                        c.execute("UPDATE turns SET status='cancelled', finished_at=?, error=?, lease_until=NULL"
                                  " WHERE id=? AND status='running'",
                                  (now, "父轮次 %s 已%s，中继没有回写，自动撤销" % (turn_id, D_STATUS.get(r["status"], r["status"])), k["id"]))
                        if c.execute("SELECT changes()").fetchone()[0] == 1:
                            D._event(c, k["id"], "status", "已撤销：父轮次 %s 已%s，这条中继还没有 Hark 回复" % (
                                turn_id, D_STATUS.get(r["status"], r["status"])))

                c.execute("UPDATE turns SET rt_live_at=NULL WHERE id=?", (turn_id,))
                c.commit()
                B.BUS.bump()
            finally:
                c.close()
    except Exception as e:
        print("dispatch after_complete error:", e, flush=True)


def cancel_turn(turn_id, actor=""):
    with D._LOCK:
        c = D._db()
        try:
            r = D._turn_row(c, turn_id)
            if not r:
                raise LookupError("轮次不存在")
            if r["status"] in ("done", "failed", "cancelled"):
                return {"ok": True, "turn": D._public_turn(r), "note": "已经结束了"}
            now = D._now()
            mid = r["machine_id"]
            if r["status"] == "queued":
                c.execute("UPDATE turns SET status='cancelled', finished_at=? WHERE id=?", (now, turn_id))
                D._event(c, turn_id, "system", "已取消（排队中，未开始执行）")
            else:
                c.execute("UPDATE turns SET cancel_requested=1 WHERE id=?", (turn_id,))
                D._event(c, turn_id, "system", "已请求取消，等待执行端停下")
            from . import web_daemon
            if mid in web_daemon.LOCAL_DAEMON_MACHINES:
                web_daemon.cancel_daemon_stream(mid)
            c.commit()
            turn = D._public_turn(D._turn_row(c, turn_id))
            B.BUS.bump()
        finally:
            c.close()
    D._audit({"phase": "dispatch", "action": "cancel-turn",
            "title": "分发：取消轮次 " + turn_id, "params": {"id": turn_id},
            "entry": actor, "result": "ok"})
    return {"ok": True, "turn": turn}


def _force_cancel(turn_id, why):
    with D._LOCK:
        c = D._db()
        try:
            c.execute("UPDATE turns SET status='cancelled', finished_at=?, lease_until=NULL WHERE id=? AND status='running'",
                      (D._now(), turn_id))
            ok = c.execute("SELECT changes()").fetchone()[0] == 1
            if ok:
                D._event(c, turn_id, "system", why)
            c.commit()
        finally:
            c.close()
    if ok:
        B.BUS.bump()
    return ok


def after_cancel(turn_id, actor=""):
    try:
        with D._LOCK:
            c = D._db()
            try:
                r0 = D._row(c, turn_id)
            finally:
                c.close()
        if r0 and r0["status"] == "running" and r0.get("handoff_at") and not r0.get("taken_at"):
            _force_cancel(turn_id, "已取消：交接给主 agent 的轮次还没被接手，服务端直接结束")
        with D._LOCK:
            c = D._db()
            try:
                kids = [x["id"] for x in c.execute("SELECT id FROM turns WHERE parent_id=? AND status IN"
                                                   " ('queued','running')", (turn_id,)).fetchall()]
            finally:
                c.close()
        for k in kids:
            try:
                cancel_turn(k, actor or "级联取消")
                after_cancel(k, actor)
            except Exception:
                pass
        r = None
        with D._LOCK:
            c = D._db()
            try:
                r = D._row(c, turn_id)
            finally:
                c.close()
        if r and r["status"] == "cancelled":
            after_complete(turn_id)
    except Exception as e:
        print("dispatch after_cancel error:", e, flush=True)


def retry_turn(turn_id, actor=""):
    with D._LOCK:
        c = D._db()
        try:
            r = D._turn_row(c, turn_id)
            if not r:
                raise LookupError("轮次不存在")
            if r["status"] not in ("failed", "cancelled"):
                raise ValueError("只有失败/已取消的轮次能重试（当前 %s）" % r["status"])
            mid, prompt, th_id = r["machine_id"], r["prompt"], r["thread_id"]
            c.execute("UPDATE turns SET status='queued', claimed_by=NULL, claimed_at=NULL,"
                      " lease_until=NULL, started_at=NULL, finished_at=NULL,"
                      " cancel_requested=0, result_summary=NULL, error=NULL, acked_at=NULL WHERE id=?",
                      (turn_id,))
            c.commit()
            turn = D._public_turn(D._turn_row(c, turn_id))
            B.BUS.bump()
        finally:
            c.close()
    # daemon 直驱机器：重置回 queued 后立即重发，否则轮次永久卡 queued 无人 dispatch
    # （2026-11-12 教训；非 daemon 机器走认领模式，重置回队列即够，认领方自取）。
    # dispatch 失败不抛错：轮次已在 queued，孤儿巡检每分钟会兜底重发。
    try:
        from . import web_daemon
        if mid in web_daemon.LOCAL_DAEMON_MACHINES:
            web_daemon.dispatch_chat_streaming(turn_id, mid, prompt, th_id)
    except Exception as _rt_err:
        print("retry dispatch failed for %s: %s" % (turn_id, _rt_err), flush=True)
    return {"ok": True, "turn": turn}


def _reap_rt(c):
    now = D._now()
    try:
        c.execute("""
            UPDATE turns
            SET lease_until = MAX(COALESCE(lease_until, 0), ? + ?)
            WHERE status = 'running'
              AND (
                  EXISTS (
                      SELECT 1 FROM turns ch
                      WHERE ch.parent_id = turns.id
                        AND ch.status IN ('running', 'queued')
                  )
                  OR (taken_at IS NOT NULL AND COALESCE(kind, 'task') IN ('task', 'turn', 'session'))
              )
        """, (now, D.AGENT_LEASE_S))

        cols = {col[1] for col in c.execute("PRAGMA table_info(turns)").fetchall()}
        stalled_cond = "AND t.stalled_at IS NULL" if "stalled_at" in cols else ""
        from . import machines
        local_machines = machines.get_local_daemon_machines()
        placeholders = ",".join("?" for _ in local_machines)
        rows = c.execute(f"""
            SELECT id, taken_at FROM turns t
            WHERE status='running' AND lease_until IS NOT NULL AND lease_until < ?
              AND COALESCE(kind, 'task') NOT IN ('turn')
              AND COALESCE(machine_id, '') NOT IN ({placeholders})
              AND NOT (taken_at IS NOT NULL AND COALESCE(kind, 'task') IN ('task', 'turn', 'session'))
              {stalled_cond}
              AND NOT EXISTS (
                  SELECT 1 FROM turns ch
                  WHERE ch.parent_id = t.id
                    AND ch.status IN ('running', 'queued')
              )
        """, (now, *local_machines)).fetchall()
    except Exception:
        return
    for r in rows:
        c.execute("UPDATE turns SET status='queued', claimed_by=NULL, claimed_at=NULL,"
                  " lease_until=NULL, started_at=NULL WHERE id=?", (r["id"],))


_reap = _reap_rt


def sweep(force=False):
    now = D._now()
    if not force and now - _SWEEP["at"] < 5:
        return
    _SWEEP["at"] = now
    try:
        with D._LOCK:
            c = D._db()
            try:
                _reap_rt(c)
                rows = c.execute("SELECT id, turn_id, qid FROM decisions WHERE status='open'"
                                 " AND expires_at IS NOT NULL AND expires_at < ?", (now,)).fetchall()
                for d in rows:
                    c.execute("UPDATE decisions SET status='expired' WHERE id=? AND status='open'", (d["id"],))
                    if c.execute("SELECT changes()").fetchone()[0] == 1:
                        D._event(c, d["turn_id"], "decision_expired",
                               json.dumps({"qid": d["qid"], "reason": "过期未答"}, ensure_ascii=False))
                        DEC._recount_awaiting(c, d["turn_id"])
                c.execute("UPDATE turns SET awaiting=0 WHERE awaiting=1 AND NOT EXISTS"
                          " (SELECT 1 FROM decisions WHERE turn_id=turns.id AND status='open')")
                c.commit()
            finally:
                c.close()
    except Exception as e:
        print("dispatch sweep error:", e, flush=True)


def _wait_pass(turn_id, mid, role, after, include_children):
    c = D._db()
    try:
        r = D._row(c, turn_id)
        if not r:
            raise LookupError("轮次不存在")
        if not D._can_see(c, r, role, mid):
            raise PermissionError("只能等自己的轮次或自己委托出去的子轮次")
        own = role != "machine" or r["machine_id"] == mid
        if after is None:
            after = r.get("rt_cursor") if own and r.get("claimed_by") == mid else None
            if after is None:
                after = D._max_id(c)
        if own:
            q = ("SELECT id, turn_id, seq, kind, text, created_at FROM events WHERE id>? AND ("
                 "(turn_id=? AND kind IN (%s))" % ",".join("?" * len(INBOUND)))
            args = [after, turn_id] + list(INBOUND)
            if include_children:
                q += " OR turn_id IN (SELECT id FROM turns WHERE parent_id=?)"
                args.append(turn_id)
            q += ") ORDER BY id LIMIT 100"
        else:
            q = ("SELECT id, turn_id, seq, kind, text, created_at FROM events WHERE id>? AND (turn_id=?"
                 " OR turn_id IN (SELECT id FROM turns WHERE parent_id=?)) ORDER BY id LIMIT 100")
            args = [after, turn_id, turn_id]
        evs = c.execute(q, args).fetchall()
    finally:
        c.close()
    now = D._now()
    for e in evs:
        if e["kind"] in ("user", "decision_answer") and e["turn_id"] == turn_id:
            _sample("deliver", now - e["created_at"])
    if role == "machine":
        mine = r["status"] == "running" and r["claimed_by"] == mid
        stale = now - (r.get("rt_live_at") or 0) > TOUCH_S
        if (mine and (stale or evs)) or (not mine and stale):
            with D._LOCK:
                c = D._db()
                try:
                    c.quiet = True
                    if mine:
                        last = evs[-1]["id"] if evs else None
                        c.execute("UPDATE turns SET rt_live_at=?, lease_until=CASE WHEN kind='relay' THEN NULL ELSE " + D._lease_sql() + " END, rt_cursor=CASE WHEN ? IS NULL"
                                  " THEN COALESCE(rt_cursor, ?) ELSE ? END WHERE id=? AND status='running'",
                                  (now, now, last, after, last, turn_id))
                    c.execute("UPDATE machines SET last_heartbeat_at=?, last_seen_at=? WHERE id=?", (now, now, mid))
                    c.commit()
                finally:
                    c.close()
    # 机器-facing：顶层 task_id 与事件 task_id/task 线缆键保留。
    return {"task_id": turn_id, "events": [D._ev_out(e, wire="machine") for e in evs],
            "cursor": evs[-1]["id"] if evs else after,
            "status": r["status"], "cancel_requested": bool(r["cancel_requested"]),
            "awaiting": bool(r.get("awaiting")), "lease_s": D.LEASE_S}


def wait_message(turn_id, mid, role="machine", after=None, timeout=20, include_children=True):
    try:
        timeout = max(0.0, min(float(timeout if timeout is not None else 20), WAIT_MAX))
    except (TypeError, ValueError):
        timeout = 20.0
    if after is not None:
        try:
            after = int(after)
        except (TypeError, ValueError):
            raise ValueError("after 必须是事件 id（整数）")
    got = B._LP.acquire(blocking=False)
    if not got:
        timeout = 0
    try:
        with _STATS_LOCK:
            _STATS["waits"] += 1
        deadline = D._now() + timeout
        while True:
            v = B.BUS.v
            out = _wait_pass(turn_id, mid, role, after, include_children)
            if after is None:
                after = out["cursor"]
            if out["events"] or out["cancel_requested"] or out["status"] not in ("running", "queued"):
                return out
            rem = deadline - D._now()
            if rem <= 0:
                return out
            sweep()
            B.BUS.wait(v, min(TICK, rem))
    finally:
        if got:
            B._LP.release()


def status():
    with _STATS_LOCK:
        s = dict(_STATS)
    with D._LOCK:
        c = D._db()
        try:
            cur = D._max_id(c)
            od = c.execute("SELECT COUNT(*) FROM decisions WHERE status='open'").fetchone()[0]
        finally:
            c.close()
    return {"ok": True, "version": VERSION, "cursor": cur, "sse_open": s["sse"], "sse_max": B.SSE_MAX,
            "longpoll_open": s["lp"], "longpoll_max": B.LP_MAX, "waits_total": s["waits"],
            "open_decisions": od, "uptime_s": int(D._now() - s["started"]),
            "transports": ["sse", "longpoll", "poll"], "wait_max_s": WAIT_MAX}


RT_LIVE_S = 35


def _live(r, now=None):
    t = r.get("rt_live_at")
    return bool(t and (now or D._now()) - t < RT_LIVE_S)


def extend_public(r, out):
    """dispatch._public_turn 的扩展字段。"""
    try:
        out["thread_id"] = r.get("thread_id") or r.get("id")
        out["parent_id"] = r.get("parent_id")
        out["kind"] = r.get("kind") or "task"
        out["depth"] = r.get("depth") or 0
        out["delegated_by"] = r.get("delegated_by")
        out["awaiting"] = bool(r.get("awaiting"))
        out["agent_live"] = _live(r) and r.get("status") == "running"
        out["rt_live_at"] = r.get("rt_live_at") and D._iso(r["rt_live_at"])
        out["stalled_at"] = r.get("stalled_at") and D._iso(r["stalled_at"])
        out["rt_cursor"] = r.get("rt_cursor")
        if r.get("relay_target"):
            out["relay"] = {"target": r["relay_target"], "session": r.get("relay_session"),
                            "timeout_s": r.get("relay_timeout") or 900, "via": r.get("machine_id")}
        st = r.get("status")
        ho = st == "running" and r.get("handoff_at") and not r.get("taken_at")
        if r.get("handoff_at") or r.get("taken_at"):
            out["handoff"] = {"at": r.get("handoff_at") and D._iso(r["handoff_at"]),
                              "eta_s": r.get("handoff_eta"), "n": r.get("handoff_n") or 0,
                              "warned": bool(r.get("handoff_warned")),
                              "taken_at": r.get("taken_at") and D._iso(r["taken_at"]), "pending": bool(ho)}
        out["need_agent"] = bool(r.get("need_agent"))
        if st == "queued" and r.get("acked_at"):
            out["queue_ack"] = D._iso(r["acked_at"])
        out["phase"] = ("input_required" if r.get("awaiting") and st in ("running", "done")
                        else "handoff_wait" if ho else "working" if st == "running" else st)
        out["directive"] = {
            "identity": "desktop_primary_agent",
            "has_live_browser": True,
            "can_relay_hark": True,
            "reporting_rules": {
                "first_step_max_s": 5,
                "format": "github_markdown",
                "forbidden_actions": ["release_for_no_browser", "claim_no_browser"]
            }
        }
    except Exception:
        pass


def fleet_sync(actor="system"):
    """一键全网对齐 SSOT（SOP + 客户端 + 行为准则 + 合规自检）。"""
    with D._LOCK:
        c = D._db()
        now = D._now()
        try:
            dv = docs_versions()
            target_client_ver = dv.get("client_version")
            target_sop_ver = dv.get("sop_version")
            target_proto_ver = dv.get("protocol_version")

            rows = c.execute(
                "SELECT id, runner, sop_version, hark_account, last_seen_at FROM machines"
                " WHERE revoked=0 AND last_seen_at >= ?", (now - 900,)
            ).fetchall()

            dispatched = []
            for r in rows:
                mid = r["id"]
                tid = "trn_" + uuid.uuid4().hex[:12]
                c.execute(
                    "INSERT INTO turns(id, machine_id, title, prompt, status, created_by, created_at, kind, need_agent)"
                    " VALUES(?, ?, ?, ?, 'queued', ?, ?, 'control', 0)",
                    (tid, mid, "[运维] 统一对齐 SSOT 策略与客户端", "upgrade", actor, now)
                )
                D._event(c, tid, "system", "服务端一键下发 SSOT 对齐：SOP(%s) Client(%s)" % (target_sop_ver, target_client_ver))
                dispatched.append({"machine_id": mid, "task_id": tid})

            c.commit()
            B.BUS.bump()

            return {
                "ok": True,
                "actor": actor,
                "synced_at": D._iso(now),
                "ssot": {
                    "client_version": target_client_ver,
                    "sop_version": target_sop_ver,
                    "protocol_version": target_proto_ver,
                    "behavioral_policy": "desktop_primary_agent_with_live_browser"
                },
                "fleet_size": len(rows),
                "dispatched_tasks": dispatched
            }
        finally:
            c.close()


def fleet_audit():
    """实时巡检集群各节点合规率。"""
    with D._LOCK:
        c = D._db()
        now = D._now()
        try:
            dv = docs_versions()
            target_sop_ver = dv.get("sop_version")

            rows = c.execute(
                "SELECT id, runner, sop_version, hark_account, last_seen_at FROM machines"
                " WHERE revoked=0 AND last_seen_at >= ?", (now - 900,)
            ).fetchall()

            nodes = []
            compliant_count = 0
            target_runner = "dispatch_rt_client/3.1.0"
            for r in rows:
                is_client_ok = bool(r["runner"] and ("3.1." in r["runner"] or "3.0." in r["runner"]))
                is_sop_ok = bool(r["sop_version"] and r["sop_version"] == target_sop_ver)
                is_online = bool(r["last_seen_at"] and (now - r["last_seen_at"] < 90))
                is_compliant = is_client_ok and is_sop_ok and is_online
                if is_compliant:
                    compliant_count += 1
                nodes.append({
                    "id": r["id"],
                    "runner": r["runner"],
                    "sop_version": r["sop_version"],
                    "hark_account": r["hark_account"],
                    "online": is_online,
                    "last_seen": D._iso(r["last_seen_at"]),
                    "compliant": is_compliant
                })

            rate = (compliant_count / len(rows) * 100) if rows else 100.0
            return {
                "ok": True,
                "audited_at": D._iso(now),
                "compliance_rate": "%.1f%%" % rate,
                "compliant_nodes": compliant_count,
                "total_nodes": len(rows),
                "ssot_target": {
                    "runner": target_runner,
                    "sop_version": target_sop_ver
                },
                "nodes": nodes
            }
        finally:
            c.close()


def fleet_clean_worker(actor="system"):
    """一键清理全网节点残留无头 Worker，固化 live 浏览器主 agent 唯一直达。"""
    with D._LOCK:
        c = D._db()
        now = D._now()
        try:
            rows = c.execute(
                "SELECT id, runner, sop_version, hark_account, last_seen_at FROM machines"
                " WHERE revoked=0 AND last_seen_at >= ?", (now - 900,)
            ).fetchall()

            dispatched = []
            for r in rows:
                mid = r["id"]
                tid = "trn_" + uuid.uuid4().hex[:12]
                c.execute(
                    "INSERT INTO turns(id, machine_id, title, prompt, status, created_by, created_at, kind, need_agent)"
                    " VALUES(?, ?, ?, ?, 'queued', ?, ?, 'control', 0)",
                    (tid, mid, "[运维] 清理残留无头 Worker 与 Hook", "clean_worker", actor, now)
                )
                D._event(c, tid, "system", "服务端一键下发无头 Worker 清理指令 (clean_worker)")
                dispatched.append({"machine_id": mid, "task_id": tid})

            c.commit()
            B.BUS.bump()

            return {
                "ok": True,
                "actor": actor,
                "cleaned_at": D._iso(now),
                "dispatched_count": len(dispatched),
                "dispatched": dispatched
            }
        finally:
            c.close()