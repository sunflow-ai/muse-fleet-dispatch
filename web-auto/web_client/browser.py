import asyncio
import os
import re
import glob
import logging
from pathlib import Path
from typing import Optional, Dict, Any

_DEFAULT_CACHE_DIR = os.path.expanduser("~/.cache/ms-playwright")
if not os.environ.get("PLAYWRIGHT_BROWSERS_PATH") and os.path.exists(_DEFAULT_CACHE_DIR):
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = _DEFAULT_CACHE_DIR

# 优先使用无 CDP 泄漏的 Patchright，若未安装则平滑回退至 Playwright
try:
    from patchright.sync_api import sync_playwright, BrowserContext, Page, Playwright
    DRIVER_NAME = "patchright"
except ImportError:
    from playwright.sync_api import sync_playwright, BrowserContext, Page, Playwright
    DRIVER_NAME = "playwright"

from .config import load_config, parse_netscape_cookies
from .dom import JS_HARK_TAGGER

logger = logging.getLogger("web_client.browser")


def _get_stealth_js() -> str:
    """加载模块化原生级别 Stealth 伪装脚本（含 makeNative、Worker 拦截与窗口几何补偿）"""
    js_path = Path(__file__).parent / "stealth_scripts" / "stealth.js"
    if js_path.exists():
        return js_path.read_text(encoding="utf-8")
    return _SPOOF_JS


# 原型链伪装脚本回退定义
_SPOOF_JS = """
    try {
        Object.defineProperty(Navigator.prototype, 'platform', { get: () => 'Win32', configurable: true, enumerable: true });
        Object.defineProperty(Navigator.prototype, 'deviceMemory', { get: () => 8, configurable: true, enumerable: true });
        Object.defineProperty(Navigator.prototype, 'hardwareConcurrency', { get: () => 8, configurable: true, enumerable: true });
    } catch (e) {}
    try {
        Object.defineProperty(Screen.prototype, 'availHeight', { get: () => 1040, configurable: true, enumerable: true });
    } catch (e) {}
    'spoof-installed';
"""


def _find_chrome_executable() -> Optional[str]:
    """优先定位完整的桌面版 Chromium 二进制，杜绝轻量 headless-shell 导致缺少 window.chrome 与 plugins=0 的马脚"""
    search_dirs = []
    env_cache = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if env_cache and os.path.isdir(env_cache):
        search_dirs.append(env_cache)
    if os.path.isdir(_DEFAULT_CACHE_DIR) and _DEFAULT_CACHE_DIR not in search_dirs:
        search_dirs.append(_DEFAULT_CACHE_DIR)

    candidates = []
    for base in search_dirs:
        specific = os.path.join(base, "chromium-1243", "chrome-linux64", "chrome")
        if os.path.exists(specific):
            candidates.append(specific)
        matches = glob.glob(os.path.join(base, "chromium-*", "chrome-linux64", "chrome"))
        if matches:
            candidates.extend(sorted(matches, reverse=True))

    for p in candidates:
        if os.path.exists(p) and os.access(p, os.X_OK):
            return p
    return None


def _cleanup_stale_singleton_locks(profile_dir: str):
    """自动清理历史崩溃或异常退出的 Chromium 孤儿 Singleton 锁，防止出现 File exists (17) 无法自愈启动"""
    lock_file = os.path.join(profile_dir, "SingletonLock")
    target = None
    is_stale = False
    if os.path.islink(lock_file) or os.path.exists(lock_file):
        try:
            target = os.readlink(lock_file)
            parts = target.split("-")
            if len(parts) >= 2 and parts[-1].isdigit():
                pid = int(parts[-1])
                try:
                    os.kill(pid, 0)
                except OSError:
                    is_stale = True
            else:
                is_stale = True
        except Exception:
            is_stale = True
    else:
        # 没有 SingletonLock，若残留了 SingletonSocket/Cookie 亦一并清理
        is_stale = any(
            os.path.exists(os.path.join(profile_dir, f)) or os.path.islink(os.path.join(profile_dir, f))
            for f in ("SingletonSocket", "SingletonCookie")
        )

    if is_stale:
        logger.warning(f"检测到异常残留的孤儿锁文件 (dir={profile_dir}, target={target})，自动执行自愈清理")
        for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
            p = os.path.join(profile_dir, name)
            try:
                if os.path.islink(p) or os.path.exists(p):
                    os.unlink(p)
            except Exception as e:
                logger.debug(f"清理锁文件 {p} 失败: {e}")


class BrowserSession:
    """管理浏览器持久会话与反检测环境伪装（继承 x-operator 防风控配置）"""

    def __init__(
        self,
        config: Optional[Dict[str, Any]] = None,
        config_path: Optional[str] = None,
        profile_dir: Optional[str] = None,
        cookies_file: Optional[str] = None,
        headless: Optional[bool] = None,
    ):
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.cfg = load_config(config_path)
        if config:
            self.cfg.update(config)

        raw_cookie = cookies_file or self.cfg.get("cookies_file", "cookies/cookies.txt")
        self.cookies_file = raw_cookie if os.path.isabs(raw_cookie) else os.path.join(base_dir, raw_cookie)

        # 多账号隔离：根据 cookie 文件名自动派生独立的 profile 目录，避免跨账号会话冲突
        if profile_dir:
            self.profile_dir = profile_dir if os.path.isabs(profile_dir) else os.path.join(base_dir, profile_dir)
        else:
            cookie_base = os.path.splitext(os.path.basename(self.cookies_file))[0]
            if cookie_base and cookie_base not in ("cookies", "default"):
                self.profile_dir = os.path.join(base_dir, f"profile_{cookie_base}")
            else:
                self.profile_dir = os.path.join(base_dir, self.cfg.get("profile_dir", "profile"))

        if headless is not None:
            self.headless = headless
        else:
            self.headless = self.cfg.get("headless", True)

        self._playwright: Optional[Playwright] = None
        self._context: Optional[BrowserContext] = None
        self._page: Optional[Page] = None

    def start(self) -> Page:
        """启动浏览器并返回 Page 实例"""
        if self._page is not None and not self._page.is_closed():
            return self._page

        # 若之前已有残留上下文或未停止的 Playwright 句柄，先彻底清理避免旧循环未释放
        self.close()

        # 确保当前执行线程内没有遗留的 asyncio 循环
        try:
            asyncio.set_event_loop(None)
        except Exception:
            pass

        if DRIVER_NAME == "playwright":
            logger.warning("CRITICAL: 当前运行于原生 Playwright，未启用 Patchright C++ 级无 CDP 泄漏驱动！可能存在 navigator.webdriver 及 CDP Runtime.enable 泄漏风险。")
        else:
            logger.info(f"Using browser automation driver: {DRIVER_NAME}")
        self._playwright = sync_playwright().start()

        user_agent = self.cfg.get(
            "user_agent",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36",
        )
        viewport = self.cfg.get("viewport", {"width": 1920, "height": 1080})
        locale = self.cfg.get("locale", "zh-CN")
        timezone_id = self.cfg.get("timezone_id", "Asia/Shanghai")

        extra_headers = {}
        if self.cfg.get("sec_ch_ua"):
            extra_headers["sec-ch-ua"] = self.cfg["sec_ch_ua"]
        if self.cfg.get("sec_ch_ua_platform"):
            extra_headers["sec-ch-ua-platform"] = self.cfg["sec_ch_ua_platform"]
        if extra_headers:
            extra_headers["sec-ch-ua-mobile"] = "?0"

        # 吸收 x-operator 成熟启动参数：
        # 1. 禁用自动化标记
        # 2. 封堵 WebRTC 宿主机真实网卡 UDP 泄漏
        # 3. 规避 RenderDocument 跨文档瞬间 HeadlessChrome 品牌泄漏
        # 显式禁用 GPU：无头服务器无显卡，SwiftShader GPU 进程会在重绘频繁的
        # 页面（如 hark.com）上空转吃满核；不要依赖驱动默认参数——实测 controller 的
        # patchright 1.63 默认带 --disable-gpu、盒子的 1.64.4 默认不带，行为
        # 不一致，必须显式钉死（2026-11-16 hark 迁移实测：edge-box-2 上缺此参数时
        # GPU 进程空闲仍跑 ~165%，controller 上带参数约 65-86%）。
        launch_args = [
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--disable-gpu",
            "--disable-blink-features=AutomationControlled",
            "--disable-infobars",
            "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
            "--enforce-webrtc-ip-permission-check",
            "--dns-prefetch-disable",
            "--disable-features=RenderDocument",
            "--disable-threaded-animation",
        ]

        # 允许 Chromium 节流后台未激活视口与定时器，杜绝常驻守护多账号并发空转时累加吃满 CPU
        ignore_defaults = [
            "--enable-automation",
            "--disable-background-timer-throttling",
            "--disable-renderer-backgrounding",
            "--disable-backgrounding-occluded-windows",
        ]

        executable_path = _find_chrome_executable()
        if executable_path:
            logger.info(f"Using full desktop Chromium binary: {executable_path}")
        else:
            logger.warning("Full Chromium binary not found, falling back to default driver")

        # 启动前自愈检查：清理孤儿 SingletonLock，避免由于异常断电/重启引起的死锁
        _cleanup_stale_singleton_locks(self.profile_dir)

        proxy_val = self.cfg.get("proxy") or os.environ.get("WEB_AUTO_PROXY")
        proxy_config = {"server": proxy_val, "bypass": "localhost,127.0.0.1"} if proxy_val else None

        self._context = self._playwright.chromium.launch_persistent_context(
            self.profile_dir,
            executable_path=executable_path,
            headless=self.headless,
            user_agent=user_agent,
            viewport=viewport,
            locale=locale,
            timezone_id=timezone_id,
            extra_http_headers=extra_headers if extra_headers else None,
            proxy=proxy_config,
            args=launch_args,
            ignore_default_args=ignore_defaults,
        )

        stealth_code = _get_stealth_js()

        # 注册 context 级 init script（在所有 HTTP/HTTPS 文档加载首帧自动注入）
        try:
            self._context.add_init_script(stealth_code)
        except Exception as e:
            logger.debug(f"add_init_script failed: {e}")

        # Hark 消息标记器（脚本内按 hostname 自行门控，非 hark.com 直接返回）
        try:
            self._context.add_init_script(JS_HARK_TAGGER)
        except Exception as e:
            logger.debug(f"add_init_script (hark tagger) failed: {e}")

        # 注意：不要用 add_init_script 做原型链伪装——Patchright 会静默丢弃它
        # （实测 marker 丢失，platform 仍为 Linux）。伪装改由 install_spoof()
        # 在页面就绪后用 page.evaluate 直接注入，导航后由调用方重新注入。

        # 加载 cookies
        if os.path.exists(self.cookies_file):
            cookies = parse_netscape_cookies(self.cookies_file)
            if cookies:
                try:
                    self._context.add_cookies(cookies)
                    logger.info(f"Loaded {len(cookies)} cookies from {self.cookies_file}")
                except Exception as e:
                    logger.warning(f"Failed to add cookies: {e}")

        self._page = self._context.pages[0] if self._context.pages else self._context.new_page()

        stealth_code = _get_stealth_js()

        # 解析 UA 中的 Chrome 主版本与完整版本，确保与 userAgentMetadata/sec-ch-ua 严格三向对齐
        m = re.search(r"Chrome/([\d\.]+)", user_agent)
        if m:
            full_ver = m.group(1)
            major_ver = full_ver.split(".")[0]
        else:
            full_ver = "157.0.0.0"
            major_ver = "157"

        def _apply_cdp_stealth(target_page: Page):
            try:
                cdp = self._context.new_cdp_session(target_page)
                cdp.send("Emulation.setUserAgentOverride", {
                    "userAgent": user_agent,
                    "platform": "Win32",
                    "userAgentMetadata": {
                        "brands": [
                            {"brand": "Google Chrome", "version": major_ver},
                            {"brand": "Chromium", "version": major_ver},
                            {"brand": "Not=A?Brand", "version": "24"}
                        ],
                        "fullVersion": full_ver,
                        "platform": "Windows",
                        "platformVersion": "10.0.0",
                        "architecture": "x86",
                        "model": "",
                        "mobile": False,
                        "bitness": "64",
                        "wow64": False
                    }
                })
                # 核心：通过底层 CDP Page.addScriptToEvaluateOnNewDocument 彻底消灭首屏竞态
                cdp.send("Page.addScriptToEvaluateOnNewDocument", {"source": stealth_code})
            except Exception as e:
                logger.debug(f"CDP stealth registration skipped or error: {e}")

        # 为当前首个页面注入
        _apply_cdp_stealth(self._page)

        # 监听后续新创建的标签页，自动绑定 CDP 首屏注入
        try:
            self._context.on("page", _apply_cdp_stealth)
        except Exception:
            pass

        # 注入 stealth 反检测补丁
        try:
            from playwright_stealth import Stealth
            Stealth().apply_stealth_sync(self._page)
        except Exception as e:
            logger.debug(f"Stealth bypass skipped or error: {e}")

        # 在当前已有文档上立即执行一次
        self.install_spoof(self._page)

        return self._page

    def install_spoof(self, page: Optional[Page] = None) -> bool:
        """用 page.evaluate 直接注入原型链伪装（作为 CDP addScriptToEvaluateOnNewDocument 的安全补充）"""
        pg = page or self._page
        if pg is None or pg.is_closed():
            return False
        try:
            pg.evaluate(_get_stealth_js())
            return True
        except Exception as e:
            logger.debug(f"Spoof install skipped: {e}")
            return False

    @property
    def page(self) -> Page:
        if self._page is None or self._page.is_closed():
            return self.start()
        return self._page

    @property
    def context(self) -> BrowserContext:
        if self._context is None:
            self.start()
        return self._context

    def close(self):
        """关闭浏览器与释放资源"""
        if self._context:
            try:
                self._context.close()
            except Exception:
                pass
            self._context = None
            self._page = None

        if self._playwright:
            try:
                self._playwright.stop()
            except Exception:
                pass
            self._playwright = None

        try:
            asyncio.set_event_loop(None)
        except Exception:
            pass

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
