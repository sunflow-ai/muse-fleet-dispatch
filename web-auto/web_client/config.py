import os
from typing import Dict, Any, Optional
import yaml

DEFAULT_CONFIG_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.yaml")


def load_config(config_path: Optional[str] = None) -> Dict[str, Any]:
    path = config_path or DEFAULT_CONFIG_PATH
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    return {}


def parse_netscape_cookies(path: str) -> list[Dict[str, Any]]:
    """读取 Netscape 格式 cookies.txt，转换为 Playwright 可用的 cookie 列表"""
    cookies = []
    if not os.path.exists(path):
        return cookies

    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) < 7:
                continue
            domain, flag, path_val, secure_val, expires_val, name, value = parts[0], parts[1], parts[2], parts[3], parts[4], parts[5], parts[6]
            is_secure = secure_val.upper() == "TRUE" or name.startswith("__Host-") or name.startswith("__Secure-")
            cookie_dict = {
                "name": name,
                "value": value,
                "domain": domain.lstrip("."),
                "path": path_val if path_val else "/",
                "secure": is_secure,
            }
            try:
                exp = int(float(expires_val))
                if exp > 0:
                    cookie_dict["expires"] = exp
            except (ValueError, TypeError):
                pass

            cookies.append(cookie_dict)
    return cookies
