# -*- coding: utf-8 -*-
"""SSOT Configuration for Dispatch & Web-Auto Machines.

单一真相源（SSOT）：所有机器标识、直通配置、账号映射与展示名均在此统一管理，
废除代码中分散硬编码的 LOCAL_DAEMON_MACHINES / VALID_ACCOUNTS / local_machines。
"""
import json
import logging
import os
import time
from typing import Dict, Any, List, Set, Tuple, Optional

logger = logging.getLogger("dispatch.machines")

CONFIG_PATHS = [
    os.environ.get("DISPATCH_MACHINES_CONFIG"),
    os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "config", "machines.json"),
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "machines.json"),
    os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data", "machines.json"),
]

_CONFIG_CACHE: Optional[Dict[str, Any]] = None
_CONFIG_MTIME: float = 0.0
_CONFIG_FILE_PATH: Optional[str] = None


def get_config_path() -> str:
    for p in CONFIG_PATHS:
        if p and os.path.exists(p):
            return p
    return CONFIG_PATHS[1]


def load_config(force_reload: bool = False) -> Dict[str, Any]:
    global _CONFIG_CACHE, _CONFIG_MTIME, _CONFIG_FILE_PATH
    path = get_config_path()
    try:
        mtime = os.path.getmtime(path) if os.path.exists(path) else 0.0
        if not force_reload and _CONFIG_CACHE is not None and mtime == _CONFIG_MTIME:
            return _CONFIG_CACHE
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            # 地址外置：machines.json 里 url 写 $MESEE_URL / $HANK_URL，由此处从环境变量解析
            for _m in data.get("machines", []) or []:
                _u = _m.get("url") or ""
                if isinstance(_u, str) and _u.startswith("$"):
                    _m["url"] = os.environ.get(_u[1:], "")
            _CONFIG_CACHE = data
            _CONFIG_MTIME = mtime
            _CONFIG_FILE_PATH = path
            return data
    except Exception as e:
        logger.error(f"加载机器配置失败 ({path}): {e}")
        if _CONFIG_CACHE is not None:
            return _CONFIG_CACHE
    return {"default_machine": "agent-alpha", "machines": []}


def get_all_machines() -> List[Dict[str, Any]]:
    return load_config().get("machines", [])


def get_machine(mid: Optional[str]) -> Optional[Dict[str, Any]]:
    if not mid:
        return None
    raw = mid.strip().lower()
    for m in get_all_machines():
        if m.get("id", "").lower() == raw:
            return m
    return None


def get_default_machine() -> str:
    return load_config().get("default_machine", "agent-alpha")


def get_local_daemon_machines() -> Tuple[str, ...]:
    return tuple(m["id"] for m in get_all_machines() if m.get("is_local_daemon", False))


def get_passthrough_machines() -> Set[str]:
    return {m["id"] for m in get_all_machines() if m.get("passthrough", False)}


def is_local_daemon(mid: Optional[str]) -> bool:
    if not mid:
        return False
    raw = mid.strip().lower()
    return raw in {m["id"].lower() for m in get_all_machines() if m.get("is_local_daemon", False)}


def is_passthrough(mid: Optional[str]) -> bool:
    if not mid:
        return False
    raw = mid.strip().lower()
    return raw in {m["id"].lower() for m in get_all_machines() if m.get("passthrough", False)}


def get_daemon_routes() -> Dict[str, Tuple[str, str]]:
    """从 machines.json 动态提取所有已配置 daemon 路由 (primary, fallback) 的机器映射 (SSOT)"""
    routes: Dict[str, Tuple[str, str]] = {}
    for m in get_all_machines():
        mid = (m.get("id") or "").strip().lower()
        block = m.get("daemon_routes") or {}
        primary = block.get("primary")
        fallback = block.get("fallback")
        if mid and isinstance(primary, str) and isinstance(fallback, str):
            routes[mid] = (primary, fallback)
    return routes


def get_instabox_fleet_boxes(known_box_ids: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """从 machines.json 动态解析所有 InstaBox 盒子与其挂载账号列表 (SSOT)
    
    可通过 known_box_ids 补充无挂载账号的观察盒子（如 edge-box-4、tigerscopio）。
    """
    box_accounts: Dict[str, List[str]] = {}
    for m in get_all_machines():
        box_id = (m.get("instabox_box") or "").strip()
        mid = (m.get("id") or "").strip()
        if box_id and mid:
            box_accounts.setdefault(box_id, []).append(mid)

    # 包含补充的纯观察盒子
    for bid in (known_box_ids or []):
        if bid and bid not in box_accounts:
            box_accounts[bid] = []

    # 规范排序输出
    boxes = [{"id": bid, "accounts": accs} for bid, accs in box_accounts.items()]
    return sorted(boxes, key=lambda b: (len(b["accounts"]) == 0, b["id"]))


def sync_to_db(c) -> None:
    """自动将 machines.json 中的机器声明同步到 dispatch.db 的 machines 表。
    
    自动补齐缺失记录、激活已声明机器（revoked=0）、对齐 display_name 与 hark_account。
    """
    now = time.time()
    for m in get_all_machines():
        mid = m.get("id")
        if not mid:
            continue
        dname = m.get("display_name") or mid
        hank_acc = m.get("account") or None
        row = c.execute("SELECT id, display_name, hark_account, revoked FROM machines WHERE id=?", (mid,)).fetchone()
        if not row:
            dummy_hash = f"daemon_managed_{mid}"
            c.execute(
                "INSERT INTO machines(id, display_name, token_hash, created_at, revoked, hark_account, hark_account_src, hark_account_at) "
                "VALUES(?, ?, ?, ?, 0, ?, 'config', ?)",
                (mid, dname, dummy_hash, now, hank_acc, now if hank_acc else None)
            )
        else:
            updates = []
            params = []
            if row["revoked"] != 0:
                updates.append("revoked=0")
            if dname and row["display_name"] != dname:
                updates.append("display_name=?")
                params.append(dname)
            if hank_acc and row["hark_account"] != hank_acc:
                updates.append("hark_account=?, hark_account_src='config', hark_account_at=?")
                params.extend([hank_acc, now])
            if updates:
                sql = f"UPDATE machines SET {', '.join(updates)} WHERE id=?"
                params.append(mid)
                c.execute(sql, tuple(params))
