#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""web-auto 常驻守护服务 (Daemon)

基于 FastAPI + Uvicorn + Patchright 构建的 7x24 常驻自动化控制器。
提供本地 HTTP / SSE 接口，实现零冷启动、真·毫秒级 DOM 逐字流式返回与实时画中画视口快照。
端口：127.0.0.1:8920
"""
import asyncio
import contextvars
import json
import hashlib
import hmac
import logging
import os
import queue
import re
import secrets
import sqlite3
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Optional, List, Dict, Any, Tuple

from fastapi import FastAPI, HTTPException, Request, Response, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel
import uvicorn

# 确保能正确导入同目录的 web_client / mesee_client
CUR_DIR = os.path.dirname(os.path.abspath(__file__))
if CUR_DIR not in sys.path:
    sys.path.insert(0, CUR_DIR)

try:
    from web_client import WebClient as MeseeClient
    from web_client.biometrics import BiometricMotor
    from web_client.dom import is_approval_button_text, normalize_user_text
    from web_client.models import Message, SidebarStatus, SessionState
except ImportError:
    from mesee_client import MeseeClient
    from mesee_client.biometrics import BiometricMotor
    from mesee_client.dom import is_approval_button_text, normalize_user_text
    from mesee_client.models import Message, SidebarStatus, SessionState

# v2 §2.6 追踪：每条发送一个 trace_id（tr_<16 hex>），从面板经网关传到这里，
# 再跟每条日志与每个 SSE 事件走。ContextVar 只在同请求任务内有效；
# run_in_executor 的生产者线程不继承，必须在线程入口显式 set（见 chat_stream）。
TRACE_ID_CTX: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "web_auto_trace_id", default=None)
TRACE_MACHINE_CTX: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "web_auto_trace_machine", default=None)


class _TraceLogFilter(logging.Filter):
    """给每条日志记录注入 [trace_id] [machine]（v2 §2.6.2 冻结格式）；
    未设置时填 "-"。挂在 root handler 上，daemon 与 web_client 的日志都经过。"""

    def filter(self, record):
        record.trace_id = TRACE_ID_CTX.get() or "-"
        record.machine = TRACE_MACHINE_CTX.get() or "-"
        return True


logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s [%(trace_id)s] [%(machine)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
for _h in logging.getLogger().handlers:
    _h.addFilter(_TraceLogFilter())
logger = logging.getLogger("web_auto_daemon")

HOST = "127.0.0.1"
PORT = 8920

# SSE 心跳：/api/chat 排队等锁 / 等流事件时，每隔这么多秒发一条 SSE 注释（`: ping`），
# 防止 SSH 隧道/代理因长时间无字节切断连接。注释行不进 JSON 解析，对现有客户端透明
# （bridge send.py 与面板 livePipe.ts 都只处理 `data:` 行）。
# 可用环境变量 WEB_AUTO_SSE_HEARTBEAT_SEC 调整；下限 1 秒，避免 0 导致空转。
SSE_HEARTBEAT_SEC = max(1.0, float(os.environ.get("WEB_AUTO_SSE_HEARTBEAT_SEC", "25")))

# 多账号常驻实例池、线程池与会话排队锁
clients: Dict[str, MeseeClient] = {}
client: Optional[MeseeClient] = None
client_locks: Dict[str, asyncio.Lock] = {}
account_executors: Dict[str, ThreadPoolExecutor] = {}
active_abort_events: Dict[str, threading.Event] = {}
_account_birth_time: Dict[str, float] = {}
_account_last_active: Dict[str, float] = {}

IDLE_RECYCLE_SEC = float(os.environ.get("WEB_AUTO_IDLE_RECYCLE_SEC", "7200"))

# 挂载失败自动重试（P1-1，2026-11-17）：预热验证失败的账号不再静默死态——
# 失败标记（client._mount_ok=False + _mount_failed_at）在 /api/accounts 与
# /api/health 可见；后台循环在冷却后自动 recycle（重建客户端即重跑验证，
# 新 client 对象 _mount_checked 自然刷新，无需显式重置）。
# 预算：每小时每账号最多 MOUNT_AUTO_RECYCLE_MAX_PER_HOUR 次；超限后停手，
# 失败状态继续可见、每轮失败只记一次 warning。设为 0 关闭自动重试。
MOUNT_AUTO_RECYCLE_MAX_PER_HOUR = int(os.environ.get("WEB_AUTO_MOUNT_RECYCLE_MAX_PER_HOUR", "2"))
MOUNT_RETRY_MIN_DELAY_SEC = float(os.environ.get("WEB_AUTO_MOUNT_RETRY_DELAY_SEC", "60"))
_mount_retry_attempts: Dict[str, List[float]] = {}  # acc -> 自动 recycle 时间戳（1 小时窗口内）
_mount_exhausted_logged: Dict[str, float] = {}  # acc -> 已记过"预算耗尽"的 failed_at（每轮失败只记一次）

# 跳过预热的账号（环境变量 WEB_AUTO_SKIP_WARMUP，逗号分隔，大小写不敏感）：
# 已迁移到其他机器（InstaBox）的账号不在本 daemon 预热，避免重启后重复拉起
# 浏览器。留空 = 全部预热（旧行为）。252 上由 systemd drop-in 设定本变量。
SKIP_WARMUP_ACCOUNTS = frozenset(
    a.strip().lower()
    for a in os.environ.get("WEB_AUTO_SKIP_WARMUP", "").split(",")
    if a.strip()
)

# -----------------------------------------------------------------------------
# v2-core (A1) 冻结超时表（v2-design §2.2.2 / 附录 A）
#   数字是冻结接口的一部分：改一个数就要同步改故障矩阵（§2.8）。环境变量只供
#   测试注入短超时，生产一律用默认值。
# -----------------------------------------------------------------------------
LOCK_WAIT_SEC = float(os.environ.get("WEB_AUTO_LOCK_WAIT_SEC", "60"))
COLD_START_SEC = float(os.environ.get("WEB_AUTO_COLD_START_SEC", "60"))
COLD_START_PROGRESS_SEC = float(os.environ.get("WEB_AUTO_COLD_START_PROGRESS_SEC", "5"))
CLICK_VERIFY_SEC = float(os.environ.get("WEB_AUTO_CLICK_VERIFY_SEC", "10"))
CLICK_VERIFY_POLL_SEC = 0.5
# 轮次状态内存上限：每机最多保留这么多轮（活跃轮次永不淘汰，见 _turn_create）。
TURN_STORE_MAX_PER_MACHINE = 50

# 本进程启动纪元与构建指纹（/api/health 用；网关靠 epoch 变化发现 daemon 重启过）。
DAEMON_EPOCH = str(uuid.uuid4())
DAEMON_BOOT_TIME = time.time()


def _compute_build_id() -> str:
    """构建指纹：daemon.py + web_client 核心文件的 md5（前 16 位）。
    箱子间代码漂移靠它在运行时发现（v2 N3；此前无任何版本接口）。"""
    h = hashlib.md5()
    for _rel in ("daemon.py", "web_client/client.py", "web_client/dom.py", "web_client/models.py"):
        try:
            with open(os.path.join(CUR_DIR, _rel), "rb") as _f:
                h.update(_f.read())
        except Exception:
            pass
    return h.hexdigest()[:16]


DAEMON_BUILD = _compute_build_id()
DAEMON_VERSION = "2.0.0-a1"

_TRACE_ID_BAD_CHARS = re.compile(r"[^A-Za-z0-9_\-]")


def new_trace_id() -> str:
    """生成一个 v2 trace id：tr_ + 16 位小写十六进制（§2.6.1）。"""
    return "tr_" + secrets.token_hex(8)


def sanitize_trace_id(value: Optional[str]) -> Optional[str]:
    """外部传来的 trace id 只做标签用：去掉换行与不可见字符防日志注入；
    为空或被掏空时返回 None（调用方再生成一个新的）。"""
    if not value or not isinstance(value, str):
        return None
    v = _TRACE_ID_BAD_CHARS.sub("", value.strip())[:64]
    return v or None


@contextmanager
def _trace_ctx(trace_id: Optional[str], machine: Optional[str]):
    """设置本段代码的 trace 上下文，退出时恢复。"""
    t1 = TRACE_ID_CTX.set(trace_id)
    t2 = TRACE_MACHINE_CTX.set(machine)
    try:
        yield
    finally:
        TRACE_ID_CTX.reset(t1)
        TRACE_MACHINE_CTX.reset(t2)


def _touch_active(account: str) -> None:
    acc = normalize_account(account)
    _account_last_active[acc] = time.time()


def _load_machines_config() -> dict:
    """从 machines.json 加载账号配置 (SSOT)"""
    for p in [
        os.environ.get("DISPATCH_MACHINES_CONFIG"),
        os.path.join(os.path.dirname(CUR_DIR), "config", "machines.json"),
        os.path.join(CUR_DIR, "machines.json"),
        os.path.join(os.path.dirname(CUR_DIR), "dispatch", "machines.json"),
    ]:
        if p and os.path.exists(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    data = json.load(f)
                # 地址外置：machines.json 里 url 写 $MESEE_URL / $HANK_URL，由此处从环境变量解析
                for _m in data.get("machines", []) or []:
                    _u = _m.get("url") or ""
                    if isinstance(_u, str) and _u.startswith("$"):
                        _m["url"] = os.environ.get(_u[1:], "")
                return data
            except Exception as e:
                logger.error(f"加载 machines.json 失败 ({p}): {e}")
    return {}


def _get_machine_config(acc: str) -> Optional[dict]:
    raw = (acc or "").strip().lower()
    for m in _load_machines_config().get("machines", []):
        if m.get("id", "").lower() == raw:
            return m
    return None


def _get_configured_account_ids() -> List[str]:
    return [m["id"] for m in _load_machines_config().get("machines", []) if m.get("id")]


def _warmup_accounts(configured: List[str], skip=None) -> List[str]:
    """启动预热账号列表：配置账号减去跳过集（默认读 WEB_AUTO_SKIP_WARMUP）。

    纯函数：skip 传 None 时用模块常量 SKIP_WARMUP_ACCOUNTS；显式传集合时按
    该集合过滤（供测试用）。比较大小写不敏感，返回顺序与输入一致。
    """
    skip_set = SKIP_WARMUP_ACCOUNTS if skip is None else {a.lower() for a in skip}
    return [a for a in configured if a.lower() not in skip_set]


class AccountMigratedError(Exception):
    """账号已迁移至其他机器：本 daemon 拒绝为其初始化浏览器。

    2026-11-17 09:43 实证：WEB_AUTO_SKIP_WARMUP 只拦启动预热，/api/status
    等 handler 在 peek_client 为空时调 get_client，照样在 252 上拉起已迁移
    账号的浏览器（hark GPU 89% 空转）。用户原则「原创拉了就不能重复拉」——
    跳过名单内的账号，252 上任何路径都不得初始化。
    """

    def __init__(self, account: str):
        self.account = account
        super().__init__(
            f"账号 [{account}] 已迁移至其他机器，不由本 daemon 服务 "
            f"(WEB_AUTO_SKIP_WARMUP)")


def _is_migrated(account: Optional[str] = None) -> bool:
    """该账号是否在跳过名单里：是则本 daemon 不得初始化它。

    复用启动预热同一 env 与同一解析（模块常量 SKIP_WARMUP_ACCOUNTS，
    import 时读 WEB_AUTO_SKIP_WARMUP、逗号分隔、大小写不敏感）；空名单时
    恒 False，行为与改动前完全一致（盒子侧未设该变量，防护是 no-op）。
    回滚某账号到 252 时从名单去掉即解开防护（见 rollback-runbook.md）。
    """
    return normalize_account(account) in SKIP_WARMUP_ACCOUNTS


def _migrated_response(target: str) -> JSONResponse:
    """已迁移账号的统一拒绝响应：409 + 明确说明去向，不要假成功。

    状态码选 409（与本 daemon 当前状态冲突——账号已迁出）：不用 403
    （非权限问题，调用方有权限，只是资源不在这台）；不用 404（账号存在
    且配置里有，只是不由本 daemon 服务）；不用 503（非临时故障，重试
    无意义）。409 在本文件已有先例（/api/chat 重复 client_msg_id）。
    """
    return JSONResponse(status_code=409, content={
        "success": False,
        "machine_id": target,
        "error": "account_migrated",
        "detail": f"账号 [{target}] 已迁移至其他机器 (InstaBox)，不由本 daemon 服务；"
                  f"请走该账号所在机器的 daemon",
    })


def normalize_account(account: Optional[str] = None) -> str:
    default_acc = _load_machines_config().get("default_machine") or "agent-alpha"
    acc = (account or default_acc).strip().lower()
    if acc in ("default", "master-human", "hatch", "agent-alpha-web", "mesee"):
        return default_acc
    return acc


def get_executor(account: str) -> ThreadPoolExecutor:
    acc = normalize_account(account)
    if acc not in account_executors:
        account_executors[acc] = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"pw_{acc}")
    return account_executors[acc]


def reset_executor(account: str) -> ThreadPoolExecutor:
    acc = normalize_account(account)
    if acc in account_executors:
        old_ex = account_executors.pop(acc)
        try:
            old_ex.shutdown(wait=False)
        except Exception:
            pass
    account_executors[acc] = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"pw_{acc}")
    return account_executors[acc]


def get_lock(account: Optional[str] = None) -> asyncio.Lock:
    acc = normalize_account(account)
    if acc not in client_locks:
        client_locks[acc] = asyncio.Lock()
    return client_locks[acc]


HIST_CACHE_DIR = Path(CUR_DIR) / "data" / "hist_cache"


def _save_hist_disk_cache(target: str, msgs: List[Dict[str, Any]]) -> None:
    """持久化聊天历史快照至磁盘，服务重启或预热时提供零等待秒级保底，杜绝 502"""
    try:
        HIST_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        path = HIST_CACHE_DIR / f"{target}.json"
        tmp_path = path.with_suffix(".json.tmp")
        tmp_path.write_text(json.dumps(msgs, ensure_ascii=False), encoding="utf-8")
        tmp_path.replace(path)
    except Exception as e:
        logger.debug(f"[history] 写入持久化快照失败 ({target}): {e}")


def _load_hist_disk_cache(target: str) -> Optional[List[Dict[str, Any]]]:
    """从磁盘读取历史快照"""
    try:
        path = HIST_CACHE_DIR / f"{target}.json"
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return data
    except Exception as e:
        logger.debug(f"[history] 读取持久化快照失败 ({target}): {e}")
    return None


def _dict_to_message(d: Dict[str, Any]) -> Message:
    """将字典还原为 Message 对象，自动剔除多余字段"""
    valid_keys = {"id", "role", "text", "buttons", "images", "files", "timestamp", "client_msg_id", "delivery"}
    filtered = {k: v for k, v in d.items() if k in valid_keys}
    return Message(**filtered)


def get_client(account: Optional[str] = None) -> MeseeClient:
    """在当前专有线程中按账号动态初始化或获取 MeseeClient"""
    global client
    if client is not None:
        return client
    acc = normalize_account(account)
    if acc in clients and clients[acc]:
        existing = clients[acc]
        # 探活：缓存客户端的页面/上下文可能已被关闭（如浏览器崩溃、页面被关），直接返回会导致后续调用全部抛错，先重建
        try:
            pg = existing.page
            if pg is None or pg.is_closed():
                logger.warning(f"账号 [{acc}] 常驻页面已关闭，重建浏览器会话")
                try:
                    existing.close()
                except Exception:
                    pass
                clients.pop(acc, None)
            else:
                _touch_active(acc)
                return existing
        except Exception as probe_e:
            if "closed" in str(probe_e).lower():
                logger.warning(f"账号 [{acc}] 常驻页面不可用（{probe_e}），重建浏览器会话")
                clients.pop(acc, None)
            else:
                _touch_active(acc)
                return existing

    # 按需拉起防护（2026-11-17）：跳过名单内的账号不得在本 daemon 初始化
    # 浏览器——这是全部初始化路径的唯一 choke point（预热已由 _warmup_accounts
    # 过滤；各 handler 另有前置检查提前返回 409，这里是兜底：任何漏掉检查的
    # 路径到这里也会被拦下，绝不创建浏览器）。已存在的缓存客户端（创建于
    # 防护生效前）仍可返回——返回不是初始化；缓存页面已死时不重建，同样拒绝。
    if _is_migrated(acc):
        logger.warning(f"账号 [{acc}] 已迁移至其他机器，拒绝在本 daemon 初始化浏览器")
        raise AccountMigratedError(acc)

    base_dir = os.path.dirname(os.path.abspath(__file__))
    m_conf = _get_machine_config(acc)
    if m_conf and m_conf.get("cookie_file"):
        cookie_path = os.path.join(base_dir, m_conf["cookie_file"])
    else:
        from web_client import resolve_data_name as _resolve_data_name
        cookie_path = os.path.join(base_dir, "cookies", f"{_resolve_data_name(acc)}.txt")
        if not os.path.exists(cookie_path) and acc == "agent-alpha":
            cookie_path = os.path.join(base_dir, "cookies", "agent-alpha.txt")
        elif not os.path.exists(cookie_path):
            raise FileNotFoundError(f"未找到账号 [{acc}] 对应的 Cookie 文件: {cookie_path}")

    logger.info(f"为账号 [{acc}] 初始化常驻 WebClient (Cookie: {cookie_path})…")
    c = MeseeClient(cookies_file=cookie_path, headless=True)
    if m_conf and m_conf.get("url"):
        c.web_url = m_conf["url"]
    try:
        c.start()
        c.navigate_if_needed()
        try:
            c.capture_screenshot()
        except Exception as _snap_init_err:
            logger.debug(f"初始快照预热跳过: {_snap_init_err}")
        now_ts = time.time()
        _account_birth_time[acc] = now_ts
        _account_last_active[acc] = now_ts
        clients[acc] = c
        disk_msgs = _load_hist_disk_cache(acc)
        if disk_msgs and getattr(c, "_last_eval_messages", None) is None:
            c._last_eval_messages = [_dict_to_message(m) for m in disk_msgs]
            c._hist_scraped_at = now_ts
            c._hist_dirty = True
        return c
    except Exception as init_err:
        logger.error(f"为账号 [{acc}] 启动 MeseeClient 失败: {init_err}")
        try:
            c.close()
        except Exception:
            pass
        clients.pop(acc, None)
        raise


def peek_client(account: Optional[str] = None) -> Optional[MeseeClient]:
    """不经账号专有执行线程、直接返回已初始化的常驻客户端（未初始化返回 None）。

    账号的单工作线程在流式发信期间会被整段占用，状态/截图等只读请求若也排进
    该线程就会被饿死（实测状态接口 5 秒无响应、截图接口反复超时）；已初始化的
    客户端对象读取是即时的，应先走此旁路，缺失时才经执行线程初始化。"""
    acc = normalize_account(account)
    if acc in clients and clients[acc]:
        return clients[acc]
    return client


# -----------------------------------------------------------------------------
# v2-core (A1) 轮次状态（内存版；A2 用 SQLite turns 表接管同一接口，§2.3.2）
#   一条发送 = 一个轮次，状态机：queued → typing → streaming → done/error/interrupted。
#   内存版只活一个 daemon uptime：重启后 GET /api/chat/{cid} 一律 404，调用方
#   回落到 history 对账（现状）。seq 也是 uptime 作用域的（重启归零）：A1 没有
#   持久日志，seq 只保证同一 uptime 内单调；A2 切持久 log 后 seq 跨重启连续。
#   订阅者：主 SSE + 重连的订阅者共享同一批事件（_turn_publish 广播）。
# -----------------------------------------------------------------------------
TERMINAL_TURN_STATES = frozenset({"done", "error", "interrupted"})
_turns: Dict[Tuple[str, str], Dict[str, Any]] = {}
_turn_order: Dict[str, List[str]] = {}
_seq_counters: Dict[str, int] = {}

DB_PATH = Path(CUR_DIR) / "data" / "daemon_state.db"
_DB_LOCK = threading.Lock()
PERSISTENT_TURNS = os.environ.get("WEB_AUTO_PERSISTENT_TURNS", "1") not in ("0", "false", "no", "")


def _get_turn_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


def _init_turn_db():
    if not PERSISTENT_TURNS:
        return
    with _DB_LOCK:
        try:
            conn = _get_turn_db()
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS local_turns (
                        machine_id TEXT NOT NULL,
                        client_msg_id TEXT NOT NULL,
                        trace_id TEXT,
                        state TEXT NOT NULL,
                        sent INTEGER NOT NULL DEFAULT 0,
                        text TEXT DEFAULT '',
                        buttons TEXT DEFAULT '[]',
                        images TEXT DEFAULT '[]',
                        files TEXT DEFAULT '[]',
                        dom_msg_id TEXT,
                        reply_seq INTEGER,
                        seq INTEGER,
                        error TEXT,
                        truncated INTEGER DEFAULT 0,
                        started_at REAL NOT NULL,
                        updated_at REAL NOT NULL,
                        PRIMARY KEY (machine_id, client_msg_id)
                    )
                """)
                conn.execute("CREATE INDEX IF NOT EXISTS idx_local_turns_updated ON local_turns(updated_at)")
                conn.commit()
            finally:
                conn.close()
        except Exception as e:
            logger.warning(f"[turn-store] 初始化本地轮次数据库失败: {e}")


def _turn_save_db(turn: Dict[str, Any]) -> None:
    if not PERSISTENT_TURNS:
        return
    with _DB_LOCK:
        try:
            conn = _get_turn_db()
            try:
                conn.execute("""
                    INSERT INTO local_turns (
                        machine_id, client_msg_id, trace_id, state, sent,
                        text, buttons, images, files, dom_msg_id,
                        reply_seq, seq, error, truncated, started_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(machine_id, client_msg_id) DO UPDATE SET
                        state=excluded.state,
                        sent=excluded.sent,
                        text=excluded.text,
                        buttons=excluded.buttons,
                        images=excluded.images,
                        files=excluded.files,
                        dom_msg_id=excluded.dom_msg_id,
                        reply_seq=excluded.reply_seq,
                        seq=excluded.seq,
                        error=excluded.error,
                        truncated=excluded.truncated,
                        updated_at=excluded.updated_at
                """, (
                    turn["machine_id"],
                    turn["client_msg_id"],
                    turn.get("trace_id"),
                    turn["state"],
                    1 if turn.get("_sent") else 0,
                    turn.get("text", ""),
                    json.dumps(turn.get("buttons") or []),
                    json.dumps(turn.get("images") or []),
                    json.dumps(turn.get("files") or []),
                    turn.get("dom_msg_id"),
                    turn.get("reply_seq"),
                    turn.get("seq"),
                    json.dumps(turn.get("error")) if turn.get("error") else None,
                    1 if turn.get("truncated") else 0,
                    turn.get("started_at", time.time()),
                    turn.get("updated_at", time.time()),
                ))
                conn.commit()
            finally:
                conn.close()
        except Exception as e:
            logger.debug(f"[turn-store] 保存轮次状态失败 ({turn.get('client_msg_id')}): {e}")


def _turn_get_db(machine: str, cid: str) -> Optional[Dict[str, Any]]:
    if not PERSISTENT_TURNS:
        return None
    with _DB_LOCK:
        try:
            conn = _get_turn_db()
            try:
                row = conn.execute(
                    "SELECT * FROM local_turns WHERE machine_id=? AND client_msg_id=?",
                    (machine, cid)
                ).fetchone()
                if not row:
                    return None
                buttons = json.loads(row["buttons"]) if row["buttons"] else []
                images = json.loads(row["images"]) if row["images"] else []
                files = json.loads(row["files"]) if row["files"] else []
                error = json.loads(row["error"]) if row["error"] else None
                return {
                    "client_msg_id": row["client_msg_id"],
                    "machine_id": row["machine_id"],
                    "trace_id": row["trace_id"],
                    "state": row["state"],
                    "text": row["text"] or "",
                    "buttons": buttons,
                    "images": images,
                    "files": files,
                    "dom_msg_id": row["dom_msg_id"],
                    "reply_seq": row["reply_seq"],
                    "seq": row["seq"],
                    "error": error,
                    "truncated": bool(row["truncated"]),
                    "started_at": row["started_at"],
                    "updated_at": row["updated_at"],
                    "_sent": bool(row["sent"]),
                    "_subscribers": [],
                    "_terminal_event": None,
                }
            finally:
                conn.close()
        except Exception as e:
            logger.debug(f"[turn-store] 读取轮次状态失败 ({cid}): {e}")
            return None


def _turn_discard_db(machine: str, cid: str) -> None:
    if not PERSISTENT_TURNS:
        return
    with _DB_LOCK:
        try:
            conn = _get_turn_db()
            try:
                conn.execute(
                    "DELETE FROM local_turns WHERE machine_id=? AND client_msg_id=?",
                    (machine, cid)
                )
                conn.commit()
            finally:
                conn.close()
        except Exception as e:
            logger.debug(f"[turn-store] 删除轮次状态失败 ({cid}): {e}")


def _check_dom_duplicate(c: Any, prompt: str, cid: str) -> Optional[str]:
    """键入前物理检查：扫描 DOM 最近历史是否已有相同 client_msg_id 或完全相同的问题在近期已送达"""
    if c is None:
        return None
    msgs = getattr(c, "_last_eval_messages", None)
    if not msgs:
        return None
    norm_prompt = normalize_user_text(prompt)
    for m in reversed(msgs[-10:]):
        role = getattr(m, "role", None) or (m.get("role") if isinstance(m, dict) else None)
        if role != "user":
            continue
        m_cid = getattr(m, "client_msg_id", None) or (m.get("client_msg_id") if isinstance(m, dict) else None)
        m_id = getattr(m, "id", None) or (m.get("id") if isinstance(m, dict) else "dom-matched")
        if m_cid and m_cid == cid:
            return m_id
        m_text = getattr(m, "text", "") or (m.get("text", "") if isinstance(m, dict) else "")
        if norm_prompt and normalize_user_text(m_text) == norm_prompt:
            return m_id
    return None


_init_turn_db()


def _turn_next_seq(machine: str) -> int:
    """本机 uptime 内的单调 seq（sent 时给用户消息，done 时给回复）。"""
    _seq_counters[machine] = _seq_counters.get(machine, 0) + 1
    return _seq_counters[machine]


def _turn_create(machine: str, cid: str, trace_id: Optional[str]) -> Dict[str, Any]:
    now = time.time()
    turn = {
        "client_msg_id": cid,
        "machine_id": machine,
        "trace_id": trace_id,
        "state": "queued",
        "text": "",
        "buttons": [],
        "images": [],
        "files": [],
        "dom_msg_id": None,
        "reply_seq": None,
        "seq": None,
        "error": None,
        "truncated": False,
        "started_at": now,
        "updated_at": now,
        # 内部字段（不进 /api/chat/{cid} 响应；以下划线开头）：
        # _sent：送达是否已确认——去重判据（已送达的 cid 重发会复读用户消息，
        #   一律 409；未送达的终态失败允许重发）。_subscribers：该轮次的 SSE
        #   订阅队列。_terminal_event：已 enrich 的终结事件（供重连回放）。
        "_sent": False,
        "_subscribers": [],
        "_terminal_event": None,
    }
    _turns[(machine, cid)] = turn
    _turn_save_db(turn)
    order = _turn_order.setdefault(machine, [])
    if cid in order:
        order.remove(cid)
    order.append(cid)
    while len(order) > TURN_STORE_MAX_PER_MACHINE:
        oldest = order[0]
        oldest_turn = _turns.get((machine, oldest))
        if oldest_turn is not None and oldest_turn["state"] not in TERMINAL_TURN_STATES:
            break  # 队首还是活跃轮次：停手（活跃轮次每机最多 1 个，存量不会无限涨）
        order.pop(0)
        _turns.pop((machine, oldest), None)
        _turn_discard_db(machine, oldest)
    return turn


def _turn_discard(machine: str, cid: str) -> None:
    """删掉一个轮次记录（只用于流还没开始就被取消的情况：没打字、没送达，
    重发同一个 cid 时从头来）。"""
    _turns.pop((machine, cid), None)
    _turn_discard_db(machine, cid)
    order = _turn_order.get(machine)
    if order and cid in order:
        order.remove(cid)


def _turn_get(machine: str, cid: str) -> Optional[Dict[str, Any]]:
    turn = _turns.get((machine, cid))
    if turn is not None:
        return turn
    turn = _turn_get_db(machine, cid)
    if turn is not None:
        _turns[(machine, cid)] = turn
        order = _turn_order.setdefault(machine, [])
        if cid not in order:
            order.append(cid)
        return turn
    return None


def _turn_find(cid: str, machine: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """按 (machine, cid) 查轮次；machine 未给时全机搜索（cid 全局唯一，
    live-u-<ms>-<rand4> / sc-<uuid16> 都不会跨机撞）。"""
    if machine:
        return _turn_get(normalize_account(machine), cid)
    for (m, c), t in _turns.items():
        if c == cid:
            return t
    return None


def _turn_public(turn: Dict[str, Any]) -> Dict[str, Any]:
    """GET /api/chat/{cid} 的冻结响应体（§2.3.2）；内部字段不外泄。"""
    return {
        "client_msg_id": turn["client_msg_id"],
        "machine_id": turn["machine_id"],
        "trace_id": turn["trace_id"],
        "state": turn["state"],
        "text": turn["text"],
        "buttons": list(turn["buttons"]),
        "images": list(turn["images"]),
        "files": list(turn["files"]),
        "dom_msg_id": turn["dom_msg_id"],
        "reply_seq": turn["reply_seq"],
        "seq": turn["seq"],
        "error": dict(turn["error"]) if turn["error"] else None,
        "truncated": bool(turn["truncated"]),
        "started_at": turn["started_at"],
        "updated_at": turn["updated_at"],
    }


def _turn_enrich(turn: Dict[str, Any], event: Dict[str, Any]) -> Dict[str, Any]:
    """给 SSE 事件补齐 v2 冻结字段（§2.3.5）：client_msg_id / trace_id / seq
    （送达前 seq 为 0）；done 再补 reply_seq。返回新 dict，不改 producer 原事件。"""
    ev = dict(event)
    ev.setdefault("client_msg_id", turn["client_msg_id"])
    ev.setdefault("trace_id", turn["trace_id"])
    ev["seq"] = turn["seq"] if turn["seq"] is not None else 0
    if ev.get("type") == "done" and turn.get("reply_seq") is not None:
        ev.setdefault("reply_seq", turn["reply_seq"])
    return ev


def _turn_apply_event(turn: Dict[str, Any], event: Dict[str, Any]) -> None:
    """把一个事件应用到轮次状态机（§2.3.1）。纯内存更新，不碰 Playwright。
    注意调用顺序：先 apply（分配 seq/reply_seq），再 enrich（把分配好的值写进事件）。"""
    etype = event.get("type")
    turn["updated_at"] = time.time()
    if etype == "status":
        status = event.get("status")
        if status == "typing":
            if turn["state"] == "queued":
                turn["state"] = "typing"
        elif status == "sent":
            turn["state"] = "streaming"
            turn["_sent"] = True
            if turn["seq"] is None:
                turn["seq"] = _turn_next_seq(turn["machine_id"])
            if event.get("dom_msg_id"):
                turn["dom_msg_id"] = event["dom_msg_id"]
        # starting / thinking / resumed 不改状态
    elif etype == "delta":
        turn["text"] += event.get("text", "")
    elif etype == "approval_required":
        turn["buttons"] = list(event.get("buttons") or turn["buttons"])
        if event.get("text"):
            turn["text"] = event["text"]
    elif etype == "done":
        turn["state"] = "done"
        turn["_sent"] = True
        if event.get("full_text"):
            turn["text"] = event["full_text"]
        turn["buttons"] = list(event.get("buttons") or [])
        turn["images"] = list(event.get("images") or [])
        turn["files"] = list(event.get("files") or [])
        turn["truncated"] = bool(event.get("truncated", False))
        if turn["reply_seq"] is None:
            turn["reply_seq"] = _turn_next_seq(turn["machine_id"])
    elif etype == "error":
        turn["state"] = "error"
        turn["error"] = {"code": event.get("code"), "message": event.get("message", "")}
    elif etype == "interrupted":
        turn["state"] = "interrupted"


def _turn_broadcast(turn: Dict[str, Any], event: Dict[str, Any]) -> None:
    """把已 enrich 的事件发给该轮次的全部订阅者（主 SSE + 重连的订阅者）。
    订阅队列满（客户端不读）时丢弃该订阅者的事件，不阻塞泵任务。"""
    for q in list(turn["_subscribers"]):
        try:
            q.put_nowait(event)
        except asyncio.QueueFull:
            logger.debug(f"[turn] 订阅者队列已满，丢弃事件: {turn['machine_id']}:{turn['client_msg_id']}")


def _turn_publish(turn: Dict[str, Any], event: Dict[str, Any]) -> Dict[str, Any]:
    """事件统一出口：更新轮次状态 → enrich → 存终结事件（终态时）→ 广播。
    返回 enrich 后的事件。调用方（主生成器）自己 yield 返回值。"""
    _turn_apply_event(turn, event)
    enriched = _turn_enrich(turn, event)
    if enriched.get("type") in ("done", "error", "interrupted"):
        turn["_terminal_event"] = enriched
    _turn_save_db(turn)
    _turn_broadcast(turn, enriched)
    return enriched


async def recycle_account(account: str, reason: str = "manual") -> bool:
    """平滑软回收指定账号的常驻浏览器会话与执行线程，释放内存与资源"""
    acc = normalize_account(account)
    lock = get_lock(acc)
    # 尝试在超时内获取锁，避免强杀正在进行的流式任务
    try:
        await asyncio.wait_for(lock.acquire(), timeout=5.0)
    except asyncio.TimeoutError:
        logger.warning(f"账号 [{acc}] 正在忙碌执行中，跳过本次软回收")
        return False

    try:
        c = clients.pop(acc, None)
        if c:
            try:
                await run_for_account(acc, c.close)
            except Exception as e:
                logger.debug(f"关闭账号 [{acc}] 客户端时忽略异常: {e}")
        reset_executor(acc)
        _STATUS_CACHE.pop(acc, None)
        _account_birth_time.pop(acc, None)
        _account_last_active.pop(acc, None)
        logger.info(f"账号 [{acc}] 浏览器会话已成功软回收并重置 (原因: {reason})")
        return True
    finally:
        if lock.locked():
            lock.release()


# -----------------------------------------------------------------------------
# 视口快照保温（首帧秒开）
#   冷首帧要等一次完整的 CDP 抓图+编码；这里在后台给每个已初始化账号定期抓一帧放进
#   last_screenshot_bytes，/api/screenshot 的首个请求直接命中缓存。
#   - 有人在看（近 SNAP_HOT_WINDOW_SEC 内访问过该账号的 screenshot/stream/messages；status 被机器列表全量轮询，不算）：每 SNAP_KEEPWARM_SEC 一帧；
#   - 无人看：每 SNAP_IDLE_SEC 一帧（省 CPU），首个请求按「保温新鲜度」直接回缓存并在后台补一帧新的；
#   - 流式发信中（账号锁被占）不抓：stream_message 自己每 0.5~1s 刷新快照，且执行线程被独占；
#   - 快照本来就新（MJPEG 推流/1fps 轮询刚抓过）不抓，避免重复编码；
#   - 每账号同时最多一个保温抓图在执行线程排队，不会堆积。
#   SNAP_KEEPWARM_SEC=0 关闭保温，行为回到改动前。
# -----------------------------------------------------------------------------
SNAP_KEEPWARM_SEC = float(os.environ.get("WEB_AUTO_SNAP_KEEPWARM_SEC", "1.0"))
SNAP_IDLE_SEC = float(os.environ.get("WEB_AUTO_SNAP_IDLE_SEC", "5.0"))
SNAP_HOT_WINDOW_SEC = float(os.environ.get("WEB_AUTO_SNAP_HOT_WINDOW_SEC", "600"))
SNAP_QUALITY = int(os.environ.get("WEB_AUTO_SNAP_QUALITY", "55"))
_snap_last_view: Dict[str, float] = {}
_snap_inflight: set = set()


def _touch_view(account: str) -> None:
    """记一次「有人在看这个账号」，保温节奏据此切到每秒一帧"""
    _snap_last_view[normalize_account(account)] = time.time()


def _snap_interval(acc: str, now: Optional[float] = None) -> float:
    now = time.time() if now is None else now
    hot = (now - _snap_last_view.get(acc, 0.0)) < SNAP_HOT_WINDOW_SEC
    return SNAP_KEEPWARM_SEC if hot else max(SNAP_KEEPWARM_SEC, SNAP_IDLE_SEC)


def _snap_fresh_window(acc: str) -> float:
    """缓存快照在多长时间内算「保温命中」：保温开着时 = 当前节奏 + 1s 余量；关闭时沿用原 1.5s"""
    if SNAP_KEEPWARM_SEC <= 0:
        return 1.5
    return max(1.5, _snap_interval(acc) + 1.0)


def _snap_fresh_window(acc: str) -> float:
    """缓存快照在多长时间内算「保温命中」：保温开着时 = 当前节奏 + 1s 余量；关闭时沿用原 1.5s"""
    if SNAP_KEEPWARM_SEC <= 0:
        return 1.5
    return max(1.5, _snap_interval(acc) + 1.0)


def _live_page(c: Any):
    """取客户端已创建的 Page 对象，不触发 BrowserSession.page 的自动 start()。

    BrowserSession.page 是 auto-start 属性：_page 为 None 或已关闭时直接调
    start()，即在调用线程里执行 sync_playwright().start()。主线程（uvicorn
    事件循环线程）绝不能碰它——patchright 同步 API 一旦在主线程跑起来，就会
    改写本线程的 running loop（见 list_accounts 注记），下一次事件循环
    sleep 即以 "Task got Future attached to a different loop" 崩溃。
    主线程的只读检查一律走这里；需要（重）建浏览器时走执行线程的 get_client。
    """
    try:
        session = getattr(c, "session", None)
        if session is not None:
            return getattr(session, "_page", None)
        return getattr(c, "_page", getattr(c, "page", None))
    except Exception:
        return None


def _page_alive(c: Any) -> bool:
    """主线程安全：只读判断页面是否存活（不触发 start、不走 _sync）。

    Page.is_closed() 在 patchright 同步 API 里是直接读 impl 属性
    （sync_api/_generated.py：return mapping.from_maybe_impl(
    self._impl_obj.is_closed())，1.63.0 与 1.64.4 均已核对），不经过
    _sync/greenlet，主线程调用安全。
    """
    try:
        pg = _live_page(c)
        return bool(pg is not None and not pg.is_closed())
    except Exception:
        return False


def _mount_fields(c: Any) -> Tuple[Optional[bool], Optional[float]]:
    """挂载状态 API 字段（纯内存读取，主线程安全，不触 Playwright）。

    无客户端 → (None, None)；客户端存在但验证尚未跑完 → (None, None)；
    已验证 → (mount_ok, mount_failed_at)。未知不冒充已知（与 /api/health
    的 logged_in=null 原则一致）。
    """
    if c is None:
        return None, None
    if not getattr(c, "_mount_checked", False):
        return None, None
    return getattr(c, "_mount_ok", True), getattr(c, "_mount_failed_at", None)


def _snap_page_ok(c) -> bool:
    return bool(c) and _page_alive(c)


async def _snap_refresh(acc: str, c, scale: float = 1.0) -> None:
    """后台抓一帧（每账号同时只排一个；流式期间不排队；近期有交互时让路）"""
    if acc in _snap_inflight or get_lock(acc).locked() or not _snap_page_ok(c):
        return
    # 交互优先：若 15 秒内有发信或交互活动，绝不让后台截屏抢占线程
    last_int = getattr(c, "_last_interactive_at", None)
    if isinstance(last_int, (int, float)) and (time.time() - last_int < 15.0):
        return
    _snap_inflight.add(acc)

    def _do_snap():
        if hasattr(c, "capture_screenshot") and callable(getattr(c, "capture_screenshot")):
            try:
                return c.capture_screenshot(quality=SNAP_QUALITY, scale=scale)
            except TypeError:
                return c.capture_screenshot(quality=SNAP_QUALITY)
        return c.page.screenshot(type="jpeg", quality=SNAP_QUALITY)

    try:
        await asyncio.wait_for(run_for_account(acc, _do_snap), timeout=6.0)
    except Exception as e:
        logger.debug(f"[snap-keepwarm] {acc} 抓帧跳过: {e}")
    finally:
        _snap_inflight.discard(acc)


def _snap_media_type(b: Optional[bytes]) -> str:
    """根据图像前导字节自适应识别 WebP 或 JPEG，对客户端透明且零拷贝"""
    if b and len(b) >= 12 and b.startswith(b"RIFF") and b[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg"


async def _snap_keepwarm_loop() -> None:
    while True:
        try:
            now = time.time()
            for acc, c in list(clients.items()):
                if not c or acc in _snap_inflight or get_lock(acc).locked():
                    continue
                lt = getattr(c, "last_screenshot_time", 0.0)
                age = (now - lt) if (getattr(c, "last_screenshot_bytes", None) and isinstance(lt, (int, float))) else 1e9
                if age >= _snap_interval(acc, now) - 0.1:
                    t = asyncio.create_task(_snap_refresh(acc, c))
                    _background_tasks.add(t)
                    t.add_done_callback(_background_tasks.discard)
        except Exception as e:
            logger.debug(f"[snap-keepwarm] loop err: {e}")
        await asyncio.sleep(max(0.25, min(SNAP_KEEPWARM_SEC, 1.0) / 2))


async def _idle_recycle_loop() -> None:
    """7x24 守护循环：定期巡检长期空闲无活动的账号，进行温和软回收以控制 Chromium 内存水位"""
    while True:
        try:
            if IDLE_RECYCLE_SEC > 0:
                now = time.time()
                for acc, c in list(clients.items()):
                    if not c or get_lock(acc).locked():
                        continue
                    if (now - _snap_last_view.get(acc, 0.0)) < SNAP_HOT_WINDOW_SEC:
                        continue
                    last_act = _account_last_active.get(acc, _account_birth_time.get(acc, now))
                    if (now - last_act) >= IDLE_RECYCLE_SEC:
                        logger.info(f"账号 [{acc}] 空闲时间达到 {now - last_act:.1f}s >= {IDLE_RECYCLE_SEC}s，触发自动软回收")
                        await recycle_account(acc, reason=f"idle_timeout_{int(IDLE_RECYCLE_SEC)}s")
        except Exception as e:
            logger.debug(f"[idle-recycle] loop err: {e}")
        await asyncio.sleep(60.0)


def _mount_retry_decision(acc: str, c: Any, now: Optional[float] = None) -> Tuple[bool, str]:
    """挂载失败自动重试的纯决策（可单测；只读内存标记，不触 Playwright）。

    返回 (是否可重试, 原因)：ok=未失败或未验证；no-client=无客户端；
    no-timestamp=失败标记缺时间戳；cooling=失败后未满最小延迟；
    exhausted=1 小时内自动重试已达上限；retry=可重试。
    """
    if c is None:
        return False, "no-client"
    if getattr(c, "_mount_ok", True) is not False:
        return False, "ok"
    failed_at = getattr(c, "_mount_failed_at", None)
    if not isinstance(failed_at, (int, float)):
        return False, "no-timestamp"
    now = time.time() if now is None else now
    if now - failed_at < MOUNT_RETRY_MIN_DELAY_SEC:
        return False, "cooling"
    attempts = [t for t in _mount_retry_attempts.get(acc, []) if now - t < 3600]
    if len(attempts) >= MOUNT_AUTO_RECYCLE_MAX_PER_HOUR:
        return False, "exhausted"
    return True, "retry"


async def _mount_retry_once(now: Optional[float] = None) -> None:
    """挂载重试循环的单轮巡检（循环体抽出，单测直接调本函数）。

    失败 + 冷却已满 + 预算未满 → recycle_account（重建即重跑验证），
    成功才记一次预算；预算超限时每轮失败只记一次 warning。
    """
    now = time.time() if now is None else now
    for acc, c in list(clients.items()):
        if not c or get_lock(acc).locked():
            continue
        eligible, reason = _mount_retry_decision(acc, c, now)
        if reason == "exhausted":
            failed_at = getattr(c, "_mount_failed_at", None)
            if _mount_exhausted_logged.get(acc) != failed_at:
                _mount_exhausted_logged[acc] = failed_at
                logger.warning(
                    "账号 [%s] app 挂载失败且 1 小时内自动重试已达上限 "
                    "(%d 次)，停止自动重试，需人工检查",
                    acc, MOUNT_AUTO_RECYCLE_MAX_PER_HOUR)
            continue
        if not eligible:
            continue
        recent = [t for t in _mount_retry_attempts.get(acc, []) if now - t < 3600]
        logger.info(
            "账号 [%s] app 挂载失败 %.0f 秒，自动 recycle 重试 "
            "(1 小时内第 %d 次，上限 %d 次)",
            acc, now - getattr(c, "_mount_failed_at", now),
            len(recent) + 1, MOUNT_AUTO_RECYCLE_MAX_PER_HOUR)
        if await recycle_account(acc, reason="mount_failed_auto"):
            _mount_retry_attempts[acc] = [
                t for t in _mount_retry_attempts.get(acc, [])
                if time.time() - t < 3600
            ] + [time.time()]


async def _mount_retry_loop() -> None:
    """挂载失败自动重试循环（P1-1）：每 60 秒巡检一次，见 _mount_retry_once。"""
    while True:
        try:
            await _mount_retry_once()
        except Exception as e:
            logger.debug(f"[mount-retry] loop err: {e}")
        await asyncio.sleep(60.0)


async def run_for_account(account: str, func, *args, **kwargs):
    """确保指定账号的所有 Playwright 调用都在该账号专有的单工作线程执行"""
    acc = normalize_account(account)
    loop = asyncio.get_running_loop()
    ex = get_executor(acc)
    try:
        if kwargs:
            return await loop.run_in_executor(ex, lambda: func(*args, **kwargs))
        return await loop.run_in_executor(ex, func, *args)
    except Exception as e:
        err_s = str(e).lower()
        if "playwright sync api inside the asyncio loop" in err_s or "target page, context or browser has been closed" in err_s:
            logger.warning(f"账号 [{acc}] 检测到线程污染或会话失效（{e}），安全回收执行线程与客户端缓存")
            clients.pop(acc, None)
            reset_executor(acc)
        raise


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("正在启动常驻自动化浏览器引擎…")
    try:
        base_dir = os.path.dirname(os.path.abspath(__file__))
        cookies_dir = os.path.join(base_dir, "cookies")
        # 自动预热已配置的各账号 (SSOT: machines.json)
        configured_accs = _get_configured_account_ids()
        if configured_accs:
            warm_accounts = configured_accs
        else:
            warm_accounts = ["agent-alpha"]
            if os.path.exists(cookies_dir):
                for fname in sorted(os.listdir(cookies_dir)):
                    if fname.endswith(".txt") and not fname.startswith("."):
                        stem = fname[:-4]
                        if stem in ("bois", "cookies"):
                            continue
                        if stem not in warm_accounts:
                            warm_accounts.append(stem)
        _warm_before = list(warm_accounts)
        warm_accounts = _warmup_accounts(warm_accounts)
        _warm_skipped = [a for a in _warm_before if a not in warm_accounts]
        if _warm_skipped:
            logger.info(f"跳过已迁移账号的预热: {_warm_skipped} (WEB_AUTO_SKIP_WARMUP)")
        async def _warmup_account(acc: str):
            try:
                await run_for_account(acc, get_client, acc)
                logger.info(f"账号 [{acc}] 浏览器预热成功")
            except Exception as acc_e:
                logger.warning(f"账号 [{acc}] 浏览器预热失败: {acc_e}")

        async def _warmup_all():
            await asyncio.gather(*(_warmup_account(acc) for acc in warm_accounts))
            logger.info(f"Web Auto Daemon 账号并发预热完成，当前已激活账号: {list(clients.keys())}")

        warmup_task = asyncio.create_task(_warmup_all())
        if HIST_KEEPWARM:
            hist_keepwarm_task = asyncio.create_task(_history_keepwarm_loop())
            logger.info(f"历史保温已开启：对账节奏 事件后 {HIST_FAST_SEC}s / 平时 {HIST_RECONCILE_SEC}s")
        if SNAP_KEEPWARM_SEC > 0:
            keepwarm_task = asyncio.create_task(_snap_keepwarm_loop())
            logger.info(f"视口快照保温已开启：在看 {SNAP_KEEPWARM_SEC}s/帧，闲置 {max(SNAP_KEEPWARM_SEC, SNAP_IDLE_SEC)}s/帧")
        if IDLE_RECYCLE_SEC > 0:
            idle_recycle_task = asyncio.create_task(_idle_recycle_loop())
            logger.info(f"空闲软回收已开启：无活动 {IDLE_RECYCLE_SEC}s 自动回收会话")
        if MOUNT_AUTO_RECYCLE_MAX_PER_HOUR > 0:
            mount_retry_task = asyncio.create_task(_mount_retry_loop())
            logger.info(f"挂载失败自动重试已开启：失败后 {MOUNT_RETRY_MIN_DELAY_SEC:.0f}s 冷却，1 小时内每账号最多 {MOUNT_AUTO_RECYCLE_MAX_PER_HOUR} 次")
        logger.info(f"Web Auto Daemon 端口就绪，监听在 http://{HOST}:{PORT}，后台并发预热账号: {warm_accounts}")
    except Exception as e:
        logger.error(f"启动常驻浏览器遇到异常: {e}", exc_info=True)
    yield
    if "warmup_task" in locals() and not warmup_task.done():
        warmup_task.cancel()
    if "keepwarm_task" in locals() and not keepwarm_task.done():
        keepwarm_task.cancel()
    if "hist_keepwarm_task" in locals() and not hist_keepwarm_task.done():
        hist_keepwarm_task.cancel()
    if "idle_recycle_task" in locals() and not idle_recycle_task.done():
        idle_recycle_task.cancel()
    if "mount_retry_task" in locals() and not mount_retry_task.done():
        mount_retry_task.cancel()
    logger.info("正在关闭所有常驻浏览器…")
    for acc, c in list(clients.items()):
        try:
            await run_for_account(acc, c.close)
        except Exception as e:
            logger.warning(f"关闭账号 [{acc}] 浏览器时出现异常: {e}")
    clients.clear()
    for ex in account_executors.values():
        ex.shutdown(wait=False)
    account_executors.clear()


app = FastAPI(title="Web Auto Daemon", lifespan=lifespan)


@app.exception_handler(AccountMigratedError)
async def _account_migrated_handler(request: Request, exc: AccountMigratedError):
    """兜底：任何漏掉前置检查而调到 get_client 的路径，拒绝错误统一以 409
    返回，不会变成 500 或被 handler 的宽泛 except 吞成假成功。"""
    return _migrated_response(exc.account)

_background_tasks: set = set()

# CORS 只放行工作台面板来源。daemon 无鉴权，`allow_origins=["*"]` + 凭据会让
# 252 本机浏览器里打开的任意网站都能驱动它发消息/执行 JS。实测面板前端并不直连
# 8920（经 workbench 后端 live_gateway/web_daemon 代理），这里是纵深防御；如未来
# 有工作台页面需要直连，把它的来源加进下面这个列表，不要改回 "*"。
_DEFAULT_CORS = "http://127.0.0.1:8899,http://localhost:8899,http://127.0.0.1:5173,http://localhost:5173"
WORKBENCH_ORIGINS = [
    o.strip()
    for o in os.environ.get("DISPATCH_CORS_ORIGINS", _DEFAULT_CORS).split(",")
    if o.strip()
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=WORKBENCH_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["ETag", "X-Cache", "X-Snap-Age-Ms", "Content-Type"],
)

# Daemon bearer-token 鉴权（纵深防御：daemon 本身无鉴权，任何能打到
# 127.0.0.1:8920 的进程都能发消息/执行 JS；令牌让本地调用方也必须出示凭证）。
# 令牌来源：环境变量 WEB_AUTO_TOKEN（四台 daemon + 全部调用方用同一个值）。
# 未配置时只告警、不拦截——便于分步上线；四台全部配好并验证通过后，把下面
# 的 `if WEB_AUTO_TOKEN:` 改为强制要求（见 rollout-daemon-token.md step 5）。
WEB_AUTO_TOKEN = os.environ.get("WEB_AUTO_TOKEN", "").strip()
if not WEB_AUTO_TOKEN:
    logger.warning("WEB_AUTO_TOKEN 未设置：daemon 当前无鉴权运行")


@app.middleware("http")
async def _require_bearer_token(request, call_next):
    if request.method == "OPTIONS":
        return await call_next(request)
    if WEB_AUTO_TOKEN:
        auth = request.headers.get("Authorization", "")
        ok = auth.startswith("Bearer ") and hmac.compare_digest(auth[7:].strip(), WEB_AUTO_TOKEN)
        if not ok:
            return JSONResponse({"detail": "unauthorized"}, status_code=401)
    return await call_next(request)


def compute_messages_version(msgs: List[Dict[str, Any]], generating: bool = False) -> str:
    """整条消息（含图片/文件/client_msg_id/送达状态）+ 生成态 一起哈希：任何可见变化都会换版本"""
    raw = json.dumps({"g": bool(generating), "m": msgs}, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def messages_response(target: str, final_msgs: List[Dict[str, Any]], since_version: Optional[str], generating: bool) -> Dict[str, Any]:
    ver = compute_messages_version(final_msgs, generating) if final_msgs else ("g" if generating else "")
    if since_version and since_version == ver:
        return {"success": True, "changed": False, "version": ver, "generating": generating, "machine_id": target, "messages": []}
    return {"success": True, "changed": True, "version": ver, "generating": generating, "machine_id": target, "messages": final_msgs}


# -----------------------------------------------------------------------------
# /api/messages 历史缓存（事件驱动 + 定时对账）
#   平时直接返回缓存，version 只在缓存变化时重算；整页 DOM 抓取只在以下情况发生：
#     1) 有事件把缓存标脏（发信流结束、点击、打断/取消、eval）；
#     2) 事件后 HIST_FAST_WINDOW_SEC 内，每 HIST_FAST_SEC 对账一次（追临时 ID→正式 ID、迟到的渲染）；
#     3) 平时每 HIST_RECONCILE_SEC 对账一次，当安全网（页面外部变化、漏掉的事件都能纠回来）。
#   同一账号同一时刻只跑一个抓取（多标签页共享一次结果），流式锁定期间的行为不变。
# -----------------------------------------------------------------------------
HIST_RECONCILE_SEC = float(os.environ.get("WEB_AUTO_HIST_RECONCILE_SEC", "15"))
HIST_FAST_SEC = float(os.environ.get("WEB_AUTO_HIST_FAST_SEC", "3"))
HIST_FAST_WINDOW_SEC = float(os.environ.get("WEB_AUTO_HIST_FAST_WINDOW_SEC", "60"))
HIST_SCRAPE_LIMIT = 50
_hist_inflight: Dict[str, "asyncio.Future"] = {}


def mark_history_dirty(target: str, c: Any = None, reason: str = "") -> None:
    """事件钩子：下一次 /api/messages 立即对账整页 DOM，并进入快速对账窗口"""
    c = c or peek_client(target)
    if c is None:
        return
    c._hist_dirty = True
    c._hist_fast_until = time.time() + HIST_FAST_WINDOW_SEC
    if reason:
        logger.debug(f"[history] 账号 [{target}] 缓存标脏: {reason}")


def history_needs_scrape(c: Any, now: Optional[float] = None, force: bool = False) -> bool:
    if force:
        return True
    now = time.time() if now is None else now
    if getattr(c, "_last_eval_messages", None) is None:
        return True
    if getattr(c, "_hist_dirty", True):
        return True
    interval = HIST_FAST_SEC if now < getattr(c, "_hist_fast_until", 0.0) else HIST_RECONCILE_SEC
    return (now - getattr(c, "_hist_scraped_at", 0.0)) >= interval


def cached_history_response(target: str, c: Any, limit: int, since_version: Optional[str], generating: bool) -> Dict[str, Any]:
    """从缓存出响应；同一份缓存（同一次抓取/同一次事件更新）只序列化与哈希一次"""
    cached = getattr(c, "_last_eval_messages", None)
    if cached is None:
        disk_msgs = _load_hist_disk_cache(target)
        if disk_msgs:
            c._last_eval_messages = [_dict_to_message(m) for m in disk_msgs]
            cached = c._last_eval_messages
        else:
            cached = []
    key = (id(cached), len(cached), getattr(c, "_hist_scraped_at", 0.0), limit, bool(generating))
    memo = getattr(c, "_hist_ver_memo", None)
    if memo and memo[0] == key:
        final_msgs, ver = memo[1], memo[2]
    else:
        final_msgs = [m.to_dict() if hasattr(m, "to_dict") else m for m in cached[-limit:]]
        ver = compute_messages_version(final_msgs, generating) if final_msgs else ("g" if generating else "")
        c._hist_ver_memo = (key, final_msgs, ver)
    if since_version and since_version == ver:
        return {"success": True, "changed": False, "version": ver, "generating": generating, "machine_id": target, "messages": []}
    return {"success": True, "changed": True, "version": ver, "generating": generating, "machine_id": target, "messages": final_msgs}


# -----------------------------------------------------------------------------
# /api/messages 历史保温（切机器秒出）
#   前端只轮询当前机器，别的机器缓存会凉；这里在后台按同一套节奏（标脏立即、事件后 HIST_FAST_SEC、
#   平时 HIST_RECONCILE_SEC）给每台已初始化的机器对账，切过去时缓存已经是热的。
#   - 流式发信中（账号锁被占）不抓，行为不变；同账号单飞，与请求触发的抓取共享 _hist_inflight；
#   - 保温比到期早一步（平时提前 2s，事件后提前 0.5s），切过去的首个请求落在缓存有效期内直接命中；
#   - 请求路径完全不变：到期/标脏照旧当场对账，版本号条件请求（changed:false 短路）不变；
#   - WEB_AUTO_HIST_KEEPWARM=0 关闭。
# -----------------------------------------------------------------------------
HIST_KEEPWARM = os.environ.get("WEB_AUTO_HIST_KEEPWARM", "1") not in ("0", "false", "no", "")


def history_keepwarm_due(c: Any, now: Optional[float] = None) -> bool:
    """保温比请求早一步：平时提前 2s、事件快速窗口里提前 0.5s 对账，请求来时缓存还在有效期内，直接命中"""
    now = time.time() if now is None else now
    fast = now < getattr(c, "_hist_fast_until", 0.0)
    lead = 0.5 if fast else min(2.0, HIST_RECONCILE_SEC * 0.2)
    return history_needs_scrape(c, now + lead)


async def _history_refresh_singleflight(target: str, c: Any) -> None:
    inflight = _hist_inflight.get(target)
    if (inflight is not None and not inflight.done()) or get_lock(target).locked():
        return
    await _history_scrape(target, c)


def _kick_history_refresh(target: str, c: Any) -> None:
    t = asyncio.create_task(_history_refresh_singleflight(target, c))
    _background_tasks.add(t)
    t.add_done_callback(_background_tasks.discard)


async def _history_keepwarm_loop() -> None:
    while True:
        try:
            now = time.time()
            for acc, c in list(clients.items()):
                if not c or get_lock(acc).locked():
                    continue
                inflight = _hist_inflight.get(acc)
                if inflight is not None and not inflight.done():
                    continue
                if history_keepwarm_due(c, now):
                    _kick_history_refresh(acc, c)
        except Exception as e:
            logger.debug(f"[history-keepwarm] loop err: {e}")
        await asyncio.sleep(1.0)


async def _history_scrape(target: str, c: Any) -> None:
    """整页对账一次并写回缓存（调用方保证同账号此刻没有在跑的抓取）"""
    fut = asyncio.get_running_loop().create_future()
    _hist_inflight[target] = fut
    started = time.time()
    # 先清标脏：抓取进行中再来的事件会重新标脏，下一次轮询再对账
    c._hist_dirty = False
    try:
        msgs = await asyncio.wait_for(run_for_account(target, c.get_messages, limit=HIST_SCRAPE_LIMIT), timeout=8)
        cached = getattr(c, "_last_eval_messages", None) or []
        if msgs:
            # 保护：若缓存中已有更新的 assistant 回复，而 DOM 尚未完全渲染，避免短时降级丢消息
            if cached and len(cached) > len(msgs):
                last_cached = cached[-1]
                last_scraped = msgs[-1]
                if last_cached.role == "assistant" and len(last_cached.text or "") > len(last_scraped.text or ""):
                    msgs = list(msgs)
                    if last_scraped.role == "user":
                        msgs.append(last_cached)
                    elif last_scraped.role == "assistant":
                        msgs[-1] = last_cached
            c._last_eval_messages = msgs
            _save_hist_disk_cache(target, [m.to_dict() if hasattr(m, "to_dict") else m for m in msgs])
        elif not cached:
            c._last_eval_messages = []
        if not msgs:
            # 页面还没渲染出消息（刚重启/导航中）：留在快速对账窗口里，别等满一个对账周期
            c._hist_fast_until = max(getattr(c, "_hist_fast_until", 0.0), time.time() + HIST_FAST_WINDOW_SEC)
        c._hist_scraped_at = started
        elapsed = time.time() - started
        if elapsed > 0.5:
            logger.info(f"[history] 账号 [{target}] 整页对账耗时 {elapsed * 1000:.0f}ms")
    except asyncio.TimeoutError:
        c._hist_dirty = True
    except Exception as e:
        c._hist_dirty = True
        logger.warning(f"[history] 账号 [{target}] 整页对账失败: {e}")
    finally:
        if not fut.done():
            fut.set_result(None)
        if _hist_inflight.get(target) is fut:
            _hist_inflight.pop(target, None)


class ChatRequest(BaseModel):
    text: str
    machine_id: Optional[str] = None
    account: Optional[str] = None
    attachments: Optional[List[str]] = None
    timeout_sec: Optional[int] = None
    interrupt: Optional[bool] = True
    client_msg_id: Optional[str] = None
    trace_id: Optional[str] = None


class ClickRequest(BaseModel):
    text: str
    machine_id: Optional[str] = None
    account: Optional[str] = None
    client_msg_id: Optional[str] = None
    trace_id: Optional[str] = None


class DownloadRequest(BaseModel):
    url: str
    output_path: Optional[str] = None
    machine_id: Optional[str] = None
    account: Optional[str] = None


class CancelRequest(BaseModel):
    machine_id: Optional[str] = None
    account: Optional[str] = None


class RecycleRequest(BaseModel):
    machine_id: Optional[str] = None
    account: Optional[str] = None
    all: Optional[bool] = False
    reason: Optional[str] = "api_request"


_STATUS_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_STATUS_CACHE_TTL = 3.5  # 3.5秒短时复用，防高频状态轮询重复执行 Playwright DOM 探测


@app.get("/api/accounts")
async def list_accounts():
    """返回当前配置与活跃的所有账号清单 (SSOT)

    关键约束：绝不在本 handler（uvicorn 事件循环线程）里直接调用任何
    WebClient/Playwright 方法。2026-11-16 实证：旧代码在此直接调
    c.is_logged() -> locator.count() -> patchright _sync ->
    wait_for_future 的 finally 里 asyncio._set_running_loop(pw_loop)，
    把主线程的 running loop 换成了 playwright 的 loop，下一次
    uvicorn main_loop 的 asyncio.sleep(0.1) 即以
    "Task got Future attached to a different loop" 崩溃进程；
    三台 InstaBox 当天因此共崩溃 20 余次（截至 21:57 计 24 次）。
    252 用 patchright 1.63.0，其 _sync 的 _set_running_loop 不在
    finally 里，调用失败时不污染，故只表现为 logged_in 恒为 false
    而不崩溃。
    修复：登录探测走账号专有执行线程（run_for_account），2 秒超时后
    回退到 _last_logged_in 缓存；各账号并发探测，互不拖累。
    """
    conf = _load_machines_config()
    m_list = conf.get("machines", [])
    if not m_list:
        m_list = [{"id": k} for k in clients.keys()]

    async def _probe(acc: str, c: Any) -> Tuple[bool, bool]:
        if not c:
            return False, False
        # is_active 只读检查：_page_alive 不触发 start、不走 _sync，主线程安全。
        is_active = _page_alive(c)
        # 登录态默认值取上次成功探测的缓存（get_session_state 在执行线程里更新它）。
        is_logged = bool(getattr(c, "_last_logged_in", False))
        if not is_active:
            return False, is_logged
        try:
            # 登录探测必须在账号专有执行线程里跑（见本函数 docstring）。
            # 执行线程正忙（流式发信中）时 2 秒超时，回退缓存，不拖慢本接口。
            is_logged = bool(await asyncio.wait_for(
                run_for_account(acc, c.is_logged_in), timeout=2.0
            ))
        except Exception as e:
            logger.debug(f"[accounts] 账号 [{acc}] 登录探测跳过（回退缓存）: {e}")
        return is_active, is_logged

    probes = await asyncio.gather(*[
        _probe(m.get("id"), clients.get(m.get("id"))) for m in m_list
    ])
    res = []
    for m, (is_active, is_logged) in zip(m_list, probes):
        acc = m.get("id")
        mount_ok, mount_failed_at = _mount_fields(clients.get(acc))
        res.append({
            "id": acc,
            "display_name": m.get("display_name", acc),
            "platform": m.get("platform", "mesee"),
            "url": m.get("url", ""),
            "account": m.get("account", ""),
            "active": is_active,
            "logged_in": is_logged,
            "mount_ok": mount_ok,
            "mount_failed_at": mount_failed_at,
        })
    return {"success": True, "accounts": res}


@app.get("/api/health")
async def health_check():
    """存活探针（v2 §2.5.1，冻结接口 #5）：网关每 10s 探两个路由做故障切换。

    硬约束（与 /api/accounts 的 P0 修复同一条）：绝不在本 handler（uvicorn
    事件循环线程）里调用任何 WebClient/Playwright 方法——只读内存缓存。
    因此 logged_in 是"上次已知"（客户端不存在时为 null，未知不冒充已知；
    /api/status 把未知默认成 True 的乐观毛病这里不重复，见 N4）。
    epoch 变化 = daemon 重启过（网关据此让客户端走 turn-state 恢复）。
    """
    now = time.time()
    configured = _get_configured_account_ids()
    status = {}
    for acc in configured:
        c = clients.get(acc)
        lock = client_locks.get(acc)
        active_turn = None
        for (m, cid), t in _turns.items():
            if m == acc and t["state"] not in TERMINAL_TURN_STATES:
                active_turn = cid
                break
        mount_ok, mount_failed_at = _mount_fields(c)
        status[acc] = {
            # _page_alive 只读 impl 属性，不走 _sync，主线程安全（见其 docstring）。
            "active": bool(c is not None and _page_alive(c)),
            "logged_in": (bool(getattr(c, "_last_logged_in", False)) if c is not None else None),
            "busy": bool(lock.locked()) if lock is not None else False,
            "active_turn": active_turn,
            "mount_ok": mount_ok,
            "mount_failed_at": mount_failed_at,
        }
    return {
        "ok": True,
        "epoch": DAEMON_EPOCH,
        "build": DAEMON_BUILD,
        "version": DAEMON_VERSION,
        "uptime_s": round(now - DAEMON_BOOT_TIME, 1),
        "accounts": len(configured),
        "account_status": status,
    }


@app.get("/api/status")
async def get_status(machine_id: Optional[str] = Query(default=None), account: Optional[str] = Query(default=None)):
    """获取指定账号会话健康与登录状态"""
    target = normalize_account(machine_id or account or "agent-alpha")
    if _is_migrated(target):
        return _migrated_response(target)
    _touch_active(target)
    now = time.time()
    cached = _STATUS_CACHE.get(target)
    if cached and (now - cached[0] < _STATUS_CACHE_TTL):
        return cached[1]
    birth = _account_birth_time.get(target, now)
    last_act = _account_last_active.get(target, now)
    try:
        c = peek_client(target)
        if c is None:
            c = await run_for_account(target, get_client, target)
        lock = get_lock(target)
        if lock.locked():
            # 账号正在流式发信：执行线程被整段占用，状态查询不再排队，直接用客户端最近缓存返回忙碌态
            res = {
                "success": True,
                "machine_id": target,
                "logged_in": c._last_logged_in,
                "has_input": c._last_has_input,
                "url": c._last_url,
                "title": c._last_title,
                "is_locked": c.is_locked,
                "lock_reason": c.lock_reason,
                "is_rate_limited": c.is_rate_limited,
                "busy": True,
                "uptime_sec": round(now - birth, 1),
                "idle_sec": round(now - last_act, 1),
            }
            return res
        try:
            state = await asyncio.wait_for(run_for_account(target, c.get_session_state), timeout=1.5)
            res = {
                "success": True,
                "machine_id": target,
                "logged_in": state.logged_in,
                "has_input": state.has_input,
                "url": state.url,
                "title": state.title,
                "is_locked": c.is_locked,
                "lock_reason": c.lock_reason,
                "is_rate_limited": c.is_rate_limited,
                "busy": lock.locked(),
                "uptime_sec": round(now - birth, 1),
                "idle_sec": round(now - last_act, 1),
            }
            _STATUS_CACHE[target] = (now, res)
            return res
        except asyncio.TimeoutError:
            # 执行线程忙碌超时，使用客户端已知缓存保底返回忙碌态，杜绝下游超时误杀轮次
            return {
                "success": True,
                "machine_id": target,
                "logged_in": getattr(c, "_last_logged_in", True),
                "has_input": getattr(c, "_last_has_input", True),
                "url": getattr(c, "_last_url", os.environ.get("MESEE_URL", "")),
                "title": getattr(c, "_last_title", "Chat"),
                "is_locked": c.is_locked,
                "lock_reason": c.lock_reason,
                "is_rate_limited": c.is_rate_limited,
                "busy": True,
                "uptime_sec": round(now - birth, 1),
                "idle_sec": round(now - last_act, 1),
            }
    except Exception as e:
        logger.error(f"Status check failed for {target}: {e}")
        return {
            "success": False,
            "machine_id": target,
            "error": str(e),
            "logged_in": False,
            "busy": True,
        }


@app.get("/api/messages")
async def get_messages(
    limit: int = Query(default=10, ge=1, le=50),
    machine_id: Optional[str] = Query(default=None),
    account: Optional[str] = Query(default=None),
    since_version: Optional[str] = Query(default=None),
    force: bool = Query(default=False),
):
    """获取指定账号的最近聊天历史"""
    target = normalize_account(machine_id or account or "agent-alpha")
    if _is_migrated(target):
        return _migrated_response(target)
    # 不记「在看」：对账/机器列表类轮询也打 /api/messages，记了会让所有节点常驻每秒截图
    c = peek_client(target)
    if c is None:
        disk_msgs = _load_hist_disk_cache(target)
        if disk_msgs:
            # 浏览器冷启动在后台异步触发，前台先用持久化快照秒级返回，绝不阻塞下游导致 502
            asyncio.create_task(run_for_account(target, get_client, target))
            res = messages_response(target, disk_msgs[-limit:], since_version, False)
            res["warming_up"] = True
            return res
        try:
            c = await asyncio.wait_for(run_for_account(target, get_client, target), timeout=2.5)
        except asyncio.TimeoutError:
            return {
                "success": True,
                "changed": False,
                "version": "",
                "generating": False,
                "machine_id": target,
                "messages": [],
                "warming_up": True,
            }
    lock = get_lock(target)
    if lock.locked():
        # 账号正在流式发信：执行线程被整段占用，从客户端最新缓存或流式采样中合成即时消息返回，绝不阻塞
        cached = getattr(c, "_last_eval_messages", None)
        res_msgs = [m.to_dict() for m in cached] if cached else []
        active_prompt = getattr(c, "_active_prompt", None)
        active_cid = getattr(c, "_active_client_msg_id", None)
        if active_prompt:
            user_msg = f"你：{active_prompt}"
            if active_cid:
                present = any(m.get("role") == "user" and m.get("client_msg_id") == active_cid for m in res_msgs)
                uid = f"u-{active_cid}"
            else:
                present = bool(res_msgs) and res_msgs[-1].get("text") == user_msg
                uid = "u-" + hashlib.sha256(f"user:{active_prompt}:{len(res_msgs)}".encode("utf-8")).hexdigest()[:16]
            if not present:
                res_msgs.append({
                    "id": uid,
                    "role": "user",
                    "text": user_msg,
                    "buttons": [],
                    "images": [],
                    "files": [],
                    "client_msg_id": active_cid,
                })
        stream_data = getattr(c, "_latest_stream_data", None)
        # DOM 快照里本轮用户消息之后已有非空 assistant：以网页真相为准，不再叠加流式合成气泡
        dom_has_reply = False
        if active_cid:
            for k, m in enumerate(res_msgs):
                if m.get("role") == "user" and m.get("client_msg_id") == active_cid:
                    dom_has_reply = any(x.get("role") == "assistant" and (x.get("text") or x.get("buttons") or x.get("images")) for x in res_msgs[k + 1:])
        if stream_data and not dom_has_reply and (stream_data.get("text") or stream_data.get("buttons")):
            res_msgs.append({
                "id": f"s-{active_cid}" if active_cid else "live-streaming",
                "role": "assistant",
                "text": stream_data.get("text", ""),
                "buttons": stream_data.get("buttons", []),
                "images": stream_data.get("images", []),
                "files": stream_data.get("files", []),
            })
        final_msgs = res_msgs[-limit:] if res_msgs else []
        return messages_response(target, final_msgs, since_version, True)

    if not history_needs_scrape(c, force=force):
        return cached_history_response(target, c, limit, since_version, lock.locked())

    # 单飞：同账号已有抓取在跑就等它，结果共享
    inflight = _hist_inflight.get(target)
    if inflight is not None and not inflight.done():
        try:
            await asyncio.wait_for(asyncio.shield(inflight), timeout=8)
        except Exception:
            pass
        return cached_history_response(target, c, limit, since_version, lock.locked())

    await _history_scrape(target, c)
    return cached_history_response(target, c, limit, since_version, lock.locked())


@app.get("/api/dom_dump")
async def dom_dump(machine_id: Optional[str] = Query(default=None), account: Optional[str] = Query(default=None)):
    """获取指定账号无头浏览器的真实完整 DOM HTML"""
    target = normalize_account(machine_id or account or "agent-alpha")
    if _is_migrated(target):
        return _migrated_response(target)
    c = await run_for_account(target, get_client, target)
    html = await run_for_account(target, lambda: c.page.content())
    return Response(content=html, media_type="text/html")


@app.post("/api/eval")
async def eval_js(req: ClickRequest):
    target = normalize_account(req.machine_id or req.account or "agent-alpha")
    try:
        return await _eval_js_impl(req)
    finally:
        mark_history_dirty(target, reason="/api/eval")


async def _eval_js_impl(req: ClickRequest):
    """在指定账号无头浏览器上执行 JavaScript 表达式"""
    target = normalize_account(req.machine_id or req.account or "agent-alpha")
    if _is_migrated(target):
        return _migrated_response(target)
    c = peek_client(target)
    if c is None:
        c = await run_for_account(target, get_client, target)
    try:
        res = await run_for_account(target, lambda: c.page.evaluate(req.text))
    except Exception as e:
        # 调用方脚本本身的问题（如正则语法错误）返回结构化失败，不再抛 500 堆栈污染日志
        logger.warning(f"Eval failed for {target}: {e}")
        return {"success": False, "error": str(e)}
    return {"success": True, "result": res}


@app.get("/api/sidebar")
async def get_sidebar(machine_id: Optional[str] = Query(default=None), account: Optional[str] = Query(default=None)):
    """获取右侧状态栏"""
    target = normalize_account(machine_id or account or "agent-alpha")
    if _is_migrated(target):
        return _migrated_response(target)
    c = await run_for_account(target, get_client, target)
    sb = await run_for_account(target, c.get_sidebar_status)
    return {"success": True, "machine_id": target, "sidebar": sb.to_dict() if sb else None}


def _snap_response(img_bytes: bytes, cache_status: str, snap_age: Optional[int] = None, request: Optional[Request] = None) -> Response:
    etag = f'"{hashlib.md5(img_bytes).hexdigest()}"'
    headers = {
        "ETag": etag,
        "Cache-Control": "no-cache, must-revalidate",
        "X-Cache": cache_status,
    }
    if snap_age is not None:
        headers["X-Snap-Age-Ms"] = str(snap_age)
    if request is not None:
        inm = request.headers.get("if-none-match") or ""
        if inm and inm.strip() == etag:
            return Response(status_code=304, headers=headers)
    return Response(content=img_bytes, media_type=_snap_media_type(img_bytes), headers=headers)


@app.get("/api/screenshot")
async def get_screenshot(
    request: Request = None,
    machine_id: Optional[str] = Query(default=None),
    account: Optional[str] = Query(default=None),
    scale: float = Query(default=1.0, ge=0.1, le=1.0),
    quality: Optional[int] = Query(default=None, ge=10, le=100),
):
    """捕获指定账号无头浏览器的真实视口快照（用于前端画中画 / PIP 预览）"""
    target = normalize_account(machine_id or account or "agent-alpha")
    if _is_migrated(target):
        return _migrated_response(target)
    # 保温窗口按「这次请求之前」的节奏算：闲置账号的首个请求要能命中 5s 节奏的保温帧
    warm_window = _snap_fresh_window(target)
    _touch_view(target)
    c = peek_client(target)
    if c is None:
        c = await run_for_account(target, get_client, target)
    if not c or not _page_alive(c):
        # 页面未建或已关闭：经执行线程重建（get_client 会探活并重建）。
        # 绝不在主线程读 c.page——其 auto-start 会把 patchright 同步 API
        # 拽进 uvicorn 线程，污染事件循环（见 list_accounts 注记）。
        try:
            c = await asyncio.wait_for(run_for_account(target, get_client, target), timeout=20.0)
        except Exception:
            c = None
    if not c or not _page_alive(c):
        raise HTTPException(status_code=503, detail="Browser not available")

    # 1. 快速旁路：如果该账号正在执行流式发信，或者缓存快照非常新鲜（< 1.5s），直接毫秒级返回
    lock = get_lock(target)
    now_t = time.time()
    if c.last_screenshot_bytes:
        age = now_t - c.last_screenshot_time if isinstance(c.last_screenshot_time, (int, float)) else 1e9
        if lock.locked() or age < 1.5:
            return _snap_response(c.last_screenshot_bytes, "HIT", int(age * 1000), request)
        # 保温命中：热窗口内直接回，同时后台补一帧新的
        if age < warm_window:
            t = asyncio.create_task(_snap_refresh(target, c, scale=scale))
            _background_tasks.add(t)
            t.add_done_callback(_background_tasks.discard)
            return _snap_response(c.last_screenshot_bytes, "HIT", int(age * 1000), request)

    snap_q = quality or SNAP_QUALITY

    def _snap():
        if hasattr(c, "capture_screenshot") and callable(getattr(c, "capture_screenshot")):
            try:
                res = c.capture_screenshot(quality=snap_q, scale=scale)
            except TypeError:
                res = c.capture_screenshot(quality=snap_q)
            if isinstance(res, (bytes, bytearray)):
                return res
        return c.page.screenshot(type="jpeg", quality=snap_q)

    try:
        # 有快照时等 2.0s 超时降级；冷启动无快照时宽容等待 5.0s
        snap_timeout = 2.0 if c.last_screenshot_bytes else 5.0
        img_bytes = await asyncio.wait_for(run_for_account(target, _snap), timeout=snap_timeout)
        return _snap_response(img_bytes, "MISS", None, request)
    except (asyncio.TimeoutError, Exception) as e:
        if c.last_screenshot_bytes:
            return _snap_response(c.last_screenshot_bytes, "FALLBACK", None, request)
        logger.error(f"截图失败且无快照缓存: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/stream")
async def stream_viewport(
    machine_id: Optional[str] = Query(default=None),
    account: Optional[str] = Query(default=None),
    fps: int = Query(default=6, ge=1, le=12),
):
    """原生 MJPEG 高帧率双工视频流 (multipart/x-mixed-replace; boundary=frame)"""
    target = normalize_account(machine_id or account or "agent-alpha")
    if _is_migrated(target):
        return _migrated_response(target)
    _touch_view(target)
    c = peek_client(target)
    if c is None:
        c = await run_for_account(target, get_client, target)
    if not c or not _page_alive(c):
        # 页面未建或已关闭：经执行线程重建（get_client 会探活并重建）。
        # 绝不在主线程读 c.page——其 auto-start 会把 patchright 同步 API
        # 拽进 uvicorn 线程，污染事件循环（见 list_accounts 注记）。
        try:
            c = await asyncio.wait_for(run_for_account(target, get_client, target), timeout=20.0)
        except Exception:
            c = None
    if not c or not _page_alive(c):
        raise HTTPException(status_code=503, detail="Browser not available")

    # 首帧秒开保障：若当前无快照，主动尝试抓取首帧，绝不让推流在 0 帧状态挂起
    if not c.last_screenshot_bytes and not get_lock(target).locked():
        try:
            c.last_screenshot_bytes = await asyncio.wait_for(
                run_for_account(target, c.capture_screenshot, 55),
                timeout=2.0
            )
        except Exception as e:
            logger.debug(f"首帧强制截屏异常: {e}")

    async def _frame_generator():
        last_hash = None
        frame_interval = 1.0 / fps
        last_sent_t = time.time()
        try:
            # 1. 首帧秒开：如果存在内存快照，0ms 立即推出第一帧
            if c.last_screenshot_bytes:
                yield (
                    b"--frame\r\n"
                    b"Content-Type: image/jpeg\r\n\r\n"
                    + c.last_screenshot_bytes
                    + b"\r\n"
                )
                last_hash = hash(c.last_screenshot_bytes[:256])

            lock = get_lock(target)
            while True:
                t0 = time.time()
                cur_bytes = None
                # 若正处于流式生成，直接读取 client.stream_message 自动维持的极速快照
                if lock.locked():
                    cur_bytes = c.last_screenshot_bytes
                    # 锁占用期间执行线程被 stream_message 独占：只读快照，绝不向单线程执行器排队截图
                    # （wait_for 超时只取消等待，排队任务仍会在流结束后集中执行并卡住消息接口）
                else:
                    # 空闲时通过 CDP 硬件加速毫秒级捕获（~35ms）
                    try:
                        cur_bytes = await run_for_account(target, c.capture_screenshot, 55)
                    except Exception as snap_err:
                        logger.debug(f"Stream capture frame err: {snap_err}")
                        cur_bytes = c.last_screenshot_bytes

                if cur_bytes:
                    cur_hash = hash(cur_bytes[:256])
                    if cur_hash != last_hash or (t0 - last_sent_t >= 1.0):
                        last_hash = cur_hash
                        last_sent_t = t0
                        yield (
                            b"--frame\r\n"
                            b"Content-Type: image/jpeg\r\n\r\n"
                            + cur_bytes
                            + b"\r\n"
                        )

                elapsed = time.time() - t0
                sleep_sec = max(0.04, frame_interval - elapsed)
                await asyncio.sleep(sleep_sec)
        except (asyncio.CancelledError, GeneratorExit):
            logger.debug(f"Client disconnected from stream: {target}")

    return StreamingResponse(
        _frame_generator(),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "close",
        },
    )


@app.post("/api/download")
async def download_media_endpoint(req: DownloadRequest):
    """通过常驻浏览器的上下文下载图片或文件（完美保留鉴权 Cookie 与 Blob 支持）"""
    target = normalize_account(req.machine_id or req.account or "agent-alpha")
    if _is_migrated(target):
        return _migrated_response(target)
    c = await run_for_account(target, get_client, target)
    if req.output_path:
        # 路径穿越防护：仅允许在项目根目录或 /tmp 目录内落盘，杜绝逃逸到系统敏感路径
        resolved = os.path.abspath(req.output_path)
        allowed_dirs = [os.path.abspath(CUR_DIR), "/tmp"]
        if not any(resolved == ad or resolved.startswith(ad + os.sep) for ad in allowed_dirs):
            raise HTTPException(status_code=400, detail="Disallowed output directory path")
        save_path = resolved
    else:
        save_path = os.path.join(CUR_DIR, "downloads", f"file_{int(time.time())}")
    try:
        saved = await run_for_account(target, c.download_media, req.url, save_path)
        return {"success": True, "machine_id": target, "saved_path": saved}
    except Exception as e:
        logger.error(f"下载资源失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/click")
async def click_button(req: ClickRequest, request: Request = None):
    target = normalize_account(req.machine_id or req.account or "agent-alpha")
    trace_id = None
    if request is not None:
        trace_id = sanitize_trace_id(request.headers.get("X-Trace-Id"))
    trace_id = trace_id or sanitize_trace_id(req.trace_id) or new_trace_id()
    with _trace_ctx(trace_id, target):
        try:
            return await _click_button_impl(req)
        finally:
            mark_history_dirty(target, reason="/api/click")


def _click_bubble_found(c: Any, before_ids: set, cid: Optional[str], btn_text: str) -> Optional[str]:
    """在历史缓存里找点击后新出现的用户气泡（v2 §2.2.4 的 daemon 侧验证）。
    只认点击前不存在的气泡（before_ids 之外），按 client_msg_id 或归一化文本
    匹配；缓存不可读（非 list）时返回 None（调用方据此提前给结论，不空等）。
    返回气泡 id，未找到返回 None。"""
    msgs = getattr(c, "_last_eval_messages", None)
    if not isinstance(msgs, list):
        return None
    norm_btn = normalize_user_text(btn_text)
    for m in reversed(msgs):
        if getattr(m, "role", None) != "user":
            continue
        mid = getattr(m, "id", None)
        if not mid or mid in before_ids:
            continue
        if cid and getattr(m, "client_msg_id", None) == cid:
            return mid
        if norm_btn and normalize_user_text(getattr(m, "text", "")) == norm_btn:
            return mid
    return None


async def _verify_click(target: str, c: Any, req: ClickRequest,
                        before_ids: set, allow_scrape: bool) -> Tuple[Optional[bool], bool, Optional[str]]:
    """点击验证（v2 §2.2.4）：等最多 CLICK_VERIFY_SEC，看页面是否渲染出新用户气泡。
    返回 (verified, approval_button, dom_msg_id)：
      - 审批按钮：(None, True, None)——审批按钮本来就不产生气泡，verified=null
        表示"不适用"，调用方不得做发送兜底；
      - 找到气泡：(True, False, 气泡 id)；
      - 等满超时 / 缓存不可读：(False, False, None)——不是错误，是事实，调用方
        按自己的规则决定是否发送兜底（bridge ctl.py / 网关各行其是）。
    allow_scrape=True（直点路径，本请求持有锁、执行线程空闲）时主动对账；
    False（排队点击路径，流式占用执行线程）时只轮询缓存——绝不在流式期间往
    单线程执行器排抓取（排队的活 wait_for 取消不掉，会在流结束后集中执行）。
    """
    if is_approval_button_text(req.text):
        return None, True, None
    deadline = time.time() + CLICK_VERIFY_SEC
    scraped_once = False
    last_scrape = 0.0
    while True:
        found = _click_bubble_found(c, before_ids, req.client_msg_id, req.text)
        if found:
            return True, False, found
        if not isinstance(getattr(c, "_last_eval_messages", None), list):
            if allow_scrape and not scraped_once:
                pass  # 冷 daemon 还没抓过一次：先抓一次再下结论
            else:
                return False, False, None
        now = time.time()
        if now >= deadline:
            return False, False, None
        if allow_scrape and (now - last_scrape) >= HIST_FAST_SEC:
            inflight = _hist_inflight.get(target)
            if inflight is None or inflight.done():
                scraped_once = True
                last_scrape = now
                try:
                    await asyncio.wait_for(
                        _history_scrape(target, c),
                        timeout=max(0.5, min(8.0, deadline - now)),
                    )
                except Exception:
                    pass
                continue  # 抓完立即再查缓存
        await asyncio.sleep(min(CLICK_VERIFY_POLL_SEC, max(0.0, deadline - time.time())))


async def _click_success_response(target: str, c: Any, req: ClickRequest,
                                before_ids: set, allow_scrape: bool) -> Dict[str, Any]:
    """点击成功后的统一响应：带上验证结果（v2 §2.2.4 冻结字段）。
    verified/approval_button/dom_msg_id 是新增字段，旧调用方只读 success/clicked，不受影响。"""
    verified, approval, dom_id = await _verify_click(target, c, req, before_ids, allow_scrape)
    return {"success": True, "clicked": req.text, "machine_id": target,
            "verified": verified, "approval_button": approval, "dom_msg_id": dom_id}


async def _click_button_impl(req: ClickRequest):
    """拟人点击页面上的特定操作按钮"""
    target = normalize_account(req.machine_id or req.account or "agent-alpha")
    if _is_migrated(target):
        return _migrated_response(target)
    c = peek_client(target)
    if c is None:
        c = await run_for_account(target, get_client, target)
    lock = get_lock(target)
    # 验证基线：点击前已有的用户气泡 id（只认之后新出现的，见 _click_bubble_found）。
    _cached = getattr(c, "_last_eval_messages", None)
    _cached_list = _cached if isinstance(_cached, list) else []
    before_ids = {m.id for m in _cached_list
                  if getattr(m, "role", None) == "user" and getattr(m, "id", None)}

    # 注意：不得改写 _active_prompt（流式进行中改写会让合成用户气泡变成按钮文字）

    # 若该账号正处于 stream_message 运行锁中，将点击委托给推流线程内部的 action_queue，杜绝并发死锁
    if lock.locked() and hasattr(c, "action_queue"):
        done_ev = threading.Event()
        res_box = {"done": done_ev, "result": False, "error": None, "cancelled": False, "expired": False, "executed": False}
        if req.client_msg_id and hasattr(c, "register_pending_client_msg"):
            c.register_pending_client_msg(req.client_msg_id, req.text)
        c.action_queue.put(("click", req.text, res_box))
        loop = asyncio.get_running_loop()
        finished = await loop.run_in_executor(None, lambda: done_ev.wait(timeout=15.0))
        if not finished:
            # 宽限 3 秒：排队项可能刚被取走正在点击（human_click 本身约 2 秒），等它落地再下结论
            finished = await loop.run_in_executor(None, lambda: done_ev.wait(timeout=3.0))
        if not res_box.get("result") and not res_box.get("executed"):
            # 撤销还没被执行的排队项：worker 执行前会检查 cancelled，杜绝「先报失败、事后补点」
            res_box["cancelled"] = True
        if res_box.get("result"):
            # 排队点击成功：流式仍在占用执行线程，验证只轮询缓存（不主动抓取）。
            return await _click_success_response(target, c, req, before_ids, allow_scrape=False)
        if res_box.get("executed"):
            # 排队点击真的执行过了：如实回报它的结果
            if res_box.get("error"):
                raise HTTPException(status_code=500, detail=res_box["error"])
            raise HTTPException(status_code=404, detail=f"未找到按钮: {req.text}")
        if not finished and lock.locked():
            # 等满 18 秒还在生成：如实报忙；排队项已撤销，不会补点
            raise HTTPException(status_code=504, detail="对方正在生成中，点击等待超时（排队已取消，不会补点）")
        # 排队项从未被执行、且流已结束（随流结束被置 expired，或等待期间流刚好结束）：走直点兜底。
        # 先等锁真正空闲（上限 5 秒）；拿到锁后再复查一次 res_box，排队点击若刚执行完就不重点。
        acquired = False
        for _ in range(50):
            if not lock.locked():
                await lock.acquire()
                acquired = True
                break
            await asyncio.sleep(0.1)
        if not acquired:
            raise HTTPException(status_code=504, detail="对方正在生成中，点击未能执行")
        try:
            if res_box.get("result"):
                # 排队点击在等锁期间刚执行完：流已结束、执行线程空闲，可主动对账验证。
                return await _click_success_response(target, c, req, before_ids, allow_scrape=True)
            ok = await run_for_account(target, c.click_action, req.text, req.client_msg_id)
            if not ok:
                raise HTTPException(status_code=404, detail=f"未找到按钮: {req.text}")
            return await _click_success_response(target, c, req, before_ids, allow_scrape=True)
        finally:
            lock.release()

    async with lock:
        ok = await run_for_account(target, c.click_action, req.text, req.client_msg_id)
        if not ok:
            raise HTTPException(status_code=404, detail=f"未找到按钮: {req.text}")
        return await _click_success_response(target, c, req, before_ids, allow_scrape=True)


@app.post("/api/cancel")
async def cancel_stream_endpoint(req: CancelRequest):
    """主动中断指定账号当前的流式任务并释放执行锁"""
    target = normalize_account(req.machine_id or req.account or "agent-alpha")
    mark_history_dirty(target, reason="cancel_stream_endpoint")
    ev = active_abort_events.get(target)
    if ev:
        ev.set()
        logger.info(f"账号 [{target}] 收到外部取消请求，已触发流式中断信号")
        return {"success": True, "cancelled": True, "machine_id": target}
    return {"success": True, "cancelled": False, "message": "No active stream", "machine_id": target}


@app.post("/api/interrupt")
async def interrupt_endpoint(req: CancelRequest):
    """主动打断指定账号的网页生成，并中断当前运行的流"""
    target = normalize_account(req.machine_id or req.account or "agent-alpha")
    mark_history_dirty(target, reason="interrupt_endpoint")
    ev = active_abort_events.get(target)
    stopped = False
    if ev:
        ev.set()
        stopped = True
        logger.info(f"账号 [{target}] 收到外部打断请求，已触发流式中断信号")
    else:
        c = peek_client(target)
        if c:
            try:
                # D1：stop_generation 现含点击后验证 + 最多一次重试，最坏约 5s；
                # 1.5s 会在验证中途截断调用、把“未知”报成失败，须大于验证预算。
                stopped = await asyncio.wait_for(run_for_account(target, c.stop_generation), timeout=6.0)
            except Exception as e:
                logger.warning(f"直接调用 stop_generation 失败: {e}")
    return {"success": True, "interrupted": stopped, "machine_id": target}


@app.post("/api/recycle")
async def recycle_endpoint(req: RecycleRequest):
    """主动触发账号的常驻浏览器软回收与内存释放"""
    if req.all:
        targets = list(clients.keys())
        results = {}
        for acc in targets:
            results[acc] = await recycle_account(acc, reason=req.reason or "api_all")
        return {"success": True, "recycled": results}
    target = normalize_account(req.machine_id or req.account or "agent-alpha")
    ok = await recycle_account(target, reason=req.reason or "api_single")
    return {"success": ok, "account": target}


def _subscribe_response(turn: Dict[str, Any]) -> StreamingResponse:
    """给一个已存在的轮次开一个 SSE 订阅流（重连 / 重复 POST 共用，§2.3.3）。
    活跃轮次：先发 resumed（含已累积文本），再转发新事件；终态轮次：直接回放
    终结事件后关闭。订阅者与主 SSE 共享同一批事件（_turn_publish 广播）。"""
    async def _gen():
        with _trace_ctx(turn["trace_id"], turn["machine_id"]):
            if turn["state"] in TERMINAL_TURN_STATES:
                term = turn.get("_terminal_event")
                if term is not None:
                    yield f"data: {json.dumps(term)}\n\n"
                return
            q: asyncio.Queue = asyncio.Queue(maxsize=1000)
            turn["_subscribers"].append(q)
            try:
                resumed = _turn_enrich(turn, {"type": "status", "status": "resumed",
                                              "text_so_far": turn["text"]})
                yield f"data: {json.dumps(resumed)}\n\n"
                while True:
                    try:
                        item = await asyncio.wait_for(q.get(), timeout=SSE_HEARTBEAT_SEC)
                    except asyncio.TimeoutError:
                        yield ": ping\n\n"
                        continue
                    yield f"data: {json.dumps(item)}\n\n"
                    if item.get("type") in ("done", "error", "interrupted"):
                        break
            except (asyncio.CancelledError, GeneratorExit):
                raise
            finally:
                try:
                    turn["_subscribers"].remove(q)
                except ValueError:
                    pass

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/chat/stream/{client_msg_id}")
async def chat_stream_reattach(client_msg_id: str, machine_id: Optional[str] = Query(default=None)):
    """断流重连（v2 §2.3.3，冻结接口 #4）：挂到进行中的轮次继续收事件；
    轮次已终态时回放终结事件；未知 cid 时 404（调用方回落到 history 对账）。"""
    # 直接调用（测试）时 Query 默认值不会被 FastAPI 换成 None：非 str 一律当没给。
    if not isinstance(machine_id, str):
        machine_id = None
    turn = _turn_find(client_msg_id, machine_id)
    if turn is None:
        raise HTTPException(status_code=404, detail="unknown client_msg_id")
    return _subscribe_response(turn)


@app.get("/api/chat/{client_msg_id}")
async def chat_turn_state(client_msg_id: str, machine_id: Optional[str] = Query(default=None)):
    """轮次状态查询（v2 §2.3.2，冻结接口 #3）：一次调用回答"这条发送怎么样了"。
    只读内存，不碰 Playwright。404 = 本 uptime 内没见过这个 cid（重启后、或
    v2 之前的发送），调用方回落到 history 对账。"""
    # 直接调用（测试）时 Query 默认值不会被 FastAPI 换成 None：非 str 一律当没给。
    if not isinstance(machine_id, str):
        machine_id = None
    turn = _turn_find(client_msg_id, machine_id)
    if turn is None:
        raise HTTPException(status_code=404, detail="unknown client_msg_id")
    return _turn_public(turn)


@app.post("/api/chat")
async def chat_stream(req: ChatRequest, request: Request = None):
    """向指定账号发送消息并通过 Server-Sent Events (SSE) 逐字流式返回回复

    v2 §2.2.1 发送协议（A1 内存版）：
    - client_msg_id 是幂等键：已送达的 cid 重发 → 409 + 已记录的结果（不重打字）；
      进行中的 cid 重发 → 挂到同一条流；终态失败且未送达的 cid → 允许重发。
      没给 cid 的旧调用方（turns 路径）由 daemon 生成 srv-<16hex>，行为与旧版一致。
    - trace_id 来自 X-Trace-Id 头或 body，缺失时生成；跟全部 SSE 事件与日志走。
    - 冷启动与排队等锁都有界（各 60s，§2.2.2），超时给明确的终结 error 事件，
      不再无界挂起（F7/F8）。
    - 流一定以一个终结事件结束（done/error/interrupted）：producer 正常结束却
      没给终结事件时，泵任务补一个 error，绝不裸 EOF（§2.3.5 终结集）。
    """
    target = normalize_account(req.machine_id or req.account or "agent-alpha")
    if _is_migrated(target):
        return _migrated_response(target)
    prompt = req.text.strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="Text cannot be empty")

    cid = (req.client_msg_id or "").strip() or f"srv-{secrets.token_hex(8)}"
    trace_id = None
    if request is not None:
        trace_id = sanitize_trace_id(request.headers.get("X-Trace-Id"))
    trace_id = trace_id or sanitize_trace_id(req.trace_id) or new_trace_id()
    # 请求任务内设置 trace 上下文（任务随响应结束，值不泄漏到别的请求）；
    # 生成器与泵任务继承它，生产者线程在入口显式 set（线程不继承 ContextVar）。
    TRACE_ID_CTX.set(trace_id)
    TRACE_MACHINE_CTX.set(target)

    c_touch = peek_client(target)
    if c_touch:
        c_touch._last_interactive_at = time.time()

    logger.info(f"收到发信请求: 目标账号=[{target}] (请求传入 machine_id=[{req.machine_id}]), 提示词: {prompt[:60]}")
    existing = _turn_get(target, cid)
    if existing is not None:
        if existing["_sent"]:
            logger.info(f"重复 client_msg_id（已送达，直接回放结果，不重发）: {cid}")
            return JSONResponse(status_code=409, content={
                "detail": "duplicate client_msg_id",
                "outcome": _turn_public(existing),
            })
        if existing["state"] not in TERMINAL_TURN_STATES:
            logger.info(f"重复 client_msg_id（进行中，挂到同一条流）: {cid}")
            return _subscribe_response(existing)
        logger.info(f"client_msg_id 曾失败且未送达，允许重发: {cid}")
    turn = _turn_create(target, cid, trace_id)

    c = peek_client(target)
    if c is not None and c.is_locked:
        _turn_publish(turn, {"type": "error", "code": "locked_423",
                             "message": f"安全挑战锁定熔断: {c.lock_reason}"})
        raise HTTPException(status_code=423, detail=f"安全挑战锁定熔断: {c.lock_reason}")

    lock = get_lock(target)
    abort_ev = threading.Event()

    async def event_generator():
        nonlocal c
        cold_task = None
        out = None
        phase = "cold"  # cold → lockwait → locked → pumping（取消时按阶段清理）
        with _trace_ctx(trace_id, target):
            try:
                # --- 冷启动：有界 60s，每 5s 发 starting 进度（§2.2.1 step 4）---
                # 原先 get_client 在 handler 里无界等，浏览器起来前全程零字节（F8）。
                if c is None:
                    cold_started = time.time()
                    start_ev = {"type": "status", "status": "starting", "elapsed_s": 0}
                    _turn_apply_event(turn, start_ev)
                    yield f"data: {json.dumps(_turn_enrich(turn, start_ev))}\n\n"
                    cold_deadline = cold_started + COLD_START_SEC
                    cold_task = asyncio.create_task(run_for_account(target, get_client, target))
                    try:
                        while True:
                            remaining = cold_deadline - time.time()
                            if remaining <= 0:
                                cold_task.cancel()
                                try:
                                    c = await cold_task
                                except asyncio.CancelledError:
                                    c = None  # 真超时：任务被取消
                                except Exception as e:
                                    # 任务本身在超时前已失败：如实报失败，不伪装成超时
                                    logger.error(f"账号 [{target}] 冷启动失败: {e}")
                                    err = {"type": "error", "code": "cold_start_failed",
                                           "message": f"浏览器启动失败: {e}"}
                                    yield f"data: {json.dumps(_turn_publish(turn, err))}\n\n"
                                    return
                                if c is not None:
                                    break  # 浏览器恰好在超时瞬间就绪：继续，不报错
                                err = {"type": "error", "code": "cold_start_timeout",
                                       "message": f"浏览器启动超过 {COLD_START_SEC:.0f}s 未就绪"}
                                yield f"data: {json.dumps(_turn_publish(turn, err))}\n\n"
                                return
                            try:
                                c = await asyncio.wait_for(
                                    asyncio.shield(cold_task),
                                    timeout=min(COLD_START_PROGRESS_SEC, remaining))
                                break
                            except asyncio.TimeoutError:
                                ev = {"type": "status", "status": "starting",
                                      "elapsed_s": int(time.time() - cold_started)}
                                _turn_apply_event(turn, ev)
                                yield f"data: {json.dumps(_turn_enrich(turn, ev))}\n\n"
                    except Exception as e:
                        # get_client 本身失败（如 cookie 缺失）：如实报错，不伪装成超时。
                        # CancelledError/GeneratorExit 是 BaseException，不会被这里截住，
                        # 由外层 handler 按阶段清理。
                        logger.error(f"账号 [{target}] 冷启动失败: {e}")
                        err = {"type": "error", "code": "cold_start_failed",
                               "message": f"浏览器启动失败: {e}"}
                        yield f"data: {json.dumps(_turn_publish(turn, err))}\n\n"
                        return
                    if c is not None and c.is_locked:
                        err = {"type": "error", "code": "locked_423",
                               "message": f"安全挑战锁定熔断: {c.lock_reason}"}
                        yield f"data: {json.dumps(_turn_publish(turn, err))}\n\n"
                        return

                # 如果当前账号已有流式任务在执行，且允许打断（默认开启打断）：立即打断前序任务，零排队直通！
                if lock.locked() and getattr(req, "interrupt", True):
                    logger.info(f"账号 [{target}] 正在执行前序流，收到新发信请求，正在主动打断前序任务以实现即时响应...")
                    ev = active_abort_events.get(target)
                    if ev:
                        # 信号触发流式工作线程就地调用 stop_generation 并退出，避免跨线程排队死锁
                        ev.set()
                    elif c:
                        try:
                            await asyncio.wait_for(run_for_account(target, c.stop_generation), timeout=0.5)
                        except Exception as e:
                            logger.warning(f"打断前序任务失败: {e}")
                    for _ in range(50):
                        if not lock.locked():
                            break
                        await asyncio.sleep(0.02)

                # 发信与 HTTP 连接解耦：
                #   - 后台泵任务持有账号锁、消费 stream_message 直到结束，再释放锁；
                #   - 客户端断开（刷新页面 / workbench 重启 / 代理断流）只停止向该连接推送，网页继续生成；
                #   - 只有显式打断（/api/interrupt、/api/cancel、interrupt=True 的新发信）才会 stop_generation。
                # 排队等锁时每 SSE_HEARTBEAT_SEC 发一条 SSE 注释心跳：长生成期间排队的请求
                # 否则全程零字节，客户端读超时切断后消息静默丢失（DOM 无痕、对账查不到）。
                # 注意：wait_for 超时取消后重新排队会回到 FIFO 队尾；本服务每账号同时排队
                # 的请求极少（bridge 单发 + 面板），实际不会饿死。
                phase = "lockwait"
                lock_deadline = time.time() + LOCK_WAIT_SEC
                while True:
                    remaining = lock_deadline - time.time()
                    if remaining <= 0:
                        err = {"type": "error", "code": "queue_timeout",
                               "message": f"排队等待超过 {LOCK_WAIT_SEC:.0f}s，对方可能卡住了"}
                        yield f"data: {json.dumps(_turn_publish(turn, err))}\n\n"
                        return
                    try:
                        await asyncio.wait_for(lock.acquire(), timeout=min(SSE_HEARTBEAT_SEC, remaining))
                        break
                    except asyncio.TimeoutError:
                        yield ": ping\n\n"
                phase = "locked"
                active_abort_events[target] = abort_ev
                q: "queue.Queue" = queue.Queue()
                out = asyncio.Queue(maxsize=1000)
                turn["_subscribers"].append(out)
                loop = asyncio.get_running_loop()

                def _producer():
                    # 线程不继承 ContextVar：入口显式 set，退出时恢复，
                    # 否则流式期间的日志拿不到 trace id（§2.6.1）。
                    _pt1 = TRACE_ID_CTX.set(trace_id)
                    _pt2 = TRACE_MACHINE_CTX.set(target)
                    try:
                        seen_text = ""
                        for ev in c.stream_message(prompt, req.attachments, req.timeout_sec, abort_event=abort_ev, client_msg_id=cid):
                            if abort_ev.is_set():
                                # 被打断：给客户端一个明确的终结事件，而不是静默 EOF。
                                # 旧行为：EOF 无 done，客户端分不清「被打断」与「断线」。
                                # 新事件类型对现有客户端透明（bridge 与面板都忽略未知类型，
                                # 随后照旧走 history 对账）。
                                # D1：打断瞬间 stream_message 尾部的 done 可能携带着
                                # 流式增量之后又多出的文本（页面在点击 Stop 后仍吐了
                                # 几个字）：把 done 相对已发增量的多出部分先补一个
                                # delta 再发 interrupted，轮次文本才不会冻结在打断点。
                                if isinstance(ev, dict) and ev.get("type") == "done":
                                    full = ev.get("full_text") or ""
                                    if len(full) > len(seen_text) and full.startswith(seen_text):
                                        q.put({"type": "delta", "text": full[len(seen_text):]})
                                q.put({"type": "interrupted", "message": "stream interrupted"})
                                break
                            if isinstance(ev, dict) and ev.get("type") == "delta":
                                seen_text += ev.get("text") or ""
                            q.put(ev)
                    except Exception as e:
                        logger.error(f"stream_message error for {target}: {e}", exc_info=True)
                        err_s = str(e).lower()
                        if "playwright sync api inside the asyncio loop" in err_s or "target page, context or browser has been closed" in err_s:
                            logger.warning(f"账号 [{target}] 检测到流式中连接失效（{e}），回收客户端缓存")
                            clients.pop(target, None)
                            reset_executor(target)
                        q.put({"type": "error", "message": str(e)})
                    finally:
                        q.put(None)
                        TRACE_ID_CTX.reset(_pt1)
                        TRACE_MACHINE_CTX.reset(_pt2)

                async def _pump():
                    try:
                        fut = loop.run_in_executor(get_executor(target), _producer)
                        while True:
                            item = await loop.run_in_executor(None, q.get)
                            if item is None:
                                break
                            _turn_publish(turn, item)
                        try:
                            await fut
                        except Exception:
                            pass
                    finally:
                        # 保证：流一定以一个终结事件结束。producer 正常结束却没给
                        # 终结事件（stream_message 提前 return 的 bug 路径）时，
                        # 在这里补一个 error，绝不让订阅者看到裸 EOF（§2.3.5）。
                        if turn["state"] not in TERMINAL_TURN_STATES:
                            try:
                                _turn_publish(turn, {"type": "error", "code": "sample_failed",
                                                     "message": "stream ended without a terminal event"})
                            except Exception:
                                pass
                        if active_abort_events.get(target) is abort_ev:
                            active_abort_events.pop(target, None)
                        # 流结束：让还排在 action_queue 里的点击失效并唤醒等待方（点击接口会走直点兜底），杜绝跨流补点
                        if hasattr(c, "expire_queued_actions"):
                            try:
                                c.expire_queued_actions("生成已结束，排队点击已失效")
                            except Exception:
                                pass
                        mark_history_dirty(target, c, "发信流结束")
                        if lock.locked():
                            lock.release()

                pump_task = asyncio.create_task(_pump())
                _background_tasks.add(pump_task)
                pump_task.add_done_callback(_background_tasks.discard)
                phase = "pumping"

                # 获取执行锁后，立即通知调度器已进入键入与执行状态
                # （typing 由生成器直发，不经过订阅广播：订阅者挂上来时拿 resumed，
                #  不需要补一个过期的 typing；直发也避免主路收到两次 typing。）
                typing_ev = {"type": "status", "status": "typing", "message": "已开始键入并发送至页面"}
                _turn_apply_event(turn, typing_ev)
                yield f"data: {json.dumps(_turn_enrich(turn, typing_ev))}\n\n"
                while True:
                    try:
                        item = await asyncio.wait_for(out.get(), timeout=SSE_HEARTBEAT_SEC)
                    except asyncio.TimeoutError:
                        # 流事件间隙心跳：取消 Queue.get 不丢消息（条目仍在队列里，下轮重取）
                        yield ": ping\n\n"
                        continue
                    yield f"data: {json.dumps(item)}\n\n"
                    if item.get("type") in ("done", "error", "interrupted"):
                        break
            except (asyncio.CancelledError, GeneratorExit):
                if cold_task is not None and not cold_task.done():
                    # 只取消等待：执行线程里的 get_client 无法中断（R3），完成后
                    # 进 clients 缓存供下次请求用。
                    cold_task.cancel()
                # 已终态的轮次（queue_timeout/cold_start_timeout 等 error 已发布，
                # 客户端恰在投递那一刻断开）必须保留记录：重发与状态查询都依赖它。
                # 只有"还没开始"（没打字、没送达、没终结）的轮次才丢弃。
                already_terminal = turn["state"] in TERMINAL_TURN_STATES
                if phase in ("cold", "lockwait"):
                    if not already_terminal:
                        _turn_discard(target, cid)
                        logger.info(f"客户端在等待阶段断开，账号 [{target}] 未开始的轮次已丢弃")
                    else:
                        logger.info(f"客户端在等待阶段断开，账号 [{target}] 的轮次已终态，保留记录")
                elif phase == "locked":
                    # 锁已拿到但泵还没起（无 await 点，实际到不了）：放锁、清 abort 注册。
                    if active_abort_events.get(target) is abort_ev:
                        active_abort_events.pop(target, None)
                    if lock.locked():
                        lock.release()
                    if not already_terminal:
                        _turn_discard(target, cid)
                        logger.info(f"客户端在锁等待后断开，账号 [{target}] 未开始的轮次已丢弃")
                    else:
                        logger.info(f"客户端在锁等待后断开，账号 [{target}] 的轮次已终态，保留记录")
                else:
                    # pumping：泵任务独立运行，客户端断开不打断网页生成（C6）。
                    logger.info(f"客户端断开连接，账号 [{target}] 的网页生成继续在后台进行（不打断）")
                raise
            finally:
                if out is not None:
                    try:
                        turn["_subscribers"].remove(out)
                    except ValueError:
                        pass

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


def main():
    logger.info(f"Starting Web Auto Daemon on {HOST}:{PORT}")
    uvicorn.run(app, host=HOST, port=PORT, log_level="info", timeout_graceful_shutdown=2.0)


if __name__ == "__main__":
    main()
