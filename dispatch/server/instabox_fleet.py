# -*- coding: utf-8 -*-
"""InstaBox 舰队状态（dispatch 面板「舰队」区域的数据源）。

数据源：
- 盒子运行态：节奏调度器每 2 分钟更新的 ~/instabox-keepalive/rhythm-state.json
  （主控本地文件，不需要 API key）。
- 登录态：走面板已有的 daemon 路由调 /api/status（绝不调 /api/accounts，
  该接口在 P0 修复前会崩盒子 daemon，且 logged_in 恒 false）。

刷新节奏：前端与机器列表同频（30 秒）拉本接口；daemon /api/status 结果在
服务端缓存 30 秒，避免每次刷新都打 7 次 daemon；时间类字段每次现算。
"""
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

CST = timezone(timedelta(hours=8))  # Asia/Shanghai，无夏令时，固定 +8

_BASE_HOME = os.path.expanduser("~")
STATE_FILE_DEFAULT = os.path.join(
    _BASE_HOME, "instabox-keepalive", "rhythm-state.json")
# 状态文件超过这么久未更新即告警（调度器每 2 分钟写一次）。
STATE_STALE_SEC = 600
# daemon /api/status 结果缓存（秒），与前端 30 秒刷新对齐。
STATUS_CACHE_TTL = 30

def get_fleet_boxes(known_ids: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """从 machines.json 动态构建盒子与账号对应列表 (SSOT)，无缝吸收状态文件中的观察盒子"""
    try:
        from . import machines
        boxes = machines.get_instabox_fleet_boxes(known_box_ids=known_ids or [])
        if boxes:
            return boxes
    except Exception:
        pass
    return []

class _BoxesListProxy(list):
    """动态代理，兼容模块级 BOXES 遍历与下标访问 (SSOT)"""
    def __iter__(self):
        return iter(get_fleet_boxes())
    def __len__(self):
        return len(get_fleet_boxes())
    def __getitem__(self, index):
        return get_fleet_boxes()[index]
    def __contains__(self, item):
        return item in get_fleet_boxes()

# SSOT 动态代理，废除死数据硬编码
BOXES = _BoxesListProxy()

_STATE_LABEL = {
    "running": "运行中",
    "paused": "已暂停",
    "cooling": "冷却中",
    "unknown": "未知",
}

_status_cache: Dict[str, Any] = {}
_cache_lock = threading.Lock()


def state_file_path() -> str:
    return os.environ.get("INSTABOX_RHYTHM_STATE") or STATE_FILE_DEFAULT


def parse_iso(s: Optional[str]) -> Optional[datetime]:
    """解析调度器状态文件里的 ISO 时间（带 Z 或 +00:00 均可）。"""
    if not s:
        return None
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
    except (ValueError, TypeError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def fmt_cst(dt: Optional[datetime]) -> Optional[str]:
    """UTC 时间格式化为 CST 显示串（MM-DD HH:MM）。"""
    if dt is None:
        return None
    return dt.astimezone(CST).strftime("%m-%d %H:%M")


def _account_view(account: str, raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """把 web_daemon.get_daemon_status 的返回收敛为舰队展示字段。

    注意 get_daemon_status 失败时返回 logged_in=False + busy=True（面板审计
    F14「拿不准就当忙」）；这里必须以 success 为准区分「不可达」与「已登出」，
    不能把不可达画成已登出。
    """
    if not raw or not raw.get("success"):
        return {"id": account, "ok": False, "logged_in": None, "busy": None}
    return {
        "id": account,
        "ok": True,
        "logged_in": raw.get("logged_in"),
        "busy": raw.get("busy"),
    }


def _fetch_live(account: str) -> Dict[str, Any]:
    """实时调一次 daemon /api/status（走面板已有路由，带鉴权头）。

    任何异常都收敛为不可达，绝不向外抛——单个账号失败不能炸掉整个端点。
    """
    try:
        from . import web_daemon  # 延迟导入，与 routes.py 的用法一致

        return _account_view(account, web_daemon.get_daemon_status(account))
    except Exception:
        return _account_view(account, None)


def fetch_statuses(accounts: List[str]) -> Dict[str, Dict[str, Any]]:
    """取一批账号的登录态：命中 30 秒缓存的直接返回，其余并行现调。"""
    now = time.time()
    out: Dict[str, Dict[str, Any]] = {}
    missing: List[str] = []
    with _cache_lock:
        for acc in accounts:
            hit = _status_cache.get(acc)
            if hit and now - hit[0] < STATUS_CACHE_TTL:
                out[acc] = hit[1]
            else:
                missing.append(acc)
    if missing:
        with ThreadPoolExecutor(max_workers=len(missing)) as ex:
            for acc, view in zip(missing, ex.map(_fetch_live, missing)):
                out[acc] = view
                with _cache_lock:
                    _status_cache[acc] = (now, view)
    return out


def box_view(box_id: str, accounts: List[str], entry: Optional[Dict[str, Any]],
             now: datetime, statuses: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """由单台盒子的状态文件条目算出展示字段（纯函数，便于测试）。"""
    view: Dict[str, Any] = {
        "id": box_id,
        "state": "unknown",
        "state_label": _STATE_LABEL["unknown"],
        "run_started_at": None,
        "max_run_min": None,
        "deadline": None,
        "remaining_sec": None,
        "elapsed_sec": None,
        "progress": None,
        "cooldown_until": None,
        "cooldown_remaining_sec": None,
        "last_decision": None,
        "accounts": [statuses.get(a, _account_view(a, None)) for a in accounts],
    }
    if not entry:
        return view
    seen = entry.get("last_seen") or {}
    view["last_decision"] = entry.get("last_decision")
    state_raw = seen.get("state")
    max_run = seen.get("maxRunMinutes")
    if isinstance(max_run, (int, float)):
        view["max_run_min"] = int(max_run)
    cooldown_until = parse_iso(seen.get("cooldownUntil"))
    # cooldownUntil 可能是过期残留值（如 edge-box-3 仍挂着 10-29 的旧值）：只有
    # 在未来时才算正在冷却。
    cooling = bool(cooldown_until and cooldown_until > now)
    if cooling and state_raw == "suspended":
        view["state"] = "cooling"
        view["cooldown_until"] = fmt_cst(cooldown_until)
        view["cooldown_remaining_sec"] = max(
            0, int((cooldown_until - now).total_seconds()))
    elif state_raw == "running":
        view["state"] = "running"
        started = parse_iso(seen.get("runStartedAt"))
        view["run_started_at"] = fmt_cst(started)
        if started and view["max_run_min"]:
            total = view["max_run_min"] * 60
            deadline = started + timedelta(minutes=view["max_run_min"])
            view["deadline"] = fmt_cst(deadline)
            view["remaining_sec"] = max(0, int((deadline - now).total_seconds()))
            view["elapsed_sec"] = max(0, int((now - started).total_seconds()))
            view["progress"] = max(0.0, min(1.0, view["elapsed_sec"] / total))
    elif state_raw == "suspended":
        view["state"] = "paused"
    view["state_label"] = _STATE_LABEL[view["state"]]
    return view


def _sort_key(view: Dict[str, Any]) -> Any:
    """冷却中排最前（按恢复时间），其次运行中（按剩余时间），再暂停/未知。"""
    state = view["state"]
    if state == "cooling":
        return (0, view["cooldown_remaining_sec"] or 0)
    if state == "running":
        return (1, view["remaining_sec"] if view["remaining_sec"] is not None
                else 1 << 30)
    if state == "paused":
        return (2, 0)
    return (3, 0)


def load_state(path: str) -> Dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    return data if isinstance(data, dict) else {}


def status(state_path: Optional[str] = None,
           fetch: Optional[Callable[[List[str]], Dict[str, Dict[str, Any]]]] = None,
           now: Optional[datetime] = None) -> Dict[str, Any]:
    """舰队状态全量响应。fetch 可注入（测试用假数据）；默认走真实 daemon。"""
    now = now or datetime.now(timezone.utc)
    path = state_path or state_file_path()
    file_info: Dict[str, Any] = {"path": path, "age_sec": None, "ok": False}
    warning = None
    entries: Dict[str, Any] = {}
    try:
        file_info["age_sec"] = int(time.time() - os.path.getmtime(path))
        entries = load_state(path)
        file_info["ok"] = True
        if file_info["age_sec"] > STATE_STALE_SEC:
            warning = "调度器状态文件已超 %d 分钟未更新" % (STATE_STALE_SEC // 60)
    except FileNotFoundError:
        warning = "调度器状态文件不存在（调度器未运行？）"
    except (OSError, ValueError) as e:
        warning = "调度器状态文件读取失败：%s" % e
    boxes_def = get_fleet_boxes(list(entries.keys()) if entries else None)
    all_accounts = [a for b in boxes_def for a in b["accounts"]]
    statuses = (fetch or fetch_statuses)(all_accounts)
    boxes = sorted(
        (box_view(b["id"], b["accounts"], entries.get(b["id"]), now, statuses)
         for b in boxes_def),
        key=_sort_key,
    )
    return {
        "success": True,
        "updated_at": now.astimezone(CST).strftime("%m-%d %H:%M:%S"),
        "state_file": file_info,
        "warning": warning,
        "boxes": boxes,
    }


def is_machine_cooling(account_or_mid: str, state_path: Optional[str] = None) -> Tuple[bool, Optional[int], Optional[str]]:
    """判断指定账号或机器是否处于 InstaBox 冷却中。
    返回 (is_cooling, remaining_sec, cooldown_until_str)"""
    acc = (account_or_mid or "").strip().lower()
    box_id = None
    for b in BOXES:
        if acc in b["accounts"] or acc == b["id"]:
            box_id = b["id"]
            break
    if not box_id:
        return False, None, None

    path = state_path or state_file_path()
    try:
        entries = load_state(path)
    except Exception:
        return False, None, None

    now = datetime.now(timezone.utc)
    entry = entries.get(box_id)
    if not entry:
        return False, None, None
    seen = entry.get("last_seen") or {}
    state_raw = seen.get("state")
    cooldown_until = parse_iso(seen.get("cooldownUntil"))
    cooling = bool(cooldown_until and cooldown_until > now)
    if cooling and state_raw == "suspended":
        remaining = max(0, int((cooldown_until - now).total_seconds()))
        until_str = fmt_cst(cooldown_until)
        return True, remaining, until_str
    return False, None, None
