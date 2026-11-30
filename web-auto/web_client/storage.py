"""web_client.storage: BrowserContext 全状态持久化管理。

支持导出与恢复：
1. Cookies（包括 Session Cookie 与持久化 Cookie）
2. LocalStorage（按 Origin 映射设备 Token、前端 Session 等信任凭据）
3. 风险现场自动冻结快照（Risk Freezing Snapshot）
"""

import os
import json
import time
import logging
from typing import Any, Dict, Optional

logger = logging.getLogger("web_client.storage")


def dump_storage_state(context: Any, path: str) -> Dict[str, Any]:
    """导出当前 BrowserContext 的全部状态（Cookies + LocalStorage）到 JSON 文件"""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    state: Dict[str, Any] = {"cookies": [], "origins": []}

    try:
        if hasattr(context, "storage_state"):
            # Playwright 原生方法
            state = context.storage_state(path=path)
            logger.info(f"StorageState successfully dumped via context.storage_state to {path}")
            return state
    except Exception as e:
        logger.debug(f"context.storage_state call failed, falling back to manual dump: {e}")

    # 手动回退方案
    try:
        cookies = context.cookies()
        state["cookies"] = cookies
    except Exception as e:
        logger.warning(f"Failed to dump cookies: {e}")

    origins_map: Dict[str, Dict[str, str]] = {}
    for page in getattr(context, "pages", []):
        try:
            if page.is_closed():
                continue
            origin = page.evaluate("() => window.location.origin")
            if origin and origin not in ("null", ""):
                storage_items = page.evaluate("""
                () => {
                    const items = {};
                    for (let i = 0; i < localStorage.length; i++) {
                        const k = localStorage.key(i);
                        if (k) items[k] = localStorage.getItem(k);
                    }
                    return items;
                }
                """)
                if storage_items:
                    origins_map[origin] = storage_items
        except Exception:
            pass

    state["origins"] = [
        {"origin": o, "localStorage": [{"name": k, "value": v} for k, v in items.items()]}
        for o, items in origins_map.items()
    ]

    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)

    return state


def load_storage_state(context: Any, path: str) -> bool:
    """从 JSON 文件将状态恢复至 BrowserContext（包含 Cookies 与 LocalStorage 预注）"""
    if not os.path.exists(path):
        logger.warning(f"Storage state file {path} does not exist")
        return False

    try:
        with open(path, "r", encoding="utf-8") as f:
            state = json.load(f)
    except Exception as e:
        logger.error(f"Failed to parse storage state file {path}: {e}")
        return False

    # 1. 恢复 Cookies
    cookies = state.get("cookies", [])
    if cookies:
        try:
            context.add_cookies(cookies)
            logger.info(f"Restored {len(cookies)} cookies from {path}")
        except Exception as e:
            logger.warning(f"Failed to restore cookies: {e}")

    # 2. 预注与恢复 LocalStorage
    origins = state.get("origins", [])
    if origins:
        origins_map: Dict[str, Dict[str, str]] = {}
        for entry in origins:
            orig = entry.get("origin")
            ls_list = entry.get("localStorage", [])
            if orig and ls_list:
                origins_map[orig] = {item["name"]: item["value"] for item in ls_list if "name" in item and "value" in item}

        if origins_map:
            payload_json = json.dumps(origins_map)
            restore_script = f"""
            (() => {{
                try {{
                    const originsMap = {payload_json};
                    const curOrigin = window.location.origin;
                    const items = originsMap[curOrigin];
                    if (items && window.localStorage) {{
                        for (const [k, v] of Object.entries(items)) {{
                            if (localStorage.getItem(k) === null) {{
                                localStorage.setItem(k, v);
                            }}
                        }}
                    }}
                }} catch (e) {{}}
            }})();
            """
            try:
                context.add_init_script(restore_script)
            except Exception as e:
                logger.debug(f"Failed to register localStorage restore init script: {e}")

            # 同时对当前已有激活页面尝试即时恢复
            for page in getattr(context, "pages", []):
                try:
                    if not page.is_closed():
                        page.evaluate(restore_script)
                except Exception:
                    pass

    return True


def freeze_risk_snapshot(page: Any, reason: str, output_dir: str = "screenshots") -> Optional[str]:
    """风控熔断现场快照取证与保留（截图与告警日志）"""
    try:
        os.makedirs(output_dir, exist_ok=True)
        ts = int(time.time())
        png_path = os.path.join(output_dir, f"risk_freeze_{ts}.png")
        if hasattr(page, "screenshot"):
            page.screenshot(path=png_path, full_page=True)
            logger.critical(f"🚨 风控现场快照已保存: {png_path} (原因: {reason})")
            return png_path
    except Exception as e:
        logger.error(f"Failed to take risk freeze snapshot: {e}")
    return None
