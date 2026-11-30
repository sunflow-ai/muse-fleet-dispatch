# -*- coding: utf-8 -*-
"""直通网关模块 (Live Gateway)

实现前端面板与无头浏览器引擎 (web-auto on 127.0.0.1:8920) 之间的全双工直通交互。
热路径（Hot Path）彻底剥离 SQLite turns/events 表与排他锁，提供：
1. GET /live/:account/history   - 真实网页 DOM 会话历史直读 (SSOT)
2. GET /live/:account/status    - 浏览器会话与登录状态直查
3. GET /live/:account/viewport  - 自适应视口截图直传 (无缓存)
4. GET /live/:account/stream    - 实时流式响应直通 (SSE)
5. POST /live/:account/input    - 即时文本注入与原子打断
6. POST /live/:account/interrupt- 点击 Stop 按钮主动打断当前生成
7. POST /live/:account/click    - 视口组件按钮点击穿透
8. GET /live/:account/chat/:cid - 轮次状态直查 (v2 turn-state 代理, 供面板断线续查)

v2 gateway (see docs/architecture.md):
- 路由走 routing.py 单一路由表 + 健康感知自动故障转移 (Tailscale 主路 /
  SSH 隧道备路)；本文件不再持有硬编码路由 map (C10)。
- handle_input 用线程化 SSE 读取器 + 网关心跳 (15s) + 看门狗 (60s)；
  流异常结束时经 turn-state / re-attach / 历史回填解析，绝不把残缺内容
  当完成呈现；头已发出后的异常只在流内发 gateway_error，绝不二次响应 (N2)。
- 所有 daemon 调用都有界超时 (冻结超时表 §2.2.2)；每条发送带 trace_id。
"""

import hashlib
import json
import logging
import os
import queue
import re
import secrets
import socket
import threading
import time
import urllib.request
import urllib.error
import urllib.parse
from urllib.parse import urlparse, parse_qs
from typing import Tuple, Optional, Dict, Any

from . import db as D
from . import routing

logger = logging.getLogger("live_gateway")

# controller-local daemon base (kept as a deprecated alias; routing.py owns the table).
DAEMON_BASE = routing.LOCAL_DAEMON_BASE

# Terminal SSE event types (frozen). Only these end a
# stream as complete; anything else (EOF, network error, gateway_error,
# watchdog) is `unknown`, never rendered as done.
TERMINAL_EVENT_TYPES = ("done", "error", "interrupted")

# Max gateway-side re-attach attempts per stream (bounded; after that the
# panel's own resume flow takes over via gateway_error).
MAX_REATTACH = 2

# Fallback click send-confirmation budget (§2.2.4): wait this long for the
# daemon's `sent` receipt after posting the button text as chat.
CLICK_FALLBACK_WAIT_S = 30.0

# 面板审计 F12：强制直连 127.0.0.1，绕过外部代理（与 web_daemon._direct_opener 同款，
# 避免环境里一旦出现 http_proxy 就把 live 请求发给代理）；测试 mock urlopen 时走 mock。
_direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# ---------------------------------------------------------------------------
# Local snapshot cache (LKGC) for Live History: updated on successful fetches
# for inspection/diagnostics. Note: on route failure, handle_history fails loud
# with HTTP 502 + messages=[] + poll_down=True instead of serving stale cache.
# 解决浏览器冷启动/网络瞬断导致前端被 502 轰炸与清空历史的顽疾。
# 成功拉取时同步更新缓存；拉取失败时（如浏览器启动中/超时），优雅降级输出缓存内容并标记 warming_up=True。
# ---------------------------------------------------------------------------
_LKGC_FILE = os.path.join(D.DATA_DIR, "live_lkgc.json")
_LKGC: Dict[str, Dict[str, Any]] = {}
_LKGC_LOCK = threading.Lock()


def _load_lkgc():
    global _LKGC
    try:
        if os.path.isfile(_LKGC_FILE):
            with open(_LKGC_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    with _LKGC_LOCK:
                        _LKGC.update(data)
    except Exception as e:
        logger.debug(f"load _LKGC failed: {e}")


def _persist_lkgc_entry(mid: str, entry: Dict[str, Any]):
    with _LKGC_LOCK:
        _LKGC[mid] = entry
    try:
        os.makedirs(D.DATA_DIR, exist_ok=True)
        tmp = _LKGC_FILE + f".tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as f:
            with _LKGC_LOCK:
                json.dump(_LKGC, f, ensure_ascii=False)
        os.replace(tmp, _LKGC_FILE)
    except Exception as e:
        logger.debug(f"persist _LKGC failed: {e}")


_load_lkgc()


def _urlopen(req, timeout=None):
    """直接直连本机 Daemon，绕过系统代理；若被测试框架 mock 则走测试 mock"""
    if hasattr(urllib.request.urlopen, "return_value") or hasattr(urllib.request.urlopen, "side_effect"):
        return urllib.request.urlopen(req, timeout=timeout)
    return _direct_opener.open(req, timeout=timeout)


from . import machines

class _ValidAccountsProxy(set):
    def __contains__(self, item):
        return machines.is_passthrough(item)
    def __iter__(self):
        return iter(machines.get_passthrough_machines())
    def __len__(self):
        return len(machines.get_passthrough_machines())
    def __repr__(self):
        return repr(machines.get_passthrough_machines())

VALID_ACCOUNTS = _ValidAccountsProxy()


def normalize_mid(mid: Optional[str]) -> str:
    """归一化账号标识，默认回退至 default_machine"""
    raw = (mid or "").strip().lower()
    return raw if machines.is_passthrough(raw) else machines.get_default_machine()


def get_daemon_url(path: str, mid: Optional[str] = None) -> str:
    """构建指向常驻浏览器的完整 URL（已迁移账号走 InstaBox daemon）。

    v2: 经 routing 选路（健康感知故障转移）；默认仍是主路地址。
    """
    if not path.startswith("/"):
        path = "/" + path
    return f"{routing.get_daemon_base(mid)}{path}"


def _daemon_headers() -> dict:
    """Bearer 鉴权头：读 controller 令牌文件（daemon 与 workbench 同机）。v2: 走
    routing 的缓存实现 (C11, 5 分钟 TTL)。"""
    return routing.daemon_headers()


def _resolve_trace_id(h, body: Dict[str, Any]) -> str:
    """trace_id 解析：面板的 X-Trace-Id 头优先，其次 body.trace_id，缺失则
    生成 (§2.6.1)。非字符串值一律忽略（防 mock/异常 headers 污染）。"""
    tid = None
    try:
        headers = getattr(h, "headers", None)
        if headers is not None and hasattr(headers, "get"):
            tid = headers.get("X-Trace-Id")
    except Exception:
        tid = None
    if not isinstance(tid, str) or not tid.strip():
        tid = body.get("trace_id") if isinstance(body, dict) else None
    if isinstance(tid, str) and tid.strip():
        return tid.strip()
    return routing.new_trace_id()


def _gen_client_msg_id() -> str:
    """面板格式的 client_msg_id (live-u-<ms>-<rand4>)，供网关侧补发。"""
    return f"live-u-{int(time.time() * 1000)}-{secrets.token_hex(2)}"


def match_live_route(sub: str) -> Tuple[bool, str, str]:
    """匹配直通网关路由: /live/:account/:action -> (matched, mid, action)"""
    m = re.fullmatch(r"/live(?:/([A-Za-z0-9_-]+))?(?:/([A-Za-z0-9_-]+))?", sub)
    if not m:
        return False, "", ""
    p1 = m.group(1) or ""
    p2 = m.group(2) or ""

    if p1 in ("status", "history", "viewport", "stream", "input", "interrupt", "click"):
        # 形如 /live/history -> mid 默认 default_machine
        return True, machines.get_default_machine(), p1
    if p2:
        # 形如 /live/agent-alpha/history
        return True, normalize_mid(p1), p2
    if p1:
        # 形如 /live/agent-alpha (默认查看 status)
        return True, normalize_mid(p1), "status"
    return True, machines.get_default_machine(), "status"


def _fetch_history(mid: str, since_version=None, since_seq=None,
                   record_poll: bool = True, force: bool = False):
    """GET daemon /api/messages (12s, 失败时在另一条路由重试一次 §2.5.2)。

    返回 (ok, data, error_str)。record_poll=False 时不记轮询计数
    （供流断线回填复用：回填不是面板轮询）。
    """
    bases = [routing.get_daemon_base(mid)]
    other = routing.other_base(mid)
    if other and other != bases[0]:
        bases.append(other)
    last_err = ""
    for base in bases:
        url = f"{base}/api/messages?limit=50&machine_id={urllib.parse.quote(mid, safe='')}"
        if force or (not since_version and since_seq is None):
            url += "&force=true"
        if since_version:
            url += f"&since_version={urllib.parse.quote(since_version)}"
        if since_seq is not None:
            url += f"&since_seq={urllib.parse.quote(str(since_seq))}"
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": "Workbench-LiveGateway/1.0", **_daemon_headers()})
            with _urlopen(req, timeout=routing.HISTORY_TIMEOUT) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            routing.record_request(mid, base, True)
            if record_poll:
                routing.record_poll_result(mid, True)
            return True, data, ""
        except Exception as e:
            last_err = str(e)
            routing.record_request(mid, base, False)
    if record_poll:
        routing.record_poll_result(mid, False)
    return False, None, last_err


def handle_history(h, mid: str):
    """获取真实浏览器中的消息列表 (单一真相源)"""
    mid = normalize_mid(mid)
    raw_path = getattr(h, "path", "")
    if not isinstance(raw_path, str):
        raw_path = ""
    parsed = urlparse(raw_path)
    qs = parse_qs(parsed.query)
    since_version = qs.get("since_version", [None])[0]
    since_seq = qs.get("since_seq", [None])[0]
    force = qs.get("force", ["0"])[0] in ("1", "true", "yes")

    ok, data, err = _fetch_history(mid, since_version, since_seq, force=force)
    if not ok:
        # v2 §2.7.2: 失败即信号（不再把失败坍缩成 "无变化"）——附上连续
        # 失败计数与 poll_down，面板据此渲染断线横幅；成功时计数已清零。
        st = routing.poll_state(mid)
        logger.error(f"拉取浏览器历史失败 [{mid}] (连续失败 {st['consecutive_failures']} 次): {err}")
        return D._json_out(h, {
            "ok": False, "machine_id": mid, "messages": [], "error": err,
            "consecutive_failures": st["consecutive_failures"],
            "poll_down": st["poll_down"],
            "last_success_at": st["last_success_at"],
        }, 502)

    if data.get("changed") is False:
        with _LKGC_LOCK:
            cached = _LKGC.get(mid)
            if cached:
                cached["generating"] = data.get("generating")
                if "last_change_at" in data:
                    cached["last_change_at"] = data.get("last_change_at")
        out = {"ok": True, "changed": False, "version": data.get("version"),
               "generating": data.get("generating"), "machine_id": mid, "messages": []}
        if "seq" in data:
            out["seq"] = data.get("seq")
        if "last_change_at" in data:
            out["last_change_at"] = data.get("last_change_at")
        return D._json_out(h, out)
    raw_msgs = data.get("messages", [])
    # 保持历史消息完整：非空消息全部保留；
    # 若最新一条消息是 assistant 且处于思考/生成初期（文本暂为空），也必须保留并透传，以便前端显示正在打字状态
    valid_msgs = []
    total_raw = len(raw_msgs)
    for idx, m in enumerate(raw_msgs):
        has_content = bool(
            (m.get("text") or "").strip()
            or m.get("buttons")
            or m.get("images")
            or m.get("files")
        )
        is_last_asst = (idx == total_raw - 1 and m.get("role") == "assistant")
        if has_content or is_last_asst:
            valid_msgs.append(m)
    # 更新本地持久化快照
    _persist_lkgc_entry(mid, {
        "version": data.get("version"),
        "generating": data.get("generating"),
        "messages": valid_msgs,
        "seq": data.get("seq"),
        "last_change_at": data.get("last_change_at"),
        "updated_at": time.time(),
    })
    out = {
        "ok": True,
        "changed": True,
        "version": data.get("version"),
        "generating": data.get("generating"),
        "machine_id": mid,
        "messages": valid_msgs,
    }
    if "seq" in data:
        out["seq"] = data.get("seq")
    if "last_change_at" in data:
        out["last_change_at"] = data.get("last_change_at")
    return D._json_out(h, out)


def handle_status(h, mid: str):
    """获取浏览器会话状态与视口标题"""
    mid = normalize_mid(mid)
    bases = [routing.get_daemon_base(mid)]
    other = routing.other_base(mid)
    if other and other != bases[0]:
        bases.append(other)
    last_err = ""
    for base in bases:
        url = f"{base}/api/status?machine_id={urllib.parse.quote(mid, safe='')}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Workbench-LiveGateway/1.0", **_daemon_headers()})
            with _urlopen(req, timeout=routing.STATUS_TIMEOUT) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            routing.record_request(mid, base, True)
            return D._json_out(h, {"ok": True, "status": data})
        except Exception as e:
            last_err = str(e)
            routing.record_request(mid, base, False)
    return D._json_out(h, {"ok": False, "machine_id": mid, "error": last_err}, 502)


def handle_interrupt(h, mid: str):
    """主动打断浏览器生成

    成功时记 INFO 日志（P0-1）：mid + 来源 IP + User-Agent + 耗时 + 结果。
    没有这条日志时，一次面板停止点击在服务端零痕迹，幽灵打断无法归因
    （2026-11-17 09:06:54 / 09:28:39 两次事件的教训）。
    """
    mid = normalize_mid(mid)
    base = routing.get_daemon_base(mid)
    url = f"{base}/api/interrupt"
    _t0 = time.monotonic()
    try:
        body_bytes = json.dumps({"machine_id": mid}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body_bytes,
            headers={"Content-Type": "application/json", "User-Agent": "Workbench-LiveGateway/1.0", **_daemon_headers()},
            method="POST",
        )
        with _urlopen(req, timeout=routing.INTERRUPT_TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        routing.record_request(mid, base, True)
        _ms = (time.monotonic() - _t0) * 1000.0
        _ip = "?"
        try:
            _addr = h.client_address[0]
            if isinstance(_addr, str) and _addr:
                _ip = _addr
        except Exception:
            pass
        _ua = "?"
        try:
            _raw_ua = h.headers.get("User-Agent")
            if isinstance(_raw_ua, str) and _raw_ua:
                _ua = _raw_ua[:120]
        except Exception:
            pass
        logger.info(routing.tfmt(None, mid,
                                f"interrupt ok via {base} "
                                f"interrupted={data.get('interrupted', False)} "
                                f"{_ms:.0f}ms from={_ip} ua={_ua}"))
        return D._json_out(h, {"ok": True, "machine_id": mid, "interrupted": data.get("interrupted", False)})
    except Exception as e:
        routing.record_request(mid, base, False)
        logger.error(f"打断请求失败 [{mid}]: {e}")
        return D._json_out(h, {"ok": False, "machine_id": mid, "error": str(e)}, 502)


def _click_send_fallback(mid: str, btn_text: str, client_msg_id: str,
                         trace_id: str) -> bool:
    """点击兜底 (§2.2.4)：把按钮文本当聊天消息发出去，并有界等待 daemon
    的 `sent` 回执。成功返回 True。POST 本身不重试（同 _post_chat 的
    连接失败判定）；等待用 5s 唤醒 tick + 绝对截止，绝不无限等。"""
    payload = {
        "machine_id": mid,
        "text": btn_text,
        "attachments": [],
        "interrupt": False,  # 兜底发送不打断无关生成
        "client_msg_id": client_msg_id,
        "trace_id": trace_id,
    }
    payload_bytes = json.dumps(payload).encode("utf-8")
    bases = [routing.get_daemon_base(mid)]
    other = routing.other_base(mid)
    if other and other != bases[0]:
        bases.append(other)
    resp = None
    for base in bases:
        try:
            req = urllib.request.Request(
                base + "/api/chat",
                data=payload_bytes,
                headers={"Content-Type": "application/json",
                         "User-Agent": "Workbench-LiveGateway/1.0",
                         "X-Trace-Id": trace_id, **_daemon_headers()},
                method="POST",
            )
            resp = _urlopen(req, timeout=routing.CHAT_CONNECT_TIMEOUT)
            routing.record_request(mid, base, True)
            break
        except Exception as e:
            routing.record_request(mid, base, False)
            if not routing.is_connect_failure(e):
                return False  # 可能已送达：绝不重发
            logger.warning(routing.tfmt(trace_id, mid,
                                        f"click fallback POST failed on {base}: {e}"))
    if resp is None:
        return False
    routing.set_response_read_timeout(resp, 5.0)
    deadline = time.time() + CLICK_FALLBACK_WAIT_S
    try:
        it = iter(resp)
        while time.time() < deadline:
            try:
                raw = next(it)
            except StopIteration:
                return False
            except (TimeoutError, socket.timeout):
                continue  # 唤醒 tick：重查截止
            except Exception:
                return False
            if isinstance(raw, str):
                raw = raw.encode("utf-8")
            kind, payload_ev = _parse_sse_data(raw)
            if kind == "data" and isinstance(payload_ev, dict):
                if (payload_ev.get("type") == "status"
                        and payload_ev.get("status") == "sent"):
                    return True
                if payload_ev.get("type") in TERMINAL_EVENT_TYPES:
                    return False  # 终结而无 sent：发送失败
    finally:
        try:
            resp.close()
        except Exception:
            pass
    return False


def handle_click(h, mid: str, body: Dict[str, Any]):
    """透传视口按钮点击 (v2 §2.2.4: 45s 超时 + verified 透传 + 发送兜底)"""
    mid = normalize_mid(mid)
    btn_text = (body.get("text") or "").strip()
    client_msg_id = body.get("client_msg_id") or _gen_client_msg_id()
    trace_id = _resolve_trace_id(h, body)
    if not btn_text:
        return D._err(h, "按钮文本不能为空", 400)
    base = routing.get_daemon_base(mid)
    url = f"{base}/api/click"
    try:
        body_bytes = json.dumps({"machine_id": mid, "text": btn_text, "client_msg_id": client_msg_id}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body_bytes,
            headers={"Content-Type": "application/json", "User-Agent": "Workbench-LiveGateway/1.0", "X-Trace-Id": trace_id, **_daemon_headers()},
            method="POST",
        )
        # 45s 冻结超时 (§2.2.2)：覆盖守护进程完整预算（排队 18s + 等锁 5s +
        # 点击约 3s + 校验 10s）+ 余量；原 30s 会在最坏情况截断校验。
        # 点击绝不重试：重试可能造成二次点击。
        with _urlopen(req, timeout=routing.CLICK_TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        routing.record_request(mid, base, True)
        out = {"ok": True, "clicked": data.get("clicked", btn_text)}
        # A1 校验字段透传（pre-A1 daemon 不返回这些字段，行为与原来一致）。
        for key in ("verified", "approval_button", "dom_msg_id"):
            if key in data:
                out[key] = data[key]
        if data.get("verified") is False and not data.get("approval_button"):
            # 点击落了但页面没产生气泡：按 bridge ctl.py 先例，把按钮文本
            # 当聊天消息发出去（审批按钮不产生气泡，绝不走兜底）。
            if _click_send_fallback(mid, btn_text, client_msg_id, trace_id):
                out["fallback"] = "send"
                logger.info(routing.tfmt(trace_id, mid, f"click fallback sent for {btn_text!r}"))
            else:
                out["fallback"] = "send_failed"
                logger.warning(routing.tfmt(trace_id, mid, f"click fallback failed for {btn_text!r}"))
        return D._json_out(h, out)
    except urllib.error.HTTPError as e:
        routing.record_request(mid, base, True)
        # 透传守护进程的业务错误（504 忙/404 没找到/500 执行出错）与具体原因，不再一律压成 502
        detail = ""
        try:
            payload = json.loads(e.read().decode("utf-8"))
            detail = payload.get("detail") or payload.get("error") or ""
        except Exception:
            detail = ""
        return D._json_out(h, {"ok": False, "error": detail or f"守护进程返回 {e.code}", "detail": detail or f"守护进程返回 {e.code}", "status": e.code}, e.code)
    except Exception as e:
        routing.record_request(mid, base, False)
        return D._json_out(h, {"ok": False, "error": f"守护进程无响应: {e}", "detail": f"守护进程无响应: {e}", "status": 502}, 502)


def handle_viewport(h, mid: str):
    """按需拉取视口截图 (低延迟原画) - 统一走 web_daemon 缓存引擎与 ETag 协商"""
    from . import web_daemon
    mid = normalize_mid(mid)
    img_bytes, ctype = web_daemon.get_screenshot_bytes(mid)
    if not img_bytes:
        return D._err(h, "无法获取浏览器视口", 503)
    try:
        etag = f'"{hashlib.md5(img_bytes).hexdigest()}"'
        if_none_match = h.headers.get("If-None-Match") or ""
        if if_none_match and if_none_match.strip() == etag:
            h.send_response(304)
            h.send_header("ETag", etag)
            h.send_header("Cache-Control", "no-cache, must-revalidate")
            h.end_headers()
            return True
        h.send_response(200)
        ct = ctype or ("image/webp" if len(img_bytes) >= 12 and img_bytes.startswith(b"RIFF") and img_bytes[8:12] == b"WEBP" else "image/jpeg")
        h.send_header("Content-Type", ct)
        h.send_header("Content-Length", str(len(img_bytes)))
        h.send_header("ETag", etag)
        h.send_header("Cache-Control", "no-cache, must-revalidate")
        h.end_headers()
        h.wfile.write(img_bytes)
        return True
    except (BrokenPipeError, ConnectionResetError):
        return True


def handle_stream(h, mid: str):
    """透传无头浏览器原生 MJPEG 视频流 (multipart/x-mixed-replace; boundary=frame)

    v2 范围外 (§2.12 明确排除 Viewport/MJPEG 改动)：保持原样，包括
    timeout=None 的无限读取循环——视频流本质上是长连接，有界超时会把它
    切断。这是网关里唯一剩余的无界 daemon 调用（见 lane 报告）。
    """
    mid = normalize_mid(mid)
    url = get_daemon_url(f"/api/stream?machine_id={mid}&fps=4", mid)
    h.close_connection = True
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Workbench-LiveGateway/1.0", **_daemon_headers()})
        with _urlopen(req, timeout=None) as resp:
            h.send_response(200)
            h.send_header("Content-Type", resp.headers.get("Content-Type", "multipart/x-mixed-replace; boundary=frame"))
            h.send_header("Cache-Control", "no-cache, no-transform, no-store, must-revalidate")
            h.send_header("Pragma", "no-cache")
            h.send_header("Connection", "close")
            h.send_header("X-Accel-Buffering", "no")
            h.end_headers()

            while True:
                chunk = resp.read(8192)
                if not chunk:
                    break
                h.wfile.write(chunk)
                h.wfile.flush()
        return True
    except (BrokenPipeError, ConnectionResetError):
        # 客户端关闭播放或退出视口，属于正常断连
        return True
    except Exception as e:
        logger.warning(f"MJPEG 视频流传输断开 [{mid}]: {e}")
        return True


def _backfill_text_param(h) -> str:
    """面板 resume 请求可带可选 `?text=<用户原文>` 查询参数：pre-A1 日志
    的消息没有 client_msg_id，回填只能靠文本正向认出轮次；A1 日志带
    client_msg_id 时本参数无用（cid 匹配优先）。缺省为空字符串。"""
    try:
        qs = urllib.parse.parse_qs(
            urllib.parse.urlparse(getattr(h, "path", "") or "").query)
        return (qs.get("text") or [""])[0] or ""
    except Exception:
        return ""


def handle_chat_state(h, mid: str, cid: str):
    """轮次状态代理：GET /live/:acct/chat/:cid -> daemon GET /api/chat/{cid}
    (§2.3.2)。供面板断线后按 §2.3.3 续查轮次状态。
    daemon 404（pre-A1 无此端点 / 重启后内存 turns 丢失）时退到历史回填：
    能从日志里正向认出该轮次的回复就合成 turn-state（backfilled:true）；
    认不出就 404，面板退回历史轮询（设计 §2.3.3 步骤 2）。守护进程不可
    达时直接 502（面板同样退回步骤 2，不必再花一次回填超时）。"""
    mid = normalize_mid(mid)
    cid = (cid or "").strip()
    if not cid:
        return D._err(h, "client_msg_id 不能为空", 400)
    trace_id = _resolve_trace_id(h, {})
    status, data = routing.get_turn_state(mid, cid, trace_id=trace_id)
    if status == 200 and isinstance(data, dict):
        return D._json_out(h, {"ok": True, **data})
    if status == 404:
        cand, transport_failed = _find_backfill_candidate(
            mid, cid=cid, sent_text=_backfill_text_param(h))
        if cand is not None:
            state = "done" if cand["complete"] else "streaming"
            logger.info(routing.tfmt(trace_id, mid,
                                     f"turn-state for {cid} answered via backfill: {state}"))
            reply = cand["reply_msg"]
            return D._json_out(h, {
                "ok": True,
                "client_msg_id": cid,
                "machine_id": mid,
                "trace_id": trace_id,
                "state": state,
                "text": cand["reply_text"],
                "buttons": reply.get("buttons") or [],
                "images": reply.get("images") or [],
                "files": reply.get("files") or [],
                "dom_msg_id": None,
                "reply_seq": cand["reply_seq"],
                "seq": cand["user_seq"],
                "error": None,
                "truncated": False,
                "backfilled": True,
            })
        if transport_failed:
            logger.warning(routing.tfmt(trace_id, mid,
                                        f"turn-state backfill unreachable for {cid}"))
            return D._json_out(h, {"ok": False, "error": "守护进程无响应",
                                   "detail": "守护进程无响应"}, 502)
        return D._json_out(h, {"ok": False, "error": "unknown client_msg_id",
                               "detail": "unknown client_msg_id"}, 404)
    logger.warning(routing.tfmt(trace_id, mid, f"turn-state query failed for {cid}"))
    return D._json_out(h, {"ok": False, "error": "守护进程无响应",
                           "detail": "守护进程无响应"}, 502)


def handle_chat_stream(h, mid: str, cid: str):
    """重连流代理：GET /live/:acct/chat/:cid/stream -> daemon
    GET /api/chat/stream/{cid} (§2.3.3)。面板断线后在 turn-state 报告
    active 时调用；daemon 侧以 `resumed` 事件开头，后续事件原样转发。
    daemon 404（pre-A1 无此端点 / 轮次未知）：回填找到完整回复时发单条
    done 事件的流（backfilled:true；§2.3.3 \"已终结的轮次立即返回终结
    事件\"），否则 404，面板退回历史轮询。守护进程不可达时 502。
    流中途断裂走与 handle_input 相同的 _forward_stream 解析（turn-state /
    再重连 / 回填 / gateway_error），裸 EOF 绝不被当作完成。"""
    mid = normalize_mid(mid)
    cid = (cid or "").strip()
    if not cid:
        return D._err(h, "client_msg_id 不能为空", 400)
    trace_id = _resolve_trace_id(h, {})
    resp, http_code = _open_reattach(mid, cid, trace_id)
    if resp is None:
        if http_code == 404:
            cand, transport_failed = _find_backfill_candidate(
                mid, cid=cid, sent_text=_backfill_text_param(h))
            if cand is not None and cand["complete"]:
                logger.info(routing.tfmt(trace_id, mid,
                                         f"re-attach for {cid} answered via backfill"))
                h.close_connection = True
                h.send_response(200)
                h.send_header("Content-Type", "text/event-stream; charset=utf-8")
                h.send_header("Cache-Control", "no-cache, no-transform")
                h.send_header("Connection", "close")
                h.send_header("Transfer-Encoding", "chunked")
                h.send_header("X-Accel-Buffering", "no")
                h.send_header("X-Content-Type-Options", "nosniff")
                h.end_headers()
                _write_chunk_quiet(
                    h, _done_event_from_backfill(cand["reply_msg"], cid, trace_id))
                _write_terminal_chunk_quiet(h)
                return True
            if transport_failed:
                return D._json_out(h, {"ok": False, "error": "守护进程无响应",
                                       "detail": "守护进程无响应"}, 502)
            return D._json_out(h, {"ok": False, "error": "unknown client_msg_id",
                                   "detail": "unknown client_msg_id"}, 404)
        logger.warning(routing.tfmt(trace_id, mid,
                                    f"re-attach proxy failed for {cid}"))
        return D._json_out(h, {"ok": False, "error": "守护进程无响应",
                               "detail": "守护进程无响应"}, 502)
    # Live re-attach: forward with the same leg/resolve machinery as
    # handle_input (heartbeat, watchdog, turn-state resolve, backfill).
    h.close_connection = True
    h.send_response(200)
    h.send_header("Content-Type", "text/event-stream; charset=utf-8")
    h.send_header("Cache-Control", "no-cache, no-transform")
    h.send_header("Connection", "close")
    h.send_header("Transfer-Encoding", "chunked")
    h.send_header("X-Accel-Buffering", "no")
    h.send_header("X-Content-Type-Options", "nosniff")
    h.end_headers()
    return _forward_stream(h, mid, cid, trace_id,
                           _backfill_text_param(h), resp)


# ---------------------------------------------------------------------------
# SSE helpers + threaded daemon reader (§2.5.2)
# ---------------------------------------------------------------------------

def _sse_event(obj: dict) -> bytes:
    return ("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode("utf-8")


def _gateway_error_event(code: str, message: str, cid: str, trace_id: str) -> bytes:
    """网关生成的终结信号 (§2.3.5)：gateway_error 不是终结事件，面板收到后
    走 resume 流程，绝不把它当 done 渲染。"""
    return _sse_event({
        "type": "gateway_error", "code": code, "message": message,
        "client_msg_id": cid, "trace_id": trace_id,
    })


def _parse_sse_data(line: bytes):
    """解析一行 SSE：返回 (kind, payload)。kind 为 data/comment/other；
    data 行的 JSON 解析失败时 payload 为 None（照常转发，只是不做状态判断）。"""
    if line.startswith(b":"):
        return "comment", None
    if line.startswith(b"data:"):
        try:
            return "data", json.loads(line[5:].strip().decode("utf-8"))
        except Exception:
            return "data", None
    return "other", None


def _write_chunk(h, data: bytes) -> None:
    h.wfile.write(b"%x\r\n" % len(data) + data + b"\r\n")
    h.wfile.flush()


def _write_chunk_quiet(h, data: bytes) -> bool:
    """写分块，客户端已断开时返回 False（不抛错）。"""
    try:
        _write_chunk(h, data)
        return True
    except (BrokenPipeError, ConnectionResetError):
        return False


def _write_terminal_chunk_quiet(h) -> None:
    try:
        h.wfile.write(b"0\r\n\r\n")
        h.wfile.flush()
    except (BrokenPipeError, ConnectionResetError):
        pass


_READER_DONE = object()  # 读者线程结束哨兵


class _DaemonStreamReader(threading.Thread):
    """读取 daemon SSE 行，推入有界队列 (1000 行；满了就阻塞——背压而非丢弃，
    §2.5.2)。同时记录是否见过终结事件，供主线程判断流是正常终结还是断线。"""

    def __init__(self, resp, q: "queue.Queue", stop_event: threading.Event):
        super().__init__(name="live-gateway-reader", daemon=True)
        self.resp = resp
        self.q = q
        self.stop_event = stop_event
        self.saw_terminal = False
        self.terminal_type = None
        self.error = None

    def run(self):
        try:
            it = iter(self.resp)
            while not self.stop_event.is_set():
                try:
                    line = next(it)
                except StopIteration:
                    break
                except (TimeoutError, socket.timeout):
                    continue  # 唤醒 tick (READ_WAKEUP_SEC)：重查 stop 标志
                except Exception as e:
                    self.error = e
                    break
                if isinstance(line, str):
                    line = line.encode("utf-8")
                kind, payload = _parse_sse_data(line)
                if (kind == "data" and isinstance(payload, dict)
                        and payload.get("type") in TERMINAL_EVENT_TYPES):
                    self.saw_terminal = True
                    self.terminal_type = payload.get("type")
                while not self.stop_event.is_set():
                    try:
                        self.q.put(line, timeout=1.0)
                        break
                    except queue.Full:
                        continue  # 主线程来不及消费：背压等待，不丢行
        finally:
            try:
                self.q.put(_READER_DONE)
            except Exception:
                pass
            try:
                self.resp.close()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Live input: POST /live/:acct/input (§2.5.2)
# ---------------------------------------------------------------------------

class _ChatPostError(Exception):
    """Daemon answered the /api/chat POST with an HTTP error (409 duplicate
    / 423 locked / 503 queue timeout). Passed through to the panel; headers
    are not sent yet, so this is a clean JSON error, not a stream event."""

    def __init__(self, status, detail, body=None):
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.body = body or {}


def _chat_post_failure_msg(mid: str, tried) -> str:
    """Accurate failure wording for a (None, None) _post_chat result.

    "failed on all routes" is only true when every route was actually
    tried. A timeout on the first route stops the retry by design
    (_post_chat docstring), so the other route may never have been
    attempted -- 2026-11-17 09:42:03 hark: primary timed out, fallback
    never tried, yet the log claimed "all routes".
    """
    tried = list(tried or [])
    try:
        _primary, _fallback = routing.ROUTER.routes_for(mid)
    except Exception:
        _primary, _fallback = None, None
    _labels = {}
    if _primary:
        _labels[_primary] = "primary"
    if _fallback:
        _labels[_fallback] = "fallback"

    def _label(base):
        _r = _labels.get(base)
        return f"{_r} {base}" if _r else base

    _tried_desc = ", ".join(_label(b) for b in tried) if tried else "(none)"
    _available = set(_labels)
    if tried and _available and set(tried) >= _available:
        return f"chat POST failed on all routes (tried: {_tried_desc})"
    _remaining = [_label(b) for b in _available - set(tried)]
    _rem_desc = ", ".join(_remaining) if _remaining else "(none)"
    return (f"chat POST failed (tried: {_tried_desc}; stopped early on "
            f"timeout/non-connect failure -- not attempted: {_rem_desc} "
            f"per timeout rule)")


def _post_chat(mid: str, payload_bytes: bytes, trace_id: str, tried=None):
    """POST /api/chat. Connect timeout 5s (§2.2.2).

    Retry rule (reconciles §2.5.2 with §2.2.3 -- see
    routing.is_connect_failure): retry once on the other route ONLY when
    the failure proves the daemon never received the request (connection
    refused / DNS / unreachable). A timeout is NOT retried: a timeout
    proves nothing about receipt. Under the A1 daemon the handler returns
    StreamingResponse immediately (daemon.py:2027, chat_stream at :1748)
    and cold start runs INSIDE the generator, yielding `starting` events
    after headers are already sent -- so a 5s header timeout means a
    wedged event loop, not "not yet received". Under a pre-A1 daemon a
    timeout means a cold start already holding the POST. Either way the
    request may already be in the daemon's hands, so the retry decision
    stays with the client holding the cid (dedup / reattach), never with
    the gateway guessing from a timeout.

    Returns (resp, base). Raises _ChatPostError for daemon HTTP errors.
    Returns (None, None) when no route accepted the request: either every
    route failed with a connect error, or the first attempt failed with a
    timeout / non-connect error (retry stopped early by design -- the
    other route was NOT tried). When `tried` is a list, each attempted
    base URL is appended to it, in order, so the caller can log exactly
    which routes were tried (see _chat_post_failure_msg).
    """
    bases = [routing.get_daemon_base(mid)]
    other = routing.other_base(mid)
    if other and other != bases[0]:
        bases.append(other)
    for base in bases:
        if tried is not None:
            tried.append(base)
        try:
            req = urllib.request.Request(
                base + "/api/chat",
                data=payload_bytes,
                headers={"Content-Type": "application/json",
                         "User-Agent": "Workbench-LiveGateway/1.0",
                         "X-Trace-Id": trace_id, **_daemon_headers()},
                method="POST",
            )
            resp = _urlopen(req, timeout=routing.CHAT_CONNECT_TIMEOUT)
            routing.record_request(mid, base, True)
            routing.set_response_read_timeout(resp, routing.READ_WAKEUP_SEC)
            return resp, base
        except urllib.error.HTTPError as e:
            routing.record_request(mid, base, True)  # daemon answered
            try:
                body = json.loads(e.read().decode("utf-8"))
            except Exception:
                body = {}
            detail = body.get("detail") or body.get("error") or f"守护进程返回 {e.code}"
            raise _ChatPostError(e.code, detail, body)
        except Exception as e:
            routing.record_request(mid, base, False)
            logger.warning(routing.tfmt(trace_id, mid,
                                        f"chat POST failed on {base}: {e}"))
            if not routing.is_connect_failure(e):
                return None, None  # may have been received: never re-send
    return None, None


def _forward_leg(h, mid: str, cid: str, trace_id: str, resp):
    """Forward one daemon SSE leg to the panel.

    Returns (terminal_seen, end_reason). end_reason is one of:
    "terminal" (a done/error/interrupted event was forwarded),
    "eof" (reader died without a terminal event),
    "stalled" (60s with no byte from the daemon),
    "client_disconnect" (panel went away),
    "error" (unexpected forwarding error -- N2: never D._err after headers;
    the caller emits gateway_error in-stream).
    """
    q: queue.Queue = queue.Queue(maxsize=1000)
    stop = threading.Event()
    reader = _DaemonStreamReader(resp, q, stop)
    reader.start()
    last_byte = time.time()
    last_ping = last_byte
    try:
        while True:
            try:
                item = q.get(timeout=1.0)
            except queue.Empty:
                item = None
            now = time.time()
            if item is _READER_DONE:
                if reader.saw_terminal:
                    return True, "terminal"
                return False, "eof"
            if item is not None:
                last_byte = now
                last_ping = now
                _write_chunk(h, item)
            if now - last_ping >= routing.GATEWAY_HEARTBEAT_SEC:
                _write_chunk(h, b": gw-ping\n\n")
                last_ping = now
            if now - last_byte >= routing.GATEWAY_WATCHDOG_SEC:
                logger.warning(routing.tfmt(
                    trace_id, mid,
                    f"daemon stream stalled ({routing.GATEWAY_WATCHDOG_SEC:.0f}s "
                    f"without a byte)"))
                return False, "stalled"
    except (BrokenPipeError, ConnectionResetError):
        # 面板审计 F7：客户端已断开是正常情况；daemon 侧生成继续 (C6)。
        return False, "client_disconnect"
    except Exception as e:
        logger.warning(routing.tfmt(trace_id, mid, f"stream forward error: {e}"))
        return False, "error"
    finally:
        stop.set()
        try:
            resp.close()
        except Exception:
            pass


def _normalize_text(t) -> str:
    """Backfill matching normalisation: collapse whitespace; strip the
    "你：" prefix DOM user bubbles may carry (the panel never sends it)."""
    s = re.sub(r"\s+", " ", (t or "")).strip()
    if s.startswith("你："):
        s = s[2:].strip()
    return s


def _find_backfill_candidate(mid: str, cid: str = None, sent_text: str = None):
    """在历史尾巴里定位某轮次的回复（§2.3.4 回填）。

    用户消息的认法（按优先级，两轮扫描）：
    1. client_msg_id 相等（A1 日志带该字段；daemon 重启丢内存 turns 后
       仍能从日志认出轮次）；
    2. 文本规范化后相等（pre-A1 日志无 client_msg_id，靠面板传的原文）。
    绝不猜：两轮都认不出就返回 None（调用方回 404，面板走自己的历史
    轮询，§2.3.3 步骤 2）。

    返回 (candidate, transport_failed)。candidate 为 None 或 dict：
      {reply_msg, reply_text, complete, generating, user_seq, reply_seq}
    complete 表示回复已定稿：daemon 空闲，或其后已有另一条用户消息证明
    本轮已结束。生成中的部分回复以 complete=False 返回（调用方自行决定
    部分回复的含义；它绝不被当作 done）。"""
    ok, data, _err = _fetch_history(mid, None, None, record_poll=False)
    if not ok or not isinstance(data, dict):
        return None, True
    msgs = data.get("messages") or []
    generating = bool(data.get("generating"))
    want = _normalize_text(sent_text) if sent_text else ""
    idx = -1
    if cid:
        for i in range(len(msgs) - 1, -1, -1):
            m = msgs[i]
            if m.get("role") == "user" and m.get("client_msg_id") == cid:
                idx = i
                break
    if idx < 0 and want:
        for i in range(len(msgs) - 1, -1, -1):
            m = msgs[i]
            if m.get("role") == "user" and _normalize_text(m.get("text") or "") == want:
                idx = i
                break
    if idx < 0:
        return None, False
    user_seq = msgs[idx].get("seq")
    for j in range(idx + 1, len(msgs)):
        m = msgs[j]
        if m.get("role") == "user":
            return None, False  # another send came first: no reply to ours
        if m.get("role") == "assistant" and (m.get("text") or "").strip():
            later_user = any(x.get("role") == "user" for x in msgs[j + 1:])
            return {
                "reply_msg": m,
                "reply_text": m.get("text") or "",
                "complete": (not generating) or later_user,
                "generating": generating,
                "user_seq": user_seq,
                "reply_seq": m.get("seq"),
            }, False
    return None, False


def _backfill_reply(mid: str, cid: str, sent_text: str):
    """Pre-A1 fallback (§2.3.3 step 2): fetch the full history tail and look
    for the reply to this turn.

    Returns (found, reply_message_or_None, transport_failed). A reply only
    counts when it is complete: the daemon is idle, or a later user message
    proves this turn ended. A partial reply under an active generation is
    NEVER treated as done (it stays `unknown` and the panel keeps polling).
    """
    cand, transport_failed = _find_backfill_candidate(
        mid, cid=cid, sent_text=sent_text)
    if cand is not None and cand["complete"]:
        return True, cand["reply_msg"], False
    return False, None, transport_failed


def _terminal_event_from_turn_state(state: str, data: dict, cid: str,
                                    trace_id: str) -> bytes:
    """Rebuild the terminal SSE event from a turn-state object (§2.3.2)."""
    base = {"client_msg_id": cid, "trace_id": trace_id}
    if state == "done":
        ev = {"type": "done",
              "full_text": data.get("text") or "",
              "buttons": data.get("buttons") or [],
              "images": data.get("images") or [],
              "files": data.get("files") or [],
              "reply_seq": data.get("reply_seq"),
              "truncated": bool(data.get("truncated")),
              **base}
    elif state == "error":
        err = data.get("error") or {}
        ev = {"type": "error",
              "code": err.get("code") or "unknown",
              "message": err.get("message") or "turn failed",
              **base}
    else:  # interrupted
        ev = {"type": "interrupted",
              "message": "interrupted",
              "text": data.get("text") or "",
              **base}
    return _sse_event(ev)


def _done_event_from_backfill(msg: dict, cid: str, trace_id: str) -> bytes:
    return _sse_event({
        "type": "done",
        "full_text": msg.get("text") or "",
        "buttons": msg.get("buttons") or [],
        "images": msg.get("images") or [],
        "files": msg.get("files") or [],
        "backfilled": True,
        "client_msg_id": cid,
        "trace_id": trace_id,
    })


def _open_reattach(mid: str, cid: str, trace_id: str):
    """GET /api/chat/stream/{cid} (§2.3.3). Connect 5s; one retry on the
    other route after a transport failure (a GET is idempotent, so the
    retry is always safe). Returns (resp, http_code): resp is None on
    failure; http_code is 200 on success, the daemon's error code on
    HTTPError, or None on transport failure (both routes unreachable)."""
    bases = [routing.get_daemon_base(mid)]
    other = routing.other_base(mid)
    if other and other != bases[0]:
        bases.append(other)
    for base in bases:
        url = (base + "/api/chat/stream/"
               + urllib.parse.quote(str(cid), safe="")
               + "?machine_id=" + urllib.parse.quote(str(mid), safe=""))
        headers = {"User-Agent": "Workbench-LiveGateway/1.0", **_daemon_headers()}
        if trace_id:
            headers["X-Trace-Id"] = trace_id
        try:
            req = urllib.request.Request(url, headers=headers)
            resp = _urlopen(req, timeout=routing.CHAT_CONNECT_TIMEOUT)
            routing.record_request(mid, base, True)
            routing.set_response_read_timeout(resp, routing.READ_WAKEUP_SEC)
            return resp, 200
        except urllib.error.HTTPError as e:
            routing.record_request(mid, base, True)
            logger.warning(routing.tfmt(trace_id, mid,
                                        f"re-attach HTTP {e.code} on {base}"))
            return None, e.code  # same daemon on both routes: a 404/4xx won't change
        except Exception as e:
            routing.record_request(mid, base, False)
            logger.warning(routing.tfmt(trace_id, mid,
                                        f"re-attach failed on {base}: {e}"))
    return None, None


def _try_resolve(h, mid: str, cid: str, trace_id: str, sent_text: str,
                 reattaches: int):
    """Resolve a stream that ended without a terminal event (§2.3.3).

    1. Turn-state query (A1): terminal -> emit the terminal event;
       active -> re-attach to the live stream (bounded attempts).
    2. Turn-state unavailable (pre-A1 404 / daemon unreachable): history
       backfill; a complete reply -> emit done (backfilled:true).
    3. Nothing worked -> the caller emits gateway_error (unknown).

    Returns (outcome, payload): ("terminal", None) / ("reattached", resp) /
    ("unknown", code) / ("client_gone", None).
    """
    if not _write_chunk_quiet(h, b": gw-ping\n\n"):
        return "client_gone", None
    status, data = routing.get_turn_state(mid, cid, trace_id=trace_id)
    if status == 200 and isinstance(data, dict):
        state = data.get("state")
        if state in ("done", "error", "interrupted"):
            logger.info(routing.tfmt(trace_id, mid,
                                     f"broken stream resolved via turn-state: {state}"))
            if not _write_chunk_quiet(
                    h, _terminal_event_from_turn_state(state, data, cid, trace_id)):
                return "client_gone", None
            return "terminal", None
        if state in ("queued", "typing", "streaming"):
            if reattaches < MAX_REATTACH:
                resp, _code = _open_reattach(mid, cid, trace_id)
                if resp is not None:
                    return "reattached", resp
            return "unknown", "daemon_stream_lost"
        return "unknown", "daemon_stream_lost"
    # Turn-state unavailable: fall back to history backfill.
    if not _write_chunk_quiet(h, b": gw-ping\n\n"):
        return "client_gone", None
    found, reply, transport_failed = _backfill_reply(mid, cid, sent_text)
    if found and reply is not None:
        logger.info(routing.tfmt(trace_id, mid,
                                 "broken stream resolved via history backfill"))
        if not _write_chunk_quiet(h, _done_event_from_backfill(reply, cid, trace_id)):
            return "client_gone", None
        return "terminal", None
    if transport_failed:
        return "unknown", "daemon_unreachable"
    return "unknown", "daemon_stream_lost"


def _forward_stream(h, mid: str, cid: str, trace_id: str, sent_text: str, resp):
    """Forward a daemon SSE stream to the panel across legs, resolving
    breaks via turn-state / re-attach / backfill. A stream NEVER ends
    cleanly without a terminal event from the daemon (or one reconstructed
    from turn-state/backfill) or a gateway_error -- a bare EOF is `unknown`,
    never complete (§2.3.5). Returns True (the HTTP response is complete)."""
    reattaches = 0
    current_resp = resp
    while True:
        terminal_seen, end_reason = _forward_leg(h, mid, cid, trace_id, current_resp)
        if terminal_seen:
            _write_terminal_chunk_quiet(h)
            return True
        if end_reason == "client_disconnect":
            return True
        fallback_code = ("daemon_stalled" if end_reason == "stalled"
                         else "daemon_stream_lost")
        outcome, payload = _try_resolve(h, mid, cid, trace_id, sent_text,
                                        reattaches)
        if outcome == "terminal":
            _write_terminal_chunk_quiet(h)
            return True
        if outcome == "client_gone":
            return True
        if outcome == "reattached":
            reattaches += 1
            current_resp = payload
            logger.info(routing.tfmt(
                trace_id, mid,
                f"stream re-attached (attempt {reattaches}/{MAX_REATTACH})"))
            continue
        code = payload if (end_reason != "stalled" and payload) else fallback_code
        logger.warning(routing.tfmt(trace_id, mid,
                                    f"stream unresolvable, emitting gateway_error {code}"))
        _write_chunk_quiet(
            h, _gateway_error_event(code, f"daemon stream ended: {code}",
                                    cid, trace_id))
        _write_terminal_chunk_quiet(h)
        return True


def handle_input(h, mid: str, body: Dict[str, Any]):
    """接收用户输入，支持原子打断前驱与即时流式穿透 (v2 §2.5.2)"""
    mid = normalize_mid(mid)
    text = (body.get("text") or "").strip()
    interrupt_first = bool(body.get("interrupt", False))
    attachments = body.get("attachments") or []

    if not text and not attachments:
        return D._err(h, "输入内容不能为空", 400)
    if attachments:
        # 只收面板上传得到的附件 id，在这里解析成服务器上的文件路径；不透传客户端给的路径
        from . import files as F
        try:
            attachments = F.live_paths(attachments)
        except (ValueError, LookupError) as e:
            return D._err(h, f"附件无效: {e}", 400)

    trace_id = _resolve_trace_id(h, body)
    client_msg_id = body.get("client_msg_id") or _gen_client_msg_id()
    logger.info(routing.tfmt(
        trace_id, mid,
        f"live input len={len(text)} interrupt_first={interrupt_first} "
        f"cid={client_msg_id}"))

    if interrupt_first:
        # 尽力而为的前置打断（失败只记日志：chat payload 里的 interrupt=True
        # 才是真正的打断机制，daemon 会在处理新发送时打断前序流）。
        base = routing.get_daemon_base(mid)
        try:
            int_body = json.dumps({"machine_id": mid}).encode("utf-8")
            int_req = urllib.request.Request(
                base + "/api/interrupt",
                data=int_body,
                headers={"Content-Type": "application/json", "User-Agent": "Workbench-LiveGateway/1.0", **_daemon_headers()},
                method="POST"
            )
            with _urlopen(int_req, timeout=2) as _ir:
                _ir.read()
            routing.record_request(mid, base, True)
        except Exception as _ie:
            routing.record_request(mid, base, False)
            logger.warning(routing.tfmt(trace_id, mid, f"打断前驱任务失败: {_ie}"))

    # 调用 daemon /api/chat 发起流式
    payload = {
        "machine_id": mid,
        "text": text,
        "attachments": attachments,
        "interrupt": True,
        "client_msg_id": client_msg_id,
        "trace_id": trace_id,
    }
    payload_bytes = json.dumps(payload).encode("utf-8")

    _tried_bases = []
    try:
        resp, _base = _post_chat(mid, payload_bytes, trace_id,
                                 tried=_tried_bases)
    except _ChatPostError as e:
        # Daemon 明确拒绝 (409 重复 / 423 锁定 / 503 排队超时)：原样透传，
        # 头尚未发出，是干净的 JSON 错误。409 时附带 outcome，面板据此回填。
        out = {"ok": False, "status": e.status, "error": e.detail}
        if isinstance(e.body, dict):
            for k in ("detail", "outcome"):
                if k in e.body:
                    out[k] = e.body[k]
        return D._json_out(h, out, e.status)
    if resp is None:
        logger.error(routing.tfmt(trace_id, mid,
                                  _chat_post_failure_msg(mid, _tried_bases)))
        return D._err(h, "守护进程无响应", 502)

    # 开启 SSE 直通推流给前端 (严格遵循 HTTP/1.1 分块传输，即时推流零缓冲)。
    # 200 只表示"网关已受理"，不是"已发送" (§2.2)；queued 事件让面板渲染 sending。
    h.close_connection = True
    h.send_response(200)
    h.send_header("Content-Type", "text/event-stream; charset=utf-8")
    h.send_header("Cache-Control", "no-cache, no-transform")
    h.send_header("Connection", "close")
    h.send_header("Transfer-Encoding", "chunked")
    h.send_header("X-Accel-Buffering", "no")
    h.send_header("X-Content-Type-Options", "nosniff")
    h.end_headers()
    try:
        _write_chunk(h, _sse_event({"type": "status", "status": "queued",
                                    "client_msg_id": client_msg_id,
                                    "trace_id": trace_id}))
    except (BrokenPipeError, ConnectionResetError):
        try:
            resp.close()
        except Exception:
            pass
        return True
    return _forward_stream(h, mid, client_msg_id, trace_id, text, resp)


def route(h, method: str, sub: str, body: Dict[str, Any] = None):
    """网关总路由入口"""
    # v2 resume proxies: three/four-segment paths are outside
    # match_live_route's two-segment shape, so match them first. The
    # /stream variant must precede the plain turn-state path.
    m = re.fullmatch(r"/live/([A-Za-z0-9_-]+)/chat/([A-Za-z0-9_.\-]+)/stream",
                     sub or "")
    if m and method == "GET":
        return handle_chat_stream(h, normalize_mid(m.group(1)), m.group(2))
    m = re.fullmatch(r"/live/([A-Za-z0-9_-]+)/chat/([A-Za-z0-9_.\-]+)", sub or "")
    if m and method == "GET":
        return handle_chat_state(h, normalize_mid(m.group(1)), m.group(2))

    matched, mid, action = match_live_route(sub)
    if not matched:
        return D._err(h, "Live route not found", 404)

    body = body or {}
    if method == "GET":
        if action == "history":
            return handle_history(h, mid)
        if action == "status":
            return handle_status(h, mid)
        if action == "viewport":
            return handle_viewport(h, mid)
        if action == "stream":
            return handle_stream(h, mid)
        return D._err(h, f"不支持的 GET 动作: {action}", 404)

    if method == "POST":
        if action == "input":
            return handle_input(h, mid, body)
        if action == "interrupt":
            return handle_interrupt(h, mid)
        if action == "click":
            return handle_click(h, mid, body)
        return D._err(h, f"不支持的 POST 动作: {action}", 404)

    return D._err(h, "Method not allowed", 405)
