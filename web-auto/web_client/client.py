import os
import re
import time
import random
import logging
import base64
import queue
import threading
import hashlib
from typing import Optional, List, Dict, Any, Generator

from .browser import BrowserSession
from .biometrics import BiometricMotor
from .models import Message, SidebarStatus, PermissionCard, SessionState
from .dom import (
    UNDELIVERED_MARK,
    _EMOJI_RE,
    SendNotDelivered,
    normalize_user_text,
    delivery_snippet,
    delivered_how,
    delivered_match,
    is_approval_button_text,
    JS_STOP_GEN_VISIBLE,
    JS_DELIVERY_SNAPSHOT,
    JS_DOM_TO_MARKDOWN,
    JS_EXTRACT_SIDEBAR,
    JS_HARK_TAGGER,
    JS_HARK_RECONNECTING,
    parse_sidebar_data,
)

logger = logging.getLogger("web_client")


# 打断确认预算（D1）：Stop 点击后必须等页面真正退出生成态才算打断成功；
# 点击一次未停就再点一次，最坏约 2 次 x（点击 + 2s 验证）≈ 5s，
# 直接调用 stop_generation 的调用方超时须大于这个预算。
STOP_VERIFY_SEC = 2.0
STOP_MAX_ATTEMPTS = 2


# Hark 重连自愈刷新上限（fixround-b）：横幅持续可见时每 30 秒刷新一次页面；
# 连续 N 次刷新后横幅仍在，说明刷新修不好底层通道（2026-11-17 风暴：59 次
# 刷新 50 分钟无一次见效），停止刷新、只记一次 warning；横幅清除时重置。
# 消息收发走 REST/轮询，不依赖该实时通道，不受影响。
HARK_RECONNECT_MAX_RELOADS = 3


# App 真挂载判定（prewarm-mount v2）：2026-11-17 骨架屏实证——controller daemon 重启后
# agent-alpha/agent-beta 卡在骨架屏（bodyLen=7、消息 0 条），composer 壳已渲染，
# 旧的"只验 composer 存在"预热误判成功，静默卡死直到 E2E first-token 120 秒超时。
# 实测基线：骨架 7/0；健康页 agent-alpha 6259/40、agent-beta 5947/40、hark 5188/14；
# reload 恢复后 11783。阈值取 100：骨架与健康值之间各留一个数量级以上余量。
#
# v1（2026-11-17 11:57）把验证挂在每次 navigate_if_needed() 末尾、无冷却、
# 2500ms 重采样，部署即 reload 风暴（5 分钟 26 warning + 25 error 且加速，
# 页面永不挂载），12:01 回滚。v2 的五条铁律（parent 12:03 拍板）：
#  1. 冷却/宽限期：单次挂载等待上限 MOUNT_GRACE_SEC（90 秒；实测无探针时
#     40 秒内挂载，留 2 倍余量）；未挂载先等，不立即 reload。
#  2. 只在预热时跑：验证只在 start() 末尾调用一次（客户端创建时），
#     navigate_if_needed() 不触发；每客户端生命周期最多跑一次（_mount_checked）。
#  3. 等 load 事件后再判：宽限期内先等 load 事件（上限取剩余时间与 30 秒的
#     较小值，P2-1——load 迟迟不触发时采样不被推迟到宽限期末尾），不等加载
#     完成就判是误判；load 超时不等于卡死，继续采样判定。
#  4. bodyLen=0 跳过本次判定：正在导航时不做任何动作；整个宽限期内从未采到
#     非零样本时不 reload（fail-open）。
#  5. 最多 reload 一次：宽限期满仍卡死才 reload 一次，reload 后重新验证；
#     仍卡死记一条 error、停手，生命周期内不再重试。
MOUNT_MIN_BODY_LEN = 100
MOUNT_GRACE_SEC = 90.0
MOUNT_POLL_SEC = 5.0
MOUNT_MAX_RELOADS = 1
# load 事件单次等待上限（P2-1）：load 从不触发时，整个宽限期不能全耗在
# load 等待里——30 秒后转轮询采样，让挂载早被发现。
MOUNT_LOAD_WAIT_MAX_SEC = 30.0


def is_app_mounted(body_len, message_count):
    """app 真挂载判定（纯函数）：正文量达标 或 历史非空，二者任一成立即挂载。

    骨架屏两者皆无（bodyLen 个位数、消息 0 条）；空会话的健康页也有 UI 骨架
    文本（侧栏/标题/输入框占位），正文量远超阈值。
    """
    if message_count > 0:
        return True
    return (body_len or 0) >= MOUNT_MIN_BODY_LEN


# 挂载采样：body 可见文本长度 + 消息气泡数（muse.ai 与 hark.com 通用；
# hark 气泡由 JS_HARK_TAGGER 打上 data-message-item 标记）。
JS_MOUNT_PROBE = """() => ({bodyLen: (document.body.innerText || '').length,
    msgCount: document.querySelectorAll("div[data-message-item='true']").length})"""


# 账号→遗留数据文件名映射（集中说明：唯一一处保留旧名）。
# 账号改名 hark→hank 后，cookies/*.txt 与 profile_*/ 目录名按任务要求不动，
# hank 沿用 hark 的 cookie 文件与 profile 目录；登录态不受影响。
LEGACY_DATA_NAMES = {"hank": "hark"}


def resolve_data_name(account: str) -> str:
    """账号名映射到磁盘数据文件名（cookie / profile 共用同一基名）。"""
    return LEGACY_DATA_NAMES.get((account or "").strip().lower(), (account or "").strip().lower())


def _is_stale_reply(msg: Optional[Message], pre_asst: Optional[Message],
                    prev_asst_ids: Optional[set] = None) -> bool:
    """兜底 done 用的陈旧文本判定（v2 N8）：候选回复是否就是发送前已存在的那条。

    id 命中（平台 id 或与发送前最后一条相同）即判陈旧；id 不可用时（页面不给
    data-message-id、h- 哈希锚点漂移）退到全文相等判定——与 bridge 的 F5
    交叉校验同一取舍：模型两次回一字不差的短回复时可能误判，但兜底路径只在
    采样全程无收获时才走，误判代价是报空回复而非张冠李戴。
    """
    if msg is None:
        return True
    if prev_asst_ids and msg.id and msg.id in prev_asst_ids:
        return True
    if pre_asst is not None:
        if msg.id and pre_asst.id and msg.id == pre_asst.id:
            return True
        if msg.text and pre_asst.text and msg.text == pre_asst.text:
            return True
    return False


class WebClient:
    """Web 网页版自动化高层客户端控制器

    继承 x-operator 工业级防风控与生物力学架构：
    1. 优先使用 Patchright 消除 CDP 自动化痕迹
    2. 物理动力学电机（三次贝塞尔轨迹、截断高斯落点、QWERTY错字退格、指针回弹）
    3. WebRTC UDP 宿主机网卡泄漏封堵与跨文档 Headless 规避
    4. 旁路响应监听与 429 / 安全挑战硬锁定
    """

    def __init__(
        self,
        config: Optional[Dict[str, Any]] = None,
        config_path: Optional[str] = None,
        cookies_file: Optional[str] = None,
        profile_dir: Optional[str] = None,
        headless: Optional[bool] = None,
    ):
        self.session = BrowserSession(
            config=config,
            config_path=config_path,
            cookies_file=cookies_file,
            profile_dir=profile_dir,
            headless=headless,
        )
        self.cfg = self.session.cfg
        # 目标站点地址：默认即官方地址，可用环境变量覆盖（MESEE_URL / HANK_URL）
        _mesee_url = os.environ.get("MESEE_URL", "https://muse.ai").strip()
        _hank_url = os.environ.get("HANK_URL", "https://hark.com").strip()
        self.web_url = _mesee_url or self.cfg.get("web_url") or self.cfg.get("mesee_url") or ""
        # 若 cookie 文件包含 Hank 站点域名特征，自动将目标站点对齐至 HANK_URL
        if cookies_file and _hank_url and os.path.exists(cookies_file):
            try:
                from urllib.parse import urlparse as _urlparse
                _hank_host = _urlparse(_hank_url).netloc or _hank_url
                with open(cookies_file, "r", encoding="utf-8", errors="ignore") as _cf:
                    if _hank_host and _hank_host in _cf.read():
                        self.web_url = _hank_url
            except Exception:
                pass
        self.mesee_url = self.web_url
        self.is_locked: bool = False
        self.lock_reason: str = ""
        self.is_rate_limited: bool = False
        self._listener_attached: bool = False
        self.last_screenshot_bytes: Optional[bytes] = None
        self.last_screenshot_time: float = 0.0
        # 最近一次会话状态缓存：账号忙碌（流式发信占用执行线程）时供 daemon 状态接口即时返回，避免查询排队饿死
        self._last_logged_in: bool = True
        self._last_has_input: bool = True
        self._last_url: str = ""
        self._last_title: str = ""
        self._cdp_session = None
        self.action_queue = queue.Queue()
        self._pending_lock = threading.Lock()
        self._pending_cids: List[Dict[str, Any]] = []
        self._client_msg_map: Dict[str, str] = {}
        # 最近一次发送的送达回执：how（"item"/"text"）与匹配到的用户气泡 id
        # （v2 sent 回执的 dom_msg_id；"text" 形态无气泡时为 None）。
        self._last_send_delivery: Optional[str] = None
        self._last_delivery_id: Optional[str] = None
        # 账号标签（仅日志用）：cookie 文件名派生，如 agent-alpha.txt -> agent-alpha。
        # agent-alpha 实际用 agent-alpha.txt（无 agent-alpha.txt 时的回退），标签即为 edge-box-2。
        self._account_label = os.path.splitext(
            os.path.basename(cookies_file or ""))[0] or "?"
        # 预热挂载验证一次性状态（v2）：_mount_checked 置位后生命周期内不再验证；
        # _mount_reloads 计数 reload 次数（上限 MOUNT_MAX_RELOADS）；
        # _last_mount_sample 记录最近一次非零采样（reload 决策依据）。
        # P1-1：_mount_failed_at 记录 definitive 失败的时间戳（epoch 秒），
        # 失败时与 _mount_ok=False 一起置位，供 daemon 的 /api/accounts、
        # /api/health 暴露与挂载重试循环读取；只打标记，不触发任何重试。
        self._mount_checked: bool = False
        self._mount_ok: bool = True
        self._mount_reloads: int = 0
        self._last_mount_sample = None
        self._mount_failed_at = None

    def process_queued_actions(self):
        """处理外部在页面推流/等待期间提交的交互指令（如审批弹窗按钮点击）"""
        while hasattr(self, "action_queue") and not self.action_queue.empty():
            reply_ev = None
            try:
                item = self.action_queue.get_nowait()
                if not item:
                    continue
                act_type, act_val, reply_ev = item
                if act_type == "click":
                    # 已被请求方撤销（如点击接口等待超时）：跳过执行，杜绝「先报失败、事后补点」
                    if reply_ev and reply_ev.get("cancelled"):
                        reply_ev["done"].set()
                        continue
                    logger.info(f"在当前推流线程中执行交互动作: click('{act_val}')")
                    if reply_ev:
                        reply_ev["executed"] = True
                    ok = self.click_action(act_val)
                    if reply_ev:
                        reply_ev["result"] = ok
                        reply_ev["done"].set()
            except Exception as act_err:
                logger.warning(f"执行排队动作异常: {act_err}")
                if reply_ev:
                    reply_ev["error"] = str(act_err)
                    reply_ev["done"].set()

    def expire_queued_actions(self, reason: str = "生成已结束，排队动作已失效"):
        """流结束时由守护进程调用：把还排在队列里的动作全部置为失效并唤醒等待方，
        杜绝排队点击被下一轮推流补点（跨流补点）"""
        while hasattr(self, "action_queue"):
            try:
                item = self.action_queue.get_nowait()
            except Exception:
                break
            if not item:
                continue
            try:
                _act_type, _act_val, reply_ev = item
            except Exception:
                continue
            if reply_ev and not reply_ev["done"].is_set():
                reply_ev["error"] = reason
                reply_ev["expired"] = True
                reply_ev["done"].set()

    def _get_cdp(self):
        """获取或复用 Chrome DevTools Protocol (CDP) 会话，用于硬件级毫秒截屏与低损耗监控"""
        if self._cdp_session is None:
            if self.page and not self.page.is_closed():
                try:
                    self._cdp_session = self.page.context.new_cdp_session(self.page)
                except Exception as e:
                    logger.debug(f"CDP 会话初始化异常: {e}")
                    self._cdp_session = None
        return self._cdp_session

    def capture_screenshot(self, quality: int = 55, fmt: str = "webp", scale: float = 1.0) -> bytes:
        """捕获当前页面的 WebP/JPEG 快照并刷新缓存（优先使用 CDP 硬件级捕获，耗时 ~35ms）"""
        if not self.page or self.page.is_closed():
            raise RuntimeError("Browser page not available")
        cdp = self._get_cdp()
        if cdp:
            try:
                params: dict = {"format": fmt, "quality": quality}
                if scale < 0.99:
                    vp = self.page.viewport_size or {"width": 800, "height": 600}
                    w = vp.get("width", 800)
                    h = vp.get("height", 600)
                    params["clip"] = {"x": 0, "y": 0, "width": w, "height": h, "scale": scale}
                res = cdp.send("Page.captureScreenshot", params)
                b = base64.b64decode(res["data"])
                self.last_screenshot_bytes = b
                self.last_screenshot_time = time.time()
                return b
            except Exception as cdp_err:
                logger.debug(f"CDP 硬件截图降级: {cdp_err}")
                self._cdp_session = None

        # 降级备用：Playwright 标准截图（Playwright 原生仅支持 png/jpeg，webp 自动降级为 jpeg）
        pw_type = "jpeg" if fmt == "webp" else fmt
        b = self.page.screenshot(type=pw_type, quality=quality, animations="disabled")
        self.last_screenshot_bytes = b
        self.last_screenshot_time = time.time()
        return b

    def start(self):
        """启动浏览器并导航到首页"""
        page = self.session.start()
        self._attach_response_listener()
        if not page.url.startswith("http"):
            logger.info(f"Navigating to {self.web_url}")
            page.goto(self.web_url, wait_until="domcontentloaded")
            page.wait_for_timeout(3000)
            # 新文档会丢掉原型链伪装（Patchright 下 add_init_script 不生效），导航后重注
            self.session.install_spoof()
        # Hark 消息标记器：每次启动都注入（持久会话恢复时 URL 已是 http，上面分支不走；
        # init script 之外的双保险，非 hark 页面自动跳过）
        try:
            page.evaluate(JS_HARK_TAGGER)
        except Exception as _tag_err:
            logger.debug(f"标记器注入异常(start): {_tag_err}")
        # 预热挂载验证（v2）：只在客户端创建时跑一次；宽限期内等挂载、
        # 最多 reload 一次；任何异常 fail-open，不打断启动。
        self.verify_prewarm_mount()
        return self

    def _attach_response_listener(self):
        """挂载 CDP 响应旁路监听：检测 429 限流与安全挑战熔断"""
        if self._listener_attached:
            return

        def _on_response(response):
            try:
                status = response.status
                url = (getattr(response, "url", "") or "").lower()
                # 忽略 Cloudflare 后台静默探针脚本与常规无害遥测 (JSD / main.js)
                if "cdn-cgi/challenge-platform/" in url and any(x in url for x in ["/scripts/jsd", "/jsd/oneshot", "main.js"]):
                    return
                # 1. 活性与安全挑战检测（人脸、自拍、短信验证码、Arkose）
                if any(k in url for k in ["liveness", "checkpoint", "challenge", "arkose"]):
                    logger.critical(f"🚨 捕获到人机/安全验证挑战 (Status {status}): {url[:160]}")
                    self.is_locked = True
                    self.lock_reason = f"Security Challenge detected ({status}): {url[:100]}"
                    try:
                        from .storage import freeze_risk_snapshot
                        freeze_risk_snapshot(self.page, reason=self.lock_reason)
                    except Exception:
                        pass
                # 2. 429 限流检测（忽略前端纯遥测指标接口）
                elif status == 429:
                    if any(m in url for m in ["monitoring", "telemetry", "analytics", "metrics"]):
                        logger.debug(f"CDP 旁路忽略前端无害监控 429: {url[:100]}")
                        return
                    logger.warning(f"🚨 CDP 旁路捕获核心接口 HTTP 429 请求限流: {url[:160]}")
                    self.is_rate_limited = True
            except Exception:
                pass

        try:
            self.page.on("response", _on_response)
            self._listener_attached = True
        except Exception as e:
            logger.debug(f"Failed to attach response listener: {e}")

    def close(self):
        """关闭会话"""
        self.session.close()

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    @property
    def page(self):
        return self.session.page

    def navigate_if_needed(self):
        """确保停留在聊天页面并加载会话"""
        p = self.page
        domain = self.web_url.split("//")[-1].split("/")[0]
        if domain not in p.url:
            p.goto(self.web_url, wait_until="domcontentloaded")
            p.wait_for_timeout(3000)
            self.session.install_spoof()
            try:
                p.evaluate(JS_HARK_TAGGER)
            except Exception as _tag_err:
                logger.debug(f"标记器注入异常(goto): {_tag_err}")

        # 0. 自动恢复 Next.js 页面崩溃态 (Application Error / A critical error occurred)
        # 中英文都认：2026-11-17 实测崩溃屏是中文（「应用程序错误」「重新加载」），
        # 英文-only 检测器永远命中不了（P2-2）。
        if (p.locator("text='Application Error'").count() > 0
                or p.locator("button:has-text('Try again')").count() > 0
                or p.locator("text='应用程序错误'").count() > 0
                or p.locator("button:has-text('重新加载')").count() > 0):
            logger.warning("检测到网页端 Next.js Application Error 崩溃态，自动刷新重载自愈...")
            try:
                p.reload(wait_until="domcontentloaded")
                p.wait_for_timeout(2500)
                self.session.install_spoof()
                try:
                    p.evaluate(JS_HARK_TAGGER)
                except Exception as _tag_err:
                    logger.debug(f"标记器注入异常(崩溃刷新): {_tag_err}")
            except Exception as _re_err:
                logger.debug(f"页面刷新自愈重试: {_re_err}")

        # 0.1 Hark 实时连接卡死自愈：页面持续显示「正在重新连接」超过 30 秒时刷新重载
        # （2026-11-16 实测：代理闪断后 Hark 页面长连接不自恢复，消息只挂气泡发不出，
        #   刷新后才通；短暂闪断横幅只出现数秒，不会触发本逻辑）
        # fixround-b：连续 HARK_RECONNECT_MAX_RELOADS 次刷新无效后挂起自愈
        # （只记一次 warning），不再每分钟 reload；横幅清除时计数器与挂起态重置。
        if "hark.com" in p.url:
            try:
                _stuck = bool(p.evaluate(JS_HARK_RECONNECTING))
            except Exception:
                _stuck = False
            if _stuck:
                _since = getattr(self, "_hark_reconnect_since", None)
                if _since is None:
                    self._hark_reconnect_since = time.time()
                elif time.time() - _since > 30:
                    _reloads = getattr(self, "_hark_reconnect_reloads", 0)
                    if _reloads >= HARK_RECONNECT_MAX_RELOADS:
                        if not getattr(self, "_hark_reconnect_suspended", False):
                            self._hark_reconnect_suspended = True
                            logger.warning(
                                "hark reconnect self-heal suspended after %d ineffective reloads "
                                "(banner still present; messaging unaffected, REST/polling still works)",
                                HARK_RECONNECT_MAX_RELOADS)
                    else:
                        logger.warning("hark 页面「正在重新连接」持续超过 30 秒，自动刷新重载自愈...")
                        try:
                            p.reload(wait_until="domcontentloaded")
                            p.wait_for_timeout(2500)
                            self.session.install_spoof()
                            try:
                                p.evaluate(JS_HARK_TAGGER)
                            except Exception as _tag_err:
                                logger.debug(f"标记器注入异常(重连刷新): {_tag_err}")
                        except Exception as _re_err2:
                            logger.debug(f"hark 重连自愈刷新异常: {_re_err2}")
                        self._hark_reconnect_since = None
                        self._hark_reconnect_reloads = _reloads + 1
            else:
                self._hark_reconnect_since = None
                self._hark_reconnect_reloads = 0
                self._hark_reconnect_suspended = False

        # 若页面尚未渲染输入框且未见登录按钮，检查是否停留在资源库或空白态
        has_input = p.locator("textarea, [contenteditable='true']").count() > 0
        if not has_input:
            chat_nav = p.locator("a[aria-label*='聊天'], a[aria-label*='Chat' i]")
            if chat_nav.count() > 0:
                BiometricMotor.human_click(chat_nav.first, pre_delay_ms=80)
                try:
                    p.wait_for_selector("textarea, [contenteditable='true']", timeout=3000)
                except Exception:
                    p.wait_for_timeout(1000)
            else:
                if p.locator("button:text-is('Log in'), button:text-is('Sign in')").count() == 0:
                    try:
                        p.reload(wait_until="domcontentloaded")
                        p.wait_for_timeout(2000)
                    except Exception:
                        pass

    # -------------------------------------------------------------------------
    # 预热挂载验证（v2）
    # -------------------------------------------------------------------------
    def _probe_app_mount(self):
        """采样挂载状态，返回 {"bodyLen": int, "msgCount": int}。

        采样失败返回 None（fail-open：调用方不触发重载，不打断正常流程）。
        """
        try:
            res = self.page.evaluate(JS_MOUNT_PROBE)
        except Exception as _e:
            logger.debug(f"挂载采样异常: {_e}")
            return None
        if not isinstance(res, dict):
            return None
        try:
            return {
                "bodyLen": int(res.get("bodyLen") or 0),
                "msgCount": int(res.get("msgCount") or 0),
            }
        except (TypeError, ValueError):
            return None

    def _wait_for_mount_until(self, deadline: float) -> bool:
        """宽限期内等 app 挂载：先等 load 事件，再轮询采样。

        - load 事件：最多等 min(剩余时间, MOUNT_LOAD_WAIT_MAX_SEC)；load 超时
          不等于卡死，继续采样判定。
        - 轮询采样：每 MOUNT_POLL_SEC 秒一次，直到 deadline。
        - bodyLen==0（正在导航）或采样失败：跳过本次判定，继续等，不做动作。
        - 非零采样记入 self._last_mount_sample（reload 决策依据）。
        返回 True=已挂载；False=宽限期满仍未挂载。
        """
        remaining = deadline - time.time()
        if remaining > 0:
            try:
                # 注意：Playwright 里 timeout=0 表示"不限时"，故下限取 1ms。
                # P2-1：上限取 min(remaining, MOUNT_LOAD_WAIT_MAX_SEC)——load
                # 从不触发时不把整个宽限期耗在 load 等待里，轮询采样早开始。
                self.page.wait_for_load_state(
                    "load", timeout=max(
                        1, int(min(remaining, MOUNT_LOAD_WAIT_MAX_SEC) * 1000)))
            except Exception as _e:
                logger.debug(f"等待 load 事件超时/异常（继续采样判定）: {_e}")
        while True:
            sample = self._probe_app_mount()
            if sample is not None and sample["bodyLen"] != 0:
                self._last_mount_sample = sample
                if is_app_mounted(sample["bodyLen"], sample["msgCount"]):
                    return True
            remaining = deadline - time.time()
            if remaining <= 0:
                return False
            time.sleep(min(MOUNT_POLL_SEC, remaining))

    def _mark_mount_failed(self) -> None:
        """记录挂载验证 definitive 失败：失败标记 + 失败时间戳（P1-1）。

        不变量：_mount_failed_at 非空 ⟺ _mount_ok 为 False。只打标记，
        不触发任何重试——重试由 daemon 的挂载重试循环驱动；start()/verify
        内部绝不 recycle，避免重入。调用后内层函数立即返回 False。
        """
        self._mount_ok = False
        self._mount_failed_at = time.time()

    def verify_prewarm_mount(self) -> bool:
        """预热挂载验证（v2）：只在客户端创建时跑一次，fail-open。

        宽限期内等挂载 → 仍卡死则 reload 最多一次 → reload 后重新验证 →
        仍卡死记一条 error、停手。任何异常都 fail-open 返回 True，不打断
        客户端创建；第二次起调用直接返回首次结果，不再探针、不再 reload。
        """
        if getattr(self, "_mount_checked", False):
            return getattr(self, "_mount_ok", True)
        self._mount_checked = True
        try:
            return self._verify_prewarm_mount_inner()
        except Exception as _e:
            logger.warning(f"预热挂载验证异常（fail-open，不影响启动）: {_e}")
            self._mount_ok = True
            self._mount_failed_at = None  # fail-open 时不留失败标记
            return True

    def _verify_prewarm_mount_inner(self) -> bool:
        """verify_prewarm_mount 的实现：阶段 A 等挂载 → 阶段 B 一次 reload →
        阶段 C reload 后重新验证。"""
        label = getattr(self, "_account_label", "?")
        p = self.page
        try:
            if p is None or p.is_closed():
                logger.debug(f"账号 [{label}] 预热挂载验证跳过：页面不可用")
                self._mount_ok = True
                return True
        except Exception:
            self._mount_ok = True
            return True
        # 域名不对（恢复的标签页不在 app 域）：跳过验证，navigate_if_needed
        # 随后会导航到正确域名；不在此 reload 一个无关页面。
        domain = (self.web_url or "").split("//")[-1].split("/")[0]
        try:
            url = p.url or ""
        except Exception:
            url = ""
        if domain and domain not in url:
            logger.debug(
                f"账号 [{label}] 预热挂载验证跳过：当前不在 app 域（{url[:80]}）")
            self._mount_ok = True
            return True
        # 阶段 A：宽限期内等挂载
        if self._wait_for_mount_until(time.time() + MOUNT_GRACE_SEC):
            self._mount_ok = True
            return True
        # 宽限期满仍未挂载：必须有真实的"卡死骨架"观测才 reload；
        # 从未采到非零样本（一直在导航、或采样持续失败）时不 reload。
        stuck = self._last_mount_sample
        if stuck is None:
            logger.info(
                "账号 [%s] 预热挂载验证未采到有效样本，跳过刷新（fail-open）",
                label)
            self._mount_ok = True
            return True
        # 双重保险：正常流程下 _mount_checked 已保证只跑一次，此处再守一次上限。
        if getattr(self, "_mount_reloads", 0) >= MOUNT_MAX_RELOADS:
            logger.error(
                "账号 [%s] app 挂载失败：宽限期满仍卡死（bodyLen=%d, messages=%d），"
                "已达 reload 上限，不再重试",
                label, stuck["bodyLen"], stuck["msgCount"])
            self._mark_mount_failed()
            return False
        # 阶段 B：reload 最多一次
        logger.warning(
            "账号 [%s] 疑似骨架屏卡死（bodyLen=%d, messages=%d），宽限期 %d 秒已满，"
            "刷新一次重试（预热唯一一次）…",
            label, stuck["bodyLen"], stuck["msgCount"], int(MOUNT_GRACE_SEC))
        try:
            p.reload(wait_until="domcontentloaded")
            p.wait_for_timeout(2500)
            self.session.install_spoof()
            try:
                p.evaluate(JS_HARK_TAGGER)
            except Exception as _tag_err:
                logger.debug(f"标记器注入异常(预热挂载刷新): {_tag_err}")
        except Exception as _re_err:
            logger.debug(f"挂载自愈刷新异常: {_re_err}")
            logger.error(
                "账号 [%s] app 挂载失败：刷新本身失败（%s），页面未真正挂载，"
                "需人工检查", label, _re_err)
            self._mark_mount_failed()
            return False
        self._mount_reloads = getattr(self, "_mount_reloads", 0) + 1
        # 阶段 C：reload 后重新验证（同样宽限期；先清掉 reload 前的采样，
        # 使失败日志反映 reload 后的观测）。
        self._last_mount_sample = None
        if self._wait_for_mount_until(time.time() + MOUNT_GRACE_SEC):
            healed = self._last_mount_sample or {"bodyLen": 0, "msgCount": 0}
            logger.info(
                "账号 [%s] 挂载自愈成功（bodyLen=%d, messages=%d）",
                label, healed["bodyLen"], healed["msgCount"])
            self._mount_ok = True
            return True
        stuck2 = self._last_mount_sample
        if stuck2 is None:
            logger.error(
                "账号 [%s] app 挂载失败：刷新后 %d 秒内未采到有效样本，"
                "页面未真正挂载，需人工检查",
                label, int(MOUNT_GRACE_SEC))
        else:
            logger.error(
                "账号 [%s] app 挂载失败：刷新后仍卡死（bodyLen=%d, messages=%d），"
                "页面未真正挂载，需人工检查",
                label, stuck2["bodyLen"], stuck2["msgCount"])
        self._mark_mount_failed()
        return False

    # -------------------------------------------------------------------------
    # 状态与登录
    # -------------------------------------------------------------------------
    def is_logged_in(self, ensure_navigation: bool = False) -> bool:
        """检查当前是否处于已登录状态（默认只读探测，不主动触发页面重载）"""
        if ensure_navigation:
            self.navigate_if_needed()
        p = self.page
        has_input = p.locator("textarea, [contenteditable='true']").count() > 0
        if not has_input and ensure_navigation:
            try:
                p.wait_for_selector("textarea, [contenteditable='true']", timeout=1500)
                has_input = True
            except Exception:
                pass
        login_btn = p.locator("button:text-is('Log in'), button:text-is('Sign in'), a[href*='/login'], a[href*='/signin']").count()
        if has_input:
            return login_btn == 0
        domain = self.web_url.split("//")[-1].split("/")[0]
        return domain in p.url and (login_btn == 0)

    def get_session_state(self, ensure_navigation: bool = False) -> SessionState:
        """获取当前页面会话状态元信息（默认非阻塞快速只读观察）"""
        if ensure_navigation:
            self.navigate_if_needed()
        p = self.page
        has_input = p.locator("textarea, [contenteditable='true']").count() > 0
        logged_in = self.is_logged_in(ensure_navigation=False)
        state = SessionState(
            logged_in=logged_in,
            has_input=has_input,
            url=p.url,
            title=p.title(),
        )
        self._last_logged_in = state.logged_in
        self._last_has_input = state.has_input
        self._last_url = state.url
        self._last_title = state.title
        return state

    # -------------------------------------------------------------------------
    # 消息获取
    # -------------------------------------------------------------------------
    def get_messages(self, limit: int = 20) -> List[Message]:
        """获取当前聊天会话的消息列表（包含文本、交互按钮、图片及文件附件）"""
        self.navigate_if_needed()
        p = self.page

        js_extract_msgs = f"""() => {{
            {JS_DOM_TO_MARKDOWN}
            const items = Array.from(document.querySelectorAll("div[data-message-item='true']"));
            const resList = items.map(item => {{
                const role = item.getAttribute("data-message-role") || "unknown";
                const id = item.getAttribute("data-message-id") || "";

                // 1. 提取操作/交互按钮
                const buttons = Array.from(item.querySelectorAll("button"))
                    .map(b => (b.innerText || "").trim())
                    .filter(t => t.length > 0 && !["Copy response", "Reply", "React"].includes(t));

                // 2. 提取正文中的图片（过滤微型图标与头像）
                const images = Array.from(item.querySelectorAll("img"))
                    .filter(img => {{
                        const src = img.src || "";
                        const cls = img.className || "";
                        if (!src || src.startsWith("data:image/svg")) return false;
                        if (cls.includes("avatar") || cls.includes("icon")) return false;
                        if (img.naturalWidth > 0 && img.naturalWidth < 32) return false;
                        if (img.clientWidth > 0 && img.clientWidth < 32) return false;
                        return true;
                    }})
                    .map(img => ({{
                        src: img.src,
                        alt: img.alt || "",
                        width: String(img.naturalWidth || img.clientWidth || 0),
                        height: String(img.naturalHeight || img.clientHeight || 0)
                    }}));

                // 3. 提取文件与下载附件
                const files = [];
                // 3.1 显式 a[download] 或文件扩展名下载链接
                Array.from(item.querySelectorAll("a")).forEach(a => {{
                    const href = a.href || "";
                    const download = a.getAttribute("download");
                    const text = (a.innerText || "").trim();
                    const isFileExt = /[.](pdf|zip|tar|gz|7z|csv|xlsx|docx|pptx|json|py|txt|md|png|jpe?g|webp)$/i.test(href.split("?")[0]);
                    const isFileUrl = href.includes("/download") || href.includes("/attachment") || href.includes("/files/") || href.startsWith("blob:");
                    if (download || isFileExt || isFileUrl) {{
                        const name = download || text || href.split("/").pop().split("?")[0] || "file";
                        if (!files.some(f => f.url === href)) {{
                            files.push({{ name, url: href, size: "" }});
                        }}
                    }}
                }});

                // 3.2 附件卡片容器 (例如带有文件名和下载图标的 Card 结构)
                Array.from(item.querySelectorAll("[data-slot='file-card'], [class*='file-card'], [class*='attachment']")).forEach(card => {{
                    const nameEl = card.querySelector("[class*='name'], [class*='title'], span, p");
                    const linkEl = card.querySelector("a") || card.closest("a");
                    const sizeEl = card.querySelector("[class*='size']");
                    if (linkEl && linkEl.href) {{
                        const name = nameEl ? nameEl.innerText.trim() : (linkEl.innerText.trim() || "file");
                        if (!files.some(f => f.url === linkEl.href)) {{
                            files.push({{
                                name: name,
                                url: linkEl.href,
                                size: sizeEl ? sizeEl.innerText.trim() : ""
                            }});
                        }}
                    }}
                }});

                // 4. 正文文本（优先定位原生 Markdown 正文容器，剔除排队碎屑）
                let text = "";
                if (role === "assistant") {{
                    const contentContainer = item.querySelector("[data-message-part='text'], [class*='prose'], [class*='message-content'], [class*='markdown']");
                    const targetNode = contentContainer || item;
                    text = domToMarkdown(targetNode).replace(/\\n{{3,}}/g, "\\n\\n").trim();
                    text = text.replace(/^(?:助手消息|AI助手|Agent)[：:]\\s*/, "");
                    if (text.startsWith("浏览器已") && text.length < 50) {{
                        text = "";
                    }}
                }} else {{
                    const clone = item.cloneNode(true);
                    clone.querySelectorAll("button").forEach(b => b.remove());
                    text = clone.innerText.trim();
                    text = text.replace(/^(?:用户消息|用户|User)[：:]\\s*/, "");
                }}

                return {{ id, role, text, buttons, images, files }};
            }});

            // 5. 扫描页面全局悬浮的权限审批弹窗（如 Tailscale/工具授权、站点权限，支持中英文全部变体）
            const POS_RE = /(允许|同意|授权|批准|信任|allow|approve|grant|authorize|accept|permit)/i;
            const NEG_RE = /(拒绝|禁止|阻止|不允许|不批准|取消|deny|reject|decline|block|don'?t allow|disallow|never allow|cancel)/i;
            const isApprovalBtn = (txt) => {{
                const s = (txt || "").trim().toLowerCase();
                if (!s || s.length > 50) return false;
                if (["copy", "reply", "react", "share", "edit", "close", "复制", "回复", "编辑", "分享"].includes(s)) return false;
                return POS_RE.test(s) || NEG_RE.test(s);
            }};

            const approvalButtons = [];
            const approvalCard = document.querySelector("[style*='hatch-approval'], [class*='approval'], [data-slot*='approval'], [role='alertdialog']");
            if (approvalCard) {{
                Array.from(approvalCard.querySelectorAll("button")).forEach(b => {{
                    const txt = (b.innerText || "").trim();
                    if (txt && txt.length < 50 && !["Copy response", "Reply", "React"].includes(txt) && !approvalButtons.includes(txt)) {{
                        approvalButtons.push(txt);
                    }}
                }});
            }}

            Array.from(document.querySelectorAll("button"))
                .filter(b => isApprovalBtn(b.innerText))
                .forEach(b => {{
                    const txt = (b.innerText || "").trim();
                    if (!approvalButtons.includes(txt)) approvalButtons.push(txt);
                }});

            if (approvalButtons.length > 0) {{
                for (let i = resList.length - 1; i >= 0; i--) {{
                    if (resList[i].role === "assistant") {{
                        approvalButtons.forEach(btn => {{
                            if (!resList[i].buttons.includes(btn)) resList[i].buttons.push(btn);
                        }});
                        break;
                    }}
                }}
            }}
            return resList;
        }}"""
        raw_msgs = p.evaluate(js_extract_msgs) or []
        messages = [
            Message(
                id=m.get("id", ""),
                role=m.get("role", "unknown"),
                text=m.get("text", ""),
                buttons=m.get("buttons", []),
                images=m.get("images", []),
                files=m.get("files", []),
            )
            for m in raw_msgs
        ]

        # 1. 空 ID 确定性哈希兜底：以最近的平台稳定 ID 为锚点，抵抗 50 条滑动窗口雪崩
        last_stable_id = "root"
        for msg in messages:
            if msg.id and msg.id.strip():
                last_stable_id = msg.id.strip()
            else:
                norm_text = " ".join((msg.text or "").split())
                h = hashlib.sha256(f"{last_stable_id}:{msg.role}:{norm_text}".encode("utf-8")).hexdigest()
                msg.id = f"h-{h[:16]}"
                last_stable_id = msg.id

        # 2. 页面「未确认送达」徽标：从正文剥离，转成结构化状态
        for msg in messages:
            if msg.role == "user" and (msg.text or "").rstrip().endswith(UNDELIVERED_MARK):
                msg.text = (msg.text or "").rstrip()[: -len(UNDELIVERED_MARK)].rstrip()
                msg.delivery = "failed"

        # 3. client_msg_id 关联：只绑定发送后新出现、文本归一化后完全相等、且尚未被占用的用户消息
        self._bind_pending_client_ids(messages)

        if limit > 0:
            return messages[-limit:]
        return messages

    # ------------------------------------------------------------------
    # client_msg_id 待确认队列（透传聊天框乐观消息 ↔ 页面真实消息）
    # ------------------------------------------------------------------
    PENDING_CID_TTL_SEC = 180.0

    def register_pending_client_msg(self, client_msg_id: Optional[str], text: str) -> None:
        """登记一条待确认的透传消息；记录登记时已存在的用户消息 ID，绑定时只认之后新出现的消息"""
        if not client_msg_id:
            return
        with self._pending_lock:
            if any(p["cid"] == client_msg_id for p in self._pending_cids):
                return
            before = {m.id for m in (getattr(self, "_last_eval_messages", None) or []) if m.role == "user" and m.id}
            self._pending_cids.append({
                "cid": client_msg_id,
                "norm": normalize_user_text(text),
                "ts": time.time(),
                "before": before,
            })

    def _bind_pending_client_ids(self, messages: List[Message]) -> None:
        # 待确认项在 TTL 内一直保留并每次重新核对：页面会先给乐观消息一个临时 ID、随后换成正式 ID，
        # 绑定必须跟着换，不能绑一次就出队
        now = time.time()
        client_map = self._client_msg_map
        present = {m.id for m in messages}
        with self._pending_lock:
            self._pending_cids = [p for p in self._pending_cids if now - p["ts"] < self.PENDING_CID_TTL_SEC]
            for p in self._pending_cids:
                cid = p["cid"]
                if client_map.get(cid) in present:
                    continue
                others = {v for k, v in client_map.items() if k != cid}
                for msg in messages:
                    if msg.role != "user" or not msg.id or msg.id in others or msg.id in p["before"]:
                        continue
                    if msg.client_msg_id and msg.client_msg_id != cid:
                        continue
                    if normalize_user_text(msg.text) == p["norm"]:
                        client_map.pop(cid, None)
                        client_map[cid] = msg.id
                        break
        # 有界：只保留最近 200 条映射
        if len(client_map) > 200:
            for k in list(client_map.keys())[: len(client_map) - 200]:
                client_map.pop(k, None)
        by_plat = {v: k for k, v in client_map.items()}
        for msg in messages:
            if not msg.client_msg_id and msg.id in by_plat:
                msg.client_msg_id = by_plat[msg.id]

    def pending_cid_for(self, text: str) -> Optional[str]:
        norm = normalize_user_text(text)
        with self._pending_lock:
            for p in reversed(self._pending_cids):
                if p["norm"] == norm:
                    return p["cid"]
        return None

    def _dom_reply_after_prompt(self, prompt: str, client_msg_id: Optional[str], exclude_ids=None) -> Optional[Message]:
        """在最近一次 DOM 快照中找本轮用户消息之后的最后一条非空助手回复"""
        msgs = getattr(self, "_last_eval_messages", None) or []
        norm = normalize_user_text(prompt)
        idx = -1
        for k in range(len(msgs) - 1, -1, -1):
            m = msgs[k]
            if m.role == "user" and m.id not in (exclude_ids or ()) and ((client_msg_id and m.client_msg_id == client_msg_id) or normalize_user_text(m.text) == norm):
                idx = k
                break
        if idx < 0:
            return None
        for m in reversed(msgs[idx + 1:]):
            if m.role == "assistant" and ((m.text or "").strip() or m.buttons):
                return m
        return None

    def _get_latest_assistant_message(self) -> Optional[Message]:
        msgs = self.get_messages(limit=10)
        for m in reversed(msgs):
            if m.role == "assistant":
                return m
        return None

    # -------------------------------------------------------------------------
    # 发送辅助：生成态等待、输入框定位、送达校验
    # -------------------------------------------------------------------------
    def _is_generating_now(self) -> bool:
        try:
            return bool(self.page.evaluate(JS_STOP_GEN_VISIBLE))
        except Exception:
            return False

    def _wait_generation_idle(self, timeout_sec: float = 3.0) -> bool:
        """等页面退出「生成中」（停止生成按钮消失）。打断后立刻打字+回车会撞上页面停止过渡态，导致输入被吞。
        返回是否已空闲；超时不抛错（页面可能因外部任务长期挂着生成态），由送达校验兜底。"""
        deadline = time.time() + max(0.0, timeout_sec)
        while True:
            if not self._is_generating_now():
                return True
            if time.time() >= deadline:
                logger.info(f"页面 {timeout_sec:.1f}s 内仍在生成态，继续发送并依赖送达校验")
                return False
            self.page.wait_for_timeout(150)

    def _locate_composer(self):
        """定位聊天输入框：可见、可编辑、不在弹窗里的最后一个 textarea/contenteditable（而不是全局 .first）。
        找不到时退回 .first，保持旧行为。"""
        p = self.page
        cands = p.locator("textarea, [contenteditable='true']")
        try:
            n = cands.count()
        except Exception:
            n = 0
        for i in range(n - 1, -1, -1):
            loc = cands.nth(i)
            try:
                ok = loc.evaluate(
                    """el => { const r = el.getBoundingClientRect(); const cs = getComputedStyle(el);
                        return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none'
                            && !el.disabled && !el.readOnly
                            && !el.closest("[role='dialog'], [role='alertdialog'], [aria-hidden='true']"); }"""
                )
            except Exception:
                ok = False
            if ok:
                return loc
        if n:
            logger.warning(f"未找到可见可编辑的输入框（候选 {n} 个），退回第一个")
        return cands.first

    def _delivery_snapshot(self, snip: str) -> Dict[str, Any]:
        try:
            return self.page.evaluate(JS_DELIVERY_SNAPSHOT, snip) or {"users": [], "occ": 0}
        except Exception as e:
            logger.debug(f"送达快照失败: {e}")
            return {"users": [], "occ": 0}

    @staticmethod
    def _delivered_how(before: Dict[str, Any], after: Dict[str, Any], snip: str) -> Optional[str]:
        return delivered_how(before, after, snip)

    def _await_delivery(self, before: Dict[str, Any], snip: str, timeout_sec: float) -> Optional[str]:
        deadline = time.time() + timeout_sec
        while True:
            how, dom_id = delivered_match(before, self._delivery_snapshot(snip), snip)
            if how:
                # 记下匹配到的气泡 id：stream_message 的 sent 回执需要它（v2 §2.2.1）。
                # 只有 "item" 形态有 id；"text" 形态 dom_id 为 None。
                self._last_delivery_id = dom_id
                return how
            if time.time() >= deadline:
                return None
            self.page.wait_for_timeout(250)

    def _drop_pending_client_msg(self, client_msg_id: Optional[str]) -> None:
        if not client_msg_id:
            return
        with self._pending_lock:
            self._pending_cids = [p for p in self._pending_cids if p["cid"] != client_msg_id]

    def _click_stop_button(self) -> bool:
        """点一次网页 Stop 按钮（极速 evaluate 优先，locator 选择器兜底）。

        只报告“点没点上”，不报告“停没停下”——停没停下由 stop_generation
        在点击后重新轮询生成态来确认（D1）。
        """
        try:
            p = self.page
            # 优先使用极速 evaluate 直接触发 DOM 点击，2ms 极速响应
            try:
                stopped = p.evaluate("""() => {
                    const isStopGenBtn = (el) => {
                        if (!el || el.disabled) return false;
                        const aria = (el.getAttribute("aria-label") || "").trim().toLowerCase();
                        const txt = (el.innerText || "").trim().toLowerCase();
                        // 严格排除外部工具/任务卡片上的「停止任务」和确认弹窗，绝不能把任务卡片误当成流式停止按钮
                        if (aria.includes("任务") || aria.includes("task") || txt.includes("任务") || txt.includes("task")) return false;
                        if (el.closest("[role='dialog'], [role='alertdialog'], [class*='modal']")) return false;
                        if (aria.includes("stop generating") || aria.includes("停止生成")) return true;
                        if (/^(stop|停止|停止生成)$/i.test(txt)) return true;
                        if (el.classList.contains("stop-generating-button") || el.getAttribute("data-testid")?.toLowerCase().includes("stop")) return true;
                        // 在输入框容器内的 stop/停止 按钮（AI 生成时输入框右侧变成的停止按钮）
                        const inInputArea = !!el.closest("form, [class*='input'], [class*='composer']");
                        if (inInputArea && (aria.includes("stop") || aria.includes("停止") || txt.includes("stop") || txt.includes("停止"))) return true;
                        return false;
                    };

                    const candidates = Array.from(document.querySelectorAll("button[aria-label*='Stop' i], button[aria-label*='停止' i], button.stop-generating-button, button[data-testid*='stop' i], form button, div[class*='input'] button"));
                    for (const el of candidates) {
                        if (isStopGenBtn(el)) {
                            el.click();
                            return true;
                        }
                    }
                    return false;
                }""")
                if stopped:
                    logger.info("已通过 DOM evaluate 极速点击 Stop 按钮打断生成")
                    return True
            except Exception:
                pass

            stop_selectors = [
                "button[aria-label*='停止生成' i]",
                "button[aria-label*='Stop generating' i]",
                "button.stop-generating-button",
                "form button:has-text('停止')",
                "form button:has-text('Stop')",
                "div[class*='input'] button:has-text('停止')",
                "div[class*='input'] button:has-text('Stop')",
            ]
            for sel in stop_selectors:
                loc = p.locator(sel)
                if loc.count() > 0:
                    try:
                        loc.first.click(timeout=800)
                        logger.info("已成功点击网页 Stop 按钮打断生成")
                        return True
                    except Exception as e:
                        logger.warning(f"点击 Stop 按钮失败: {e}")
            return False
        except Exception as err:
            logger.warning(f"探测 Stop 按钮异常: {err}")
            return False

    def stop_generation(self) -> bool:
        """主动打断当前正在生成的回复（点击网页 Stop 按钮）。

        D1：只点按钮不算打断成功——点击后必须等页面真正退出生成态（停止生成
        按钮消失）才返回 True；一次点击未停就再点一次；两次都未确认返回 False，
        调用方不得把这次打断当成已停止。
        """
        for attempt in range(1, STOP_MAX_ATTEMPTS + 1):
            if not self._click_stop_button():
                # 页面上根本没有 Stop 按钮：无生成可打断（保持旧契约返回 False）。
                return False
            if self._wait_generation_idle(STOP_VERIFY_SEC):
                logger.info(f"打断已确认：页面退出生成态（第 {attempt} 次点击）")
                return True
            logger.warning(f"点击 Stop 后页面仍在生成态（第 {attempt} 次），重试")
        logger.warning("打断未确认：多次点击后页面仍在生成态")
        return False

    # -------------------------------------------------------------------------
    # 发送消息与等待回复（融入物理拟人电机与附件上传）
    # -------------------------------------------------------------------------
    def send_message(
        self,
        text: str,
        attachments: Optional[List[str]] = None,
        wait: bool = True,
        timeout_sec: int = 60,
        poll_interval: float = 0.8,
    ) -> Optional[Message]:
        """发送消息到当前聊天窗口

        支持本地图片/文件附件上传：
        - 走 Patchright 真实 input[type='file'] 事件注入（无弹窗、抗行为指纹）
        - 等待前端 React 附件预览卡片挂载

        使用生物力学电机：
        1. 贝塞尔寻路 + 截断高斯落点聚焦输入框
        2. QWERTY 邻键错字退格纠错（英文）与可信 insertText（中文）
        3. 硬件微动触点时长回车提交
        4. 动作后指针脱靶回弹与视线阅读驻留
        """
        if self.is_locked:
            raise RuntimeError(f"浏览器会话已被安全熔断器锁定，拒绝写入操作: {self.lock_reason}")

        if not self.is_logged_in(ensure_navigation=True):
            raise RuntimeError("浏览器尚未处于登录状态，请检查 Cookie 或登录会话")

        # 本轮送达回执清零：上一轮的 _last_delivery_id 不得漏进本轮的 sent 事件。
        self._last_delivery_id = None
        self._last_send_delivery = None

        p = self.page

        # 0. 若有附件，挂载上传
        if attachments:
            abs_files = [os.path.abspath(f) for f in attachments if os.path.exists(f)]
            if abs_files:
                logger.info(f"Uploading {len(abs_files)} attachments: {abs_files}")
                file_input = p.locator("input[type='file']").first
                if file_input.count() > 0:
                    file_input.set_input_files(abs_files)
                    # 等待附件预览卡片挂载
                    try:
                        p.wait_for_selector(
                            "[aria-label*='移除' i], [aria-label*='Remove' i], [class*='attachment']",
                            timeout=8000,
                        )
                    except Exception:
                        p.wait_for_timeout(2000)
                    p.wait_for_timeout(800)
                else:
                    logger.warning("No input[type='file'] found on page to upload attachments")

        # 0. 自动关闭可能遮挡输入框的误触弹窗（如“停止这项任务？”）
        try:
            cancel_btn = p.locator("[role='dialog'] button, [role='alertdialog'] button").filter(has_text=re.compile(r"^(取消|cancel|close|关闭)$", re.I))
            if cancel_btn.count() > 0:
                logger.warning("检测到页面存在残留阻塞遮罩弹窗，点击取消关闭以恢复输入框焦点")
                cancel_btn.first.click(timeout=1000)
                p.wait_for_timeout(200)
        except Exception:
            pass

        # 0.5 刚打断过（或页面仍在停止过渡中）：先等停止生成按钮消失再动输入框，最多 3 秒
        self._wait_generation_idle(3.0)

        box = self._locate_composer()
        snip = delivery_snippet(text)
        snap_before = self._delivery_snapshot(snip)

        # 1. 拟人高斯点击输入框聚焦
        BiometricMotor.human_click(box, pre_delay_ms=40)
        p.wait_for_timeout(60)

        # 检查并清理可能残留的草稿或旧输入
        try:
            cur_val = box.evaluate("el => ((el.value !== undefined ? el.value : el.innerText) || '').trim()")
            if cur_val:
                logger.info(f"输入框存在残留文本 '{cur_val[:30]}'，全选清空")
                p.keyboard.press("ControlOrMeta+a")
                p.wait_for_timeout(40)
                p.keyboard.press("Backspace")
                p.wait_for_timeout(60)
        except Exception as _clear_err:
            logger.debug(f"检查清理旧输入框异常: {_clear_err}")

        # 记录发送前最后一条 assistant 消息的 id
        prev_assistant = self._get_latest_assistant_message()
        prev_id = prev_assistant.id if prev_assistant else None

        # 2. 拟人输入：单行短文本走拟人按键敲击；长文本（>40字或含换行）走真人体感原子化粘贴，杜绝提前分开发送
        is_long_or_multiline = len(text) > 40 or "\n" in text or "\r" in text
        if is_long_or_multiline:
            logger.info(f"检测到多行/长文本 (长度={len(text)})，采用真人体感原子化粘贴模式")
            BiometricMotor.human_paste(p, text)
        else:
            BiometricMotor.human_type(p, text)
        p.wait_for_timeout(60)

        # 校验：检查输入框中是否确实填入了内容！如果仍为空，说明获焦失败（可能被遮罩或焦点错位拦截）
        try:
            entered_val = box.evaluate("el => ((el.value !== undefined ? el.value : el.innerText) || '').trim()")
        except Exception:
            entered_val = ""

        if not entered_val:
            logger.warning("输入框内容仍为空，首次键入未上屏，尝试强制 focus 后采用 CDP insert_text 兜底注入")
            try:
                box.focus()
                p.wait_for_timeout(40)
                p.keyboard.insert_text(text)
                p.wait_for_timeout(60)
            except Exception as _f_err:
                logger.error(f"兜底聚焦输入失败: {_f_err}")

        # 3. 敲击 Enter 键提交（带微动触点时长）
        BiometricMotor.press_key(p, "Enter")
        p.wait_for_timeout(100)

        # 4. 检查输入框内容是否已被消费清空；若未清空则尝试点击页面发送按钮作为双重保险
        try:
            remain = box.evaluate("el => ((el.value !== undefined ? el.value : el.innerText) || '').trim()")
        except Exception:
            remain = ""

        if remain:
            logger.info(f"Enter 提交后输入框仍有残留内容，尝试点击页面发送按钮: {remain[:30]}")
            for sel in [
                "button[aria-label*='Send' i]",
                "button[type='submit']",
                "button:has(svg):right-of(textarea, [contenteditable='true'])",
                "button:has-text('Send')",
            ]:
                loc = p.locator(sel)
                if loc.count() > 0:
                    try:
                        BiometricMotor.human_click(loc.first, pre_delay_ms=40)
                        p.wait_for_timeout(100)
                        break
                    except Exception:
                        pass

        # 4.5 送达校验：页面上必须出现这条用户消息，不能只看输入框被清空
        how = self._await_delivery(snap_before, snip, 6.0)
        if not how:
            try:
                remain2 = box.evaluate("el => ((el.value !== undefined ? el.value : el.innerText) || '').trim()")
            except Exception:
                remain2 = ""
            if remain2 and snip and snip in " ".join(remain2.split()):
                # 文字被页面退回输入框（如停止过渡中提交被拒）：等生成态结束后再提交一次，仅此一次
                logger.warning("消息未上屏且原文仍在输入框，等待页面空闲后重试提交一次")
                self._wait_generation_idle(5.0)
                BiometricMotor.press_key(p, "Enter")
                how = self._await_delivery(snap_before, snip, 5.0)
        if not how:
            logger.warning(f"发送未送达：页面上没有出现这条消息: {text[:60]}")
            try:
                self.capture_screenshot(quality=50)
            except Exception:
                pass
            raise SendNotDelivered(f"消息未出现在页面上（未送达）: {text[:30]}")
        self._last_send_delivery = how

        # 5. 动作后鼠标自然脱靶漂移与驻留（非阻塞流式时轻微脱靶不休眠）
        if wait:
            BiometricMotor.post_action_relax_and_dwell(p, min_sec=0.2, max_sec=0.5)

        logger.info(f"Sent prompt（已确认送达:{how}）: {text[:60]}")

        # 立即捕获最新视口快照，确保输入内容与发送动作在视口中即时可见（送达后立即绕过旧帧缓存）
        try:
            self.capture_screenshot(quality=55)
        except Exception as _snap_err:
            logger.warning(f"送达后捕获视口快照异常: {_snap_err}")

        if not wait:
            return None

        # 5. 循环等待 Assistant 的新消息出现并稳定（防抖）
        start_time = time.time()
        last_seen_text = ""
        stable_count = 0

        while (time.time() - start_time) < timeout_sec:
            time.sleep(poll_interval)
            latest = self._get_latest_assistant_message()
            if not latest or latest.id == prev_id:
                continue

            current_text = latest.text.strip()
            if current_text and current_text == last_seen_text:
                stable_count += 1
                if stable_count >= 2:
                    logger.info("Assistant reply stream complete.")
                    return latest
            else:
                last_seen_text = current_text
                stable_count = 0

        logger.warning(f"Wait reply timed out after {timeout_sec}s")
        return self._get_latest_assistant_message()

    def stream_message(
        self,
        text: str,
        attachments: Optional[List[str]] = None,
        timeout_sec: Optional[int] = None,
        poll_interval: float = 0.08,
        abort_event: Optional[threading.Event] = None,
        min_stable_sec: float = 1.5,
        client_msg_id: Optional[str] = None,
    ):
        """发送消息并通过生成器实时逐字流式返回增量内容与事件。
        默认不设超时时间，持续等待至模型生成完成。

        Yields:
            Dict: {"type": "status"|"delta"|"done"|"error", ...}
        """
        if self.is_locked:
            yield {"type": "error", "message": f"安全挑战锁定熔断: {self.lock_reason}"}
            return

        prompt = text.strip()
        if not prompt:
            yield {"type": "error", "message": "Text cannot be empty"}
            return

        self._active_prompt = prompt
        self._active_client_msg_id = client_msg_id
        self.register_pending_client_msg(client_msg_id, prompt)
        self._latest_stream_data = None
        p = self.page
        self.navigate_if_needed()
        prev_info = p.evaluate("""() => {
            const items = Array.from(document.querySelectorAll("div[data-message-item='true']"));
            const users = [];
            const assts = [];
            for (const el of items) {
                const role = el.getAttribute("data-message-role");
                const id = el.getAttribute("data-message-id") || "";
                if (id) {
                    if (role === "user") users.push(id);
                    else if (role === "assistant") assts.push(id);
                }
            }
            return { users, assts, count: items.length };
        }""") or {}
        prev_user_ids = set(prev_info.get("users", []))
        prev_asst_ids = set(prev_info.get("assts", []))
        prev_count = int(prev_info.get("count", 0))

        # 发送前最后一条助手消息（N8 陈旧文本防线）：两处兜底 done（30s 无内容、
        # 循环结束超时）取"最新助手消息"时，必须排除它，否则 done 会带上上一轮
        # 的回复。抓取失败时退到保温缓存，再失败则为 None（此时只靠 id 判定）。
        pre_asst = None
        try:
            pre_asst = self._get_latest_assistant_message()
        except Exception as _pre_err:
            logger.debug(f"发送前基线抓取失败，改用保温缓存: {_pre_err}")
        if pre_asst is None:
            for _m in reversed(getattr(self, "_last_eval_messages", None) or []):
                if _m.role == "assistant":
                    pre_asst = _m
                    break

        # 1. 拟人发送（优化至极速入框与敲击提交）
        self._last_send_delivery = None
        try:
            self.send_message(text=prompt, attachments=attachments, wait=False)
        except SendNotDelivered as e:
            self._drop_pending_client_msg(client_msg_id)
            self._active_prompt = None
            self._active_client_msg_id = None
            yield {"type": "error", "code": "not_delivered", "message": str(e)}
            return
        delivered_as_item = getattr(self, "_last_send_delivery", None) == "item"
        # 确保发信送达后最新视口快照已就绪，回写缓存供 /api/screenshot 毫秒级命中
        if not getattr(self, "last_screenshot_bytes", None) or (time.time() - getattr(self, "last_screenshot_time", 0.0)) > 0.5:
            try:
                self.capture_screenshot(quality=55)
            except Exception as _snap_err:
                logger.warning(f"发信回执前快照刷新异常: {_snap_err}")
        yield {"type": "status", "status": "sent", "message": "已键入并发送至页面",
               "dom_msg_id": getattr(self, "_last_delivery_id", None)}

        # 2. 轮询捕获 DOM 增量流（多气泡/多卡片全量聚合，彻底避免单气泡切换死锁）
        start_time = time.time()
        last_thinking_ping = 0.0
        last_text = ""
        stable_rounds = 0
        buttons = []
        approval_question = ""
        images = []
        files = []

        js_check_latest = ("(args) => {\n" + JS_DOM_TO_MARKDOWN + """
            const prevUsers = new Set(args.prev_users || []);
            const prevAssts = new Set(args.prev_assts || []);
            const prevCount = args.prev_count || 0;
            const allItems = Array.from(document.querySelectorAll("div[data-message-item='true']"));

            // 严格排除任务卡片上的「停止任务」和确认弹窗，仅匹配真正的 AI 文本推流 Stop 按钮
            const allStopCandidates = Array.from(document.querySelectorAll("button[aria-label*='Stop' i], button[aria-label*='停止' i], button.stop-generating-button, [class*='generating'] button, form button, div[class*='input'] button"));
            const stopBtn = allStopCandidates.find(b => {
                if (!b || b.disabled) return false;
                const aria = (b.getAttribute("aria-label") || "").toLowerCase();
                const txt = (b.innerText || "").toLowerCase();
                if (aria.includes("任务") || aria.includes("task") || txt.includes("任务") || txt.includes("task")) return false;
                if (b.closest("[role='dialog'], [role='alertdialog'], [class*='modal']")) return false;
                const inInput = !!b.closest("form, [class*='input'], [class*='composer']");
                if (aria.includes("stop generating") || aria.includes("停止生成")) return true;
                if (/^(stop|停止|停止生成)$/i.test(txt)) return true;
                if (b.classList.contains("stop-generating-button") || b.getAttribute("data-testid")?.toLowerCase().includes("stop")) return true;
                if (inInput && (aria.includes("stop") || aria.includes("停止") || txt.includes("stop") || txt.includes("停止"))) return true;
                return false;
            });
            const hasTyping = !!document.querySelector(".typing, [class*='generating'], [class*='streaming']");
            const isGenerating = !!stopBtn || hasTyping;

            if (allItems.length === 0) {
                return {
                    count: 0,
                    text: "",
                    buttons: [],
                    images: [],
                    files: [],
                    is_generating: isGenerating,
                    is_thinking: isGenerating,
                    has_active_task: false,
                    is_interim: false
                };
            }

            // 1. 定位本轮对话边界：找到本轮最新发送的用户消息
            let userBoundaryIdx = -1;
            for (let i = allItems.length - 1; i >= 0; i--) {
                const item = allItems[i];
                if (item.getAttribute("data-message-role") === "user") {
                    const uid = item.getAttribute("data-message-id") || "";
                    if (!prevUsers.has(uid) || prevUsers.size === 0) {
                        userBoundaryIdx = i;
                        break;
                    }
                }
            }

            // 2. 收集属于本轮的所有 Assistant 气泡（三重可靠兜底定位）
            let asstItems = [];
            if (userBoundaryIdx >= 0) {
                asstItems = allItems.slice(userBoundaryIdx + 1).filter(el => el.getAttribute("data-message-role") === "assistant");
            }
            if (asstItems.length === 0 && prevCount > 0 && allItems.length > prevCount) {
                asstItems = allItems.slice(prevCount).filter(el => el.getAttribute("data-message-role") === "assistant");
            }
            if (asstItems.length === 0) {
                asstItems = allItems.filter(el => {
                    if (el.getAttribute("data-message-role") !== "assistant") return false;
                    const aid = el.getAttribute("data-message-id") || "";
                    return aid ? !prevAssts.has(aid) : false;
                });
            }

            // 检查当前轮次的 Assistant 气泡内部是否有正在运行的工具/任务（严格局限在本轮气泡内部，严禁扫描侧栏或旧气泡）
            const activeWidgets = asstItems.flatMap(item => Array.from(item.querySelectorAll("[class*='widget'], [class*='task']"))).filter(el => {
                const inner = (el.innerText || "");
                const isTask = inner.includes("浏览器") || inner.includes("提取") || inner.includes("运行") || inner.includes("搜索");
                if (!isTask) return false;
                const isDone = inner.includes("已完成") || inner.includes("已结束") || inner.includes("完成");
                if (isDone) return false;
                const hasPending = inner.includes("正在") || inner.includes("排队") || inner.includes("处理中") || inner.includes("稍等") || inner.includes("稍候");
                const hasSpinner = !!el.querySelector("[class*='spin'], [class*='loading'], [class*='pulse']");
                return hasPending || hasSpinner;
            });
            const hasActiveTask = activeWidgets.length > 0;

            // 3. 聚合本轮所有气泡的纯文本、Action 按钮、图片与附件
            const texts = [];
            const actionButtons = [];
            const actionImages = [];
            const actionFiles = [];

            for (const item of asstItems) {
                // 操作/交互按钮
                Array.from(item.querySelectorAll("button"))
                    .map(b => (b.innerText || "").trim())
                    .filter(t => t.length > 0 && !["Copy response", "Reply", "React"].includes(t))
                    .forEach(btn => { if (!actionButtons.includes(btn)) actionButtons.push(btn); });

                // 图片
                Array.from(item.querySelectorAll("img"))
                    .filter(img => {
                        const src = img.src || "";
                        const cls = img.className || "";
                        if (!src || src.startsWith("data:image/svg") || cls.includes("avatar") || cls.includes("icon")) return false;
                        if ((img.naturalWidth > 0 && img.naturalWidth < 32) || (img.clientWidth > 0 && img.clientWidth < 32)) return false;
                        return true;
                    })
                    .forEach(img => {
                        if (!actionImages.some(im => im.src === img.src)) {
                            actionImages.push({ src: img.src, alt: img.alt || "" });
                        }
                    });

                // 文件与下载附件
                Array.from(item.querySelectorAll("a")).forEach(a => {
                    const href = a.href || "";
                    const download = a.getAttribute("download");
                    const text = (a.innerText || "").trim();
                    const isFileExt = /\\.(pdf|zip|tar|gz|7z|csv|xlsx|docx|pptx|json|py|txt|md|png|jpe?g|webp)$/i.test(href.split("?")[0]);
                    const isFileUrl = href.includes("/download") || href.includes("/attachment") || href.includes("/files/") || href.startsWith("blob:");
                    if (download || isFileExt || isFileUrl) {
                        if (!actionFiles.some(f => f.url === href)) {
                            actionFiles.push({ name: download || text || "file", url: href });
                        }
                    }
                });

                // 正文提取（优先定位原生 Markdown 正文容器，剔除排队中间态碎屑）
                const contentContainer = item.querySelector("[data-message-part='text'], [class*='prose'], [class*='message-content'], [class*='markdown']");
                const targetNode = contentContainer || item;
                const t = domToMarkdown(targetNode).replace(/\\n{3,}/g, "\\n\\n").trim();
                if (t && !(t.startsWith("浏览器已") && t.length < 50)) texts.push(t);
            }

            // 扫描全局悬浮的审批卡片组件（如 Hatch 权限确认弹窗、Tailscale/工具授权、站点权限等，支持中英文全部变体）
            let approvalQuestion = "";
            const isApprovalBtn = (txt) => {
                const s = (txt || "").trim().toLowerCase();
                if (!s || s.length > 20) return false;
                if (["copy", "reply", "react", "share", "edit", "close", "复制", "回复", "编辑", "分享"].includes(s)) return false;
                return /^(允许|总是允许|本次允许|同意|授权|批准|信任|拒绝|禁止|阻止|不允许|不批准|取消)$/i.test(s) ||
                       /^(allow|always allow|allow once|approve|grant|authorize|accept|permit|deny|reject|decline|block|cancel)$/i.test(s);
            };

            const approvalCard = document.querySelector("[style*='hatch-approval'], [class*='approval'], [data-slot*='approval'], [role='alertdialog']");
            if (approvalCard) {
                Array.from(approvalCard.querySelectorAll("button")).forEach(b => {
                    const txt = (b.innerText || "").trim();
                    if (txt && txt.length < 50 && !["Copy response", "Reply", "React"].includes(txt) && !actionButtons.includes(txt)) {
                        actionButtons.push(txt);
                    }
                });
                const h = approvalCard.querySelector("h1, h2, h3, h4, [class*='title'], [class*='header']");
                if (h && h.innerText) {
                    approvalQuestion = h.innerText.trim().split(/\\r?\\n/)[0];
                }
            }

            Array.from(document.querySelectorAll("button"))
                .filter(b => isApprovalBtn(b.innerText))
                .forEach(b => {
                    const txt = (b.innerText || "").trim();
                    if (!actionButtons.includes(txt)) actionButtons.push(txt);
                    if (!approvalQuestion) {
                        let parent = b.parentElement;
                        for (let depth = 0; depth < 7 && parent && parent !== document.body; depth++) {
                            const pText = (parent.innerText || "").trim();
                            if (pText.includes("？") || pText.includes("?")) {
                                const lines = pText.split(/\\r?\\n/).map(l => l.trim()).filter(Boolean);
                                const qLine = lines.find(l => l.includes("？") || l.includes("?"));
                                if (qLine && qLine.length < 150) {
                                    approvalQuestion = qLine;
                                    break;
                                }
                            }
                            parent = parent.parentElement;
                        }
                    }
                });

            // 检查本轮用户消息是否有“未确认送达”报错，或页面出现断连/加载失败
            let hasDeliveryError = false;
            let deliveryErrorMsg = "";
            if (userBoundaryIdx >= 0) {
                const uItem = allItems[userBoundaryIdx];
                const alertEl = uItem.querySelector("[role='alert'], [data-pel-impression*='error']");
                if (alertEl && /未确认送达|发送失败/i.test(alertEl.innerText)) {
                    // 若助手已在回复、已有文字或正在生成，说明消息实际上已成功送达（页面仅为弱网/迟延确认的误报标），绝不报错
                    if (asstItems.length === 0 && texts.length === 0 && !isGenerating) {
                        hasDeliveryError = true;
                        deliveryErrorMsg = alertEl.innerText.trim();
                    }
                }
            }
            const connErr = document.querySelector("*[class*='destructive'], *[role='alert']");
            if (!hasDeliveryError && connErr && /连接错误|聊天无法完成加载/i.test(connErr.innerText)) {
                hasDeliveryError = true;
                deliveryErrorMsg = connErr.innerText.trim();
            }

            const hasApproval = actionButtons.length > 0;
            const lastTextSnippet = texts.length > 0 ? texts[texts.length - 1].trim() : "";
            // 如果文本以常见的过渡句结尾（如"稍等"、"正在为你"、"等它们回来"），标记为过渡态避免早退
            const isInterim = /(稍等|稍候|稍等片刻|正在处理|正在为你|正在为您|正在扒|马上为您|马上为你|等它们回来|等回复|并进来|派去问|两边都派|合在一起|等回来)[。！!…\\s]*$/i.test(lastTextSnippet);

            return {
                count: asstItems.length,
                text: texts.join("\\n\\n"),
                buttons: actionButtons,
                approval_question: approvalQuestion,
                images: actionImages,
                files: actionFiles,
                is_generating: isGenerating && !hasApproval,
                is_thinking: ((isGenerating || hasActiveTask || isInterim || (asstItems.length === 0 && userBoundaryIdx >= 0))) && !hasApproval,
                has_active_task: hasActiveTask,
                is_interim: isInterim,
                has_approval: hasApproval,
                has_delivery_error: hasDeliveryError,
                delivery_error: deliveryErrorMsg
            };
        }""")

        # 只要未指定 timeout_sec 或当前时间未超出 timeout_sec，就持续等待至生成完毕；默认不设超时限制
        eval_fail_streak = 0
        eval_recovered = False
        last_progress_time = start_time
        last_text_change_time = start_time
        last_approval_ping = 0.0
        last_approval_buttons = []
        MIN_STABLE_SEC = max(0.1, min_stable_sec)
        MAX_SAFETY_TIMEOUT = timeout_sec if timeout_sec is not None else 900.0
        current_poll_interval = poll_interval
        last_dom_refresh = 0.0
        dom_reply_sig = None
        dom_reply_since = 0.0
        last_is_generating = True
        last_state_log = time.time()
        while (time.time() - start_time) < MAX_SAFETY_TIMEOUT:
            # 分片睡眠，确保外部 abort_event 能在 25ms 内即时响应打断
            sleep_end = time.time() + current_poll_interval
            while time.time() < sleep_end:
                if abort_event and abort_event.is_set():
                    break
                time.sleep(min(0.025, max(0.005, sleep_end - time.time())))

            if abort_event and abort_event.is_set():
                logger.info("收到外部中止信号，立即退出 stream_message 并打断网页生成")
                stopped = self.stop_generation()
                if not stopped:
                    logger.warning("打断未确认：页面可能仍在生成，轮次文本以最终 DOM 采样为准")
                # 打断瞬间页面可能又多吐了几个字：最后采一次 DOM，把尾巴补进
                # last_text（不单独 yield，尾部的 done 会把它带出去；daemon 的
                # _producer 会在 abort 下把 done 的增量转成 delta 再发 interrupted）。
                try:
                    final_data = p.evaluate(js_check_latest, {
                        "prev_users": list(prev_user_ids),
                        "prev_assts": list(prev_asst_ids),
                        "prev_count": prev_count,
                    })
                    final_text = (final_data or {}).get("text", "") or ""
                    if len(final_text) > len(last_text) and final_text.startswith(last_text):
                        last_text = final_text
                except Exception as _final_err:  # noqa: BLE001 -- best-effort 最终采样，任何失败都沿用流式文本
                    logger.debug(f"打断后最终 DOM 采样失败，沿用流式文本: {_final_err}")
                break
            self.process_queued_actions()
            # 流式期间执行线程被独占：每 2 秒在本线程内刷新一次真实 DOM 快照，
            # 让 /api/messages 锁定态返回网页真相（即便流检测漏掉了回复也能显示）
            if time.time() - last_dom_refresh > 2.0:
                last_dom_refresh = time.time()
                try:
                    self._last_eval_messages = self.get_messages(limit=50)
                    # 本轮看门狗：送达时是气泡，之后页面上却再也找不到这条用户消息（被页面撤回/回滚）且没有任何回复，
                    # 20 秒后以错误结束，不再被页面长期挂着的生成态（如等待接管的浏览器任务）拖住
                    if delivered_as_item and not last_text and self._last_eval_messages:
                        norm_p = normalize_user_text(prompt)
                        seen = any(
                            m.role == "user" and m.id not in prev_user_ids and normalize_user_text(m.text) == norm_p
                            for m in self._last_eval_messages
                        )
                        if not seen and time.time() - start_time > 20.0:
                            logger.warning(f"本轮用户消息已从页面消失且无回复，结束等待: {prompt[:30]}")
                            self._drop_pending_client_msg(client_msg_id)
                            self._active_prompt = None
                            self._active_client_msg_id = None
                            self._latest_stream_data = None
                            yield {"type": "error", "code": "turn_vanished", "message": "消息发出后从页面消失，且没有回复"}
                            return
                except Exception as _dom_err:
                    logger.debug(f"流式期间刷新 DOM 快照失败: {_dom_err}")
                # DOM 兜底完成判定：页面上本轮用户消息之后已有助手回复且稳定
                #   - 带选项按钮（等用户选择，页面可能一直挂着生成态）稳定 8s 即完成
                #   - 纯文本稳定 20s 且上一轮检测无生成态即完成
                dom_reply = self._dom_reply_after_prompt(prompt, client_msg_id, prev_user_ids)
                if dom_reply is not None:
                    sig = (dom_reply.text or "", tuple(dom_reply.buttons or []))
                    if sig != dom_reply_sig:
                        dom_reply_sig, dom_reply_since = sig, time.time()
                    stable = time.time() - dom_reply_since
                    if (sig[1] and stable >= 8.0) or (sig[0] and stable >= 20.0 and not last_is_generating):
                        logger.info(f"DOM 兜底判定回复完成：字数 {len(sig[0])}，按钮 {list(sig[1])}，稳定 {stable:.1f}s，生成态 {last_is_generating}")
                        if len(sig[0]) > len(last_text) and sig[0].startswith(last_text):
                            yield {"type": "delta", "text": sig[0][len(last_text):]}
                        last_text = sig[0]
                        buttons = list(sig[1])
                        images = dom_reply.images or images
                        files = dom_reply.files or files
                        break
            if time.time() - last_state_log > 30.0:
                last_state_log = time.time()
                logger.info(f"[流式状态] 已等待 {time.time() - start_time:.0f}s，已收字数 {len(last_text)}，生成态 {last_is_generating}")
            try:
                data = p.evaluate(js_check_latest, {
                    "prev_users": list(prev_user_ids),
                    "prev_assts": list(prev_asst_ids),
                    "prev_count": prev_count,
                })
                if eval_fail_streak:
                    logger.info(f"DOM 采样恢复正常（此前连续失败 {eval_fail_streak} 次）")
                    eval_fail_streak = 0
                if data:
                    self._latest_stream_data = {
                        "text": data.get("text", ""),
                        "buttons": data.get("buttons", []),
                        "images": data.get("images", []),
                        "files": data.get("files", []),
                    }
            except Exception as e:
                eval_fail_streak += 1
                err_lower = str(e).lower()
                is_fatal_closed = (
                    "target page, context or browser has been closed" in err_lower
                    or "browser has been closed" in err_lower
                    or "context has been closed" in err_lower
                )
                if eval_fail_streak == 1 or eval_fail_streak % 20 == 0:
                    logger.warning(f"DOM 采样异常（连续 {eval_fail_streak} 次）: {e}")

                # 若浏览器底层已被彻底关闭（如守护进程重启或崩溃），快速退出，避免无效重试 30 秒
                if is_fatal_closed and eval_fail_streak >= 5:
                    logger.error(f"浏览器或页面已关闭，终止本次流式接收: {e}")
                    yield {"type": "error", "message": f"页面连接中断（浏览器已关闭）: {e}"}
                    return

                # 采样持续失败时先尝试一次页面自愈（重新导航回聊天页）；仍持续失败则报错结束，
                # 避免页面已死/采样脚本持续抛错时无限空转、面板永远等不到结果
                if eval_fail_streak == 15 and not eval_recovered and not is_fatal_closed:
                    eval_recovered = True
                    try:
                        self.navigate_if_needed()
                        p = self.page
                    except Exception as nav_e:
                        logger.warning(f"DOM 采样自愈导航失败: {nav_e}")
                if eval_fail_streak >= 30:
                    logger.error(f"DOM 采样持续失败，终止本次流式接收: {e}")
                    yield {"type": "error", "message": f"页面采样持续失败，回复接收中断: {e}"}
                    return
                continue

            if not data:
                continue

            cur_text = data.get("text", "")
            buttons = data.get("buttons", [])
            cur_approval_q = data.get("approval_question", "")
            if cur_approval_q:
                approval_question = cur_approval_q
            images = data.get("images", [])
            files = data.get("files", [])
            is_generating = data.get("is_generating", False)
            last_is_generating = bool(is_generating)
            is_thinking = data.get("is_thinking", False)
            has_active_task = data.get("has_active_task", False)
            is_interim = data.get("is_interim", False)

            now_t = time.time()
            if data.get("has_delivery_error"):
                deliv_err = data.get("delivery_error") or "消息未确认送达"
                # 页面 DOM 提示（如网络抖动或确认延迟）：仅做记录，绝不提前中断流式接收，持续等待模型产出
                logger.debug(f"页面显示送达提示: {deliv_err}，持续监听模型输出...")
            # 实时检测页面是否出现人工审批交互卡片（Tailscale授权、隧道连接、站点权限等）
            # 审批文案定义见 dom.is_approval_button_text（v2 §2.2.4 / C13 唯一定义，
            # 与 daemon 点击验证共用；此前这里内联了一份略窄的正则）。
            has_approval_btn = any(is_approval_button_text(b) for b in buttons)
            if buttons and (approval_question or has_approval_btn):
                if buttons != last_approval_buttons:
                    last_approval_ping = now_t
                    last_approval_buttons = list(buttons)
                    logger.info(f"页面捕获到待审批交互卡片: {approval_question}，候选按钮: {buttons}")
                    yield {
                        "type": "approval_required",
                        "buttons": buttons,
                        "approval_question": approval_question,
                        "text": cur_text,
                    }

            self._latest_stream_data = {
                "text": cur_text,
                "buttons": buttons,
                "approval_question": approval_question,
                "images": images,
                "files": files,
                "timestamp": now_t,
            }

            is_active_phase = cur_text != last_text or is_generating or is_thinking or has_active_task or has_approval_btn
            if is_active_phase:
                last_progress_time = now_t

            # 活跃吐字/思考期间每 0.5s 捕获一次极速 CDP 帧；静止等待期每 1.0s 捕获一次，确保视口实时可见绝不冻结
            snap_interval = 0.5 if is_active_phase else 1.0
            if (now_t - self.last_screenshot_time) >= snap_interval:
                try:
                    self.capture_screenshot(quality=50)
                except Exception:
                    pass

            # 思考/检索或执行工具中：每隔 3.0s 发送一次 thinking 状态心跳，保持 SSE 链路活跃且通知前端
            if (is_thinking or is_generating or has_active_task or is_interim) and not has_approval_btn and (not cur_text or cur_text == last_text):
                if (now_t - last_thinking_ping) >= 3.0:
                    last_thinking_ping = now_t
                    logger.debug("[POLL] AI 正在执行工具/思考/检索中...")
                    yield {"type": "status", "status": "thinking", "message": "正在执行与思考..."}

            if len(cur_text) > len(last_text):
                delta = cur_text[len(last_text):]
                last_text = cur_text
                last_text_change_time = now_t
                current_poll_interval = 0.08  # 活跃吐字期：极速 80ms 丝滑打字机推流
                yield {"type": "delta", "text": delta}
            elif cur_text and cur_text != last_text:
                # DOM 文本微调/重排或修剪（文本长度未增加但内容有微调，如末尾空格被修剪）
                # 必须同步更新 last_text，避免进入分支死锁
                logger.debug(f"DOM 文本微调/重排: {len(last_text)} -> {len(cur_text)}")
                last_text = cur_text
                last_text_change_time = now_t
                current_poll_interval = 0.15
            elif cur_text and cur_text == last_text:
                # 文本静止期：根据是否在思考/执行工具自适应退避，降低 CPU 与 CDP 锁竞争
                if is_thinking or has_active_task or is_interim:
                    current_poll_interval = 0.8
                elif has_approval_btn:
                    current_poll_interval = 1.0
                else:
                    current_poll_interval = 0.25

                idle_sec = now_t - last_text_change_time
                # 多阶段稳健完成判定：
                # 1) 标准判定：无 Stop 按钮、无进行中工具、非过渡句、静止 >= MIN_STABLE_SEC(3.5s)
                # 2) 稳健兜底判定：无 Stop 按钮且无进行中工具，静止 >= 8.0s
                # 3) 绝对兜底判定：静止 >= 180.0s（绝不在外部工具执行中过早收尾）
                is_definitely_done = (
                    (not is_generating and not has_active_task and not is_interim and idle_sec >= MIN_STABLE_SEC)
                    or (not is_generating and not has_active_task and idle_sec >= 8.0)
                    or (idle_sec >= 180.0)
                )
                if is_definitely_done:
                    logger.info(f"流式接收完成，总字数: {len(cur_text)}, 图片: {len(images)}, 文件: {len(files)}, 静止: {idle_sec:.1f}s")
                    try:
                        self.capture_screenshot(quality=65)
                    except Exception:
                        pass
                    yield {
                        "type": "done",
                        "full_text": cur_text,
                        "buttons": buttons,
                        "approval_question": approval_question,
                        "images": images,
                        "files": files,
                    }
                    return
            elif not cur_text:
                if is_thinking or has_active_task or is_interim:
                    current_poll_interval = 0.8
                elif has_approval_btn:
                    current_poll_interval = 1.0
                else:
                    current_poll_interval = 0.25
                # 针对无纯文本但带组件卡片/图片的回复
                if buttons or images or files:
                    idle_sec = now_t - last_progress_time
                    if (not is_generating and not has_active_task and idle_sec >= MIN_STABLE_SEC) or (not is_generating and idle_sec >= 5.0) or (idle_sec >= 10.0):
                        logger.info(f"卡片/组件类回复接收完成，卡片数: {len(buttons)}, 图片: {len(images)}, 文件: {len(files)}")
                        yield {
                            "type": "done",
                            "full_text": "",
                            "buttons": buttons,
                            "approval_question": approval_question,
                            "images": images,
                            "files": files,
                        }
                        return
                else:
                    # 尚未采到任何文本与卡片：若超过 30s 且无生成态与无待决审批，尝试主动抽取最后一条消息退出
                    elapsed = now_t - start_time
                    if not is_generating and not has_approval_btn and elapsed > 30.0:
                        logger.warning("长时间未收到流式内容且无生成态，尝试拉取最后一条助手消息兜底完成")
                        recent = self._get_latest_assistant_message()
                        # N8：只认本轮新出现的回复；是发送前那条就当没回复，继续等到
                        # 40s 报空 done，绝不把上一轮的文本当成本轮的 done 发出去。
                        if recent and recent.text and not _is_stale_reply(recent, pre_asst, prev_asst_ids):
                            yield {
                                "type": "done",
                                "full_text": recent.text,
                                "buttons": recent.buttons,
                                "approval_question": approval_question,
                                "images": recent.images,
                                "files": recent.files,
                            }
                            return
                        if recent and recent.text:
                            logger.warning("兜底抽到的最新消息是发送前已有的旧回复，不采信，继续等待")
                        if elapsed > 40.0:
                            logger.warning(f"发信后 {elapsed:.1f}s 页面无回复生成，结束本次等待")
                            yield {"type": "done", "full_text": "", "buttons": [], "approval_question": "", "images": [], "files": []}
                            return

        # 循环结束（若外部显式设置了超时且已达到）：兜底提取最新回复并正常结束，坚决不抛超时错误
        if not last_text:
            try:
                recent_msgs = self.get_messages(limit=3)
                for m in reversed(recent_msgs):
                    # N8：只认本轮新出现的回复；发送前已有的旧回复一律跳过，
                    # 全是旧的就报空 done，绝不张冠李戴。
                    if m.role == "assistant" and m.text and not _is_stale_reply(m, pre_asst, prev_asst_ids):
                        last_text = m.text
                        buttons = buttons or m.buttons
                        images = images or m.images
                        files = files or m.files
                        break
            except Exception as _fetch_err:
                logger.debug(f"提取兜底最新消息异常: {_fetch_err}")

        logger.info(f"流式接收结束，已获取内容字数: {len(last_text)}")
        # 立即将刚完成的这轮对话安全同步进 _last_eval_messages 保温缓存，杜绝随后的 get_messages 出现空白或回退
        try:
            cached = getattr(self, "_last_eval_messages", None) or []
            new_msgs = list(cached)
            user_text = f"你：{prompt}"
            if client_msg_id:
                # 有 client_msg_id：以它为身份，同文本连发也不会撞 ID / 被去重吞掉
                already = any(m.role == "user" and m.client_msg_id == client_msg_id for m in new_msgs)
                u_id = f"u-{client_msg_id}"
            else:
                norm_p = normalize_user_text(prompt)
                already = any(m.role == "user" and normalize_user_text(m.text) == norm_p for m in new_msgs[-2:])
                u_id = "u-" + hashlib.sha256(f"user:{prompt}:{len(new_msgs)}".encode("utf-8")).hexdigest()[:16]
            if not already:
                new_msgs.append(Message(id=u_id, role="user", text=user_text, client_msg_id=client_msg_id))
            if last_text:
                # 去重：DOM 兜底完成时，回复已在缓存里（流式期间每 2s 的 DOM 刷新写进来的），
                # 再追加一条同文不同 id 的合成消息会造成 /api/messages 短暂重复，并让调用方
                # 的 last_msg_id 锚点在下次对账时丢失（合成 id 被真实 id 替换）。
                # 只比最后一条助手消息：DOM 文本等于或长于流式文本时 DOM 已赢，不追加；
                # 流式文本更长时（DOM 刷新滞后），追加补全。
                last_asst = next((m for m in reversed(new_msgs) if m.role == "assistant"), None)
                dom_text = (last_asst.text or "") if last_asst else ""
                if dom_text and (dom_text == last_text or dom_text.startswith(last_text)):
                    logger.debug("保温缓存已含等价或更全的助手回复，跳过合成追加")
                else:
                    asst_hash = hashlib.sha256(f"asst:{client_msg_id or prompt}:{len(new_msgs)}:{len(last_text)}".encode("utf-8")).hexdigest()[:16]
                    new_msgs.append(Message(
                        id=f"a-{asst_hash}",
                        role="assistant",
                        text=last_text,
                        buttons=buttons,
                        images=images,
                        files=files,
                    ))
            self._last_eval_messages = new_msgs
        except Exception as _sync_err:
            logger.debug(f"更新保温缓存失败: {_sync_err}")

        self._active_prompt = None
        self._active_client_msg_id = None
        self._latest_stream_data = None
        # 超时兜底退出（非正常完成判定）：明确标记截断，调用方不得把 full_text 当完整回复。
        # 注意：打断 break 也会走到这里，但 daemon 的 _producer 会吞掉这次 done 并改发
        # interrupted，所以 truncated 只会在真正的超时路径上到达客户端。
        timed_out = (time.time() - start_time) >= MAX_SAFETY_TIMEOUT
        done_ev = {
            "type": "done",
            "full_text": last_text or "",
            "buttons": buttons,
            "approval_question": approval_question,
            "images": images,
            "files": files,
        }
        if timed_out:
            done_ev["truncated"] = True
        yield done_ev

    # -------------------------------------------------------------------------
    # 媒体与附件下载（基于页面上下文，天然支持 Blob 与 Session Cookie）
    # -------------------------------------------------------------------------
    def download_media(self, url: str, save_path: str) -> str:
        """在浏览器当前会话上下文内下载文件或图片（自动携带 Session Cookie、Origin 并支持 blob: URL）"""
        p = self.page
        abs_path = os.path.abspath(save_path)
        os.makedirs(os.path.dirname(abs_path), exist_ok=True)

        js_fetch_base64 = r"""async (url) => {
            const resp = await fetch(url, { credentials: 'include' });
            if (!resp.ok) {
                throw new Error(`Fetch failed with status ${resp.status}`);
            }
            const blob = await resp.blob();
            return new Promise((resolve, reject) => {
                const reader = new FileReader();
                reader.onloadend = () => resolve(reader.result);
                reader.onerror = reject;
                reader.readAsDataURL(blob);
            });
        }"""
        try:
            data_url = p.evaluate(js_fetch_base64, url)
            if data_url and "," in data_url:
                import base64
                b64_content = data_url.split(",", 1)[1]
                content_bytes = base64.b64decode(b64_content)
                with open(abs_path, "wb") as f:
                    f.write(content_bytes)
                logger.info(f"Downloaded media to {abs_path} ({len(content_bytes)} bytes)")
                return abs_path
            else:
                raise ValueError("Invalid Data URL returned from in-page fetch")
        except Exception as e:
            logger.warning(f"In-page fetch download failed ({e}), falling back to context request")
            resp = p.context.request.get(url)
            if resp.ok:
                with open(abs_path, "wb") as f:
                    f.write(resp.body())
                return abs_path
            raise RuntimeError(f"Failed to download media from {url}: status {resp.status}")

    def download_message_attachments(
        self,
        message: Message,
        output_dir: Optional[str] = None,
    ) -> Message:
        """批量下载某条消息中的所有图片与文件附件至本地，并在 message 结构中填充 local_path"""
        if not output_dir:
            base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            safe_id = "".join(c for c in message.id if c.isalnum() or c in "-_") or f"msg_{int(time.time())}"
            output_dir = os.path.join(base_dir, "downloads", safe_id)
        os.makedirs(output_dir, exist_ok=True)

        # 下载图片
        for idx, img in enumerate(message.images):
            src = img.get("src")
            if not src:
                continue
            ext = "png"
            if ".jpg" in src or ".jpeg" in src:
                ext = "jpg"
            elif ".webp" in src:
                ext = "webp"
            filename = f"image_{idx + 1}.{ext}"
            save_path = os.path.join(output_dir, filename)
            try:
                saved = self.download_media(src, save_path)
                img["local_path"] = saved
            except Exception as e:
                logger.error(f"Failed to download image {src}: {e}")

        # 下载文件
        for idx, f in enumerate(message.files):
            url = f.get("url")
            if not url:
                continue
            raw_name = f.get("name") or f"file_{idx + 1}"
            clean_name = "".join(c for c in raw_name if c.isalnum() or c in "._- ") or f"file_{idx + 1}"
            save_path = os.path.join(output_dir, clean_name)
            try:
                saved = self.download_media(url, save_path)
                f["local_path"] = saved
            except Exception as e:
                logger.error(f"Failed to download file {url}: {e}")

        return message

    # -------------------------------------------------------------------------
    # 右侧状态栏 / 监控
    # -------------------------------------------------------------------------
    def get_sidebar_status(self, wait_sec: float = 3.0) -> Optional[SidebarStatus]:
        """获取右侧状态栏（机器连接状态、定时任务、最近活动流）"""
        self.navigate_if_needed()
        p = self.page

        data = p.evaluate(JS_EXTRACT_SIDEBAR)
        if not data or len(data.get("lines", [])) <= 2:
            p.wait_for_timeout(int(wait_sec * 1000))
            data = p.evaluate(JS_EXTRACT_SIDEBAR)

        return parse_sidebar_data(data)

    # -------------------------------------------------------------------------
    # 权限卡片与交互决策
    # -------------------------------------------------------------------------
    def get_pending_permissions(self) -> List[PermissionCard]:
        """扫描页面中出现的待人工确认权限卡片或交互按钮选项"""
        msgs = self.get_messages(limit=5)
        cards = []
        for m in msgs:
            if m.buttons:
                cards.append(
                    PermissionCard(
                        id=m.id,
                        title=f"Message Action: {m.role}",
                        description=m.text[:150],
                        options=m.buttons,
                    )
                )

        p = self.page
        page_text = p.inner_text("body")
        for kw in ["Allow", "Approve", "Permission", "允许", "批准"]:
            if kw in page_text:
                btn_matches = p.locator(f"button:has-text('{kw}')").all()
                options = [b.inner_text().strip() for b in btn_matches if b.inner_text().strip()]
                if options:
                    cards.append(
                        PermissionCard(
                            id="system-permission",
                            title=f"System Permission Alert ({kw})",
                            description="Page contains security/permission dialog",
                            options=options,
                        )
                    )
                break
        return cards

    def click_action(self, button_text: str, client_msg_id: Optional[str] = None) -> bool:
        """点击某个特定的交互选项按钮（使用拟人高斯点击，支持中英文模糊与精确匹配）"""
        if self.is_locked:
            raise RuntimeError(f"浏览器会话已被安全熔断器锁定，拒绝点击操作: {self.lock_reason}")

        self.navigate_if_needed()
        p = self.page
        btn_text = (button_text or "").strip()
        if not btn_text:
            return False

        # 定位策略（按精确度递减）。三条都不把按钮文字拼进选择器字符串——
        # 旧写法 button:has-text('<原文>') 遇到文字带单引号会把选择器打坏、直接找不到按钮。
        # 1. role + 无障碍名称完全相等
        locator = p.get_by_role("button", name=btn_text, exact=True)
        if locator.count() == 0:
            # 2. 可见文本锚定正则（re.escape 转义，引号等特殊字符安全）
            try:
                pattern = re.compile(r"^\s*" + re.escape(btn_text) + r"\s*$")
                locator = p.locator("button").filter(has_text=pattern)
            except Exception:
                locator = p.locator("button", has_text=btn_text)
        if locator.count() == 0:
            # 3. 子串包含兜底（locator 的 has_text 参数由 Playwright 内部转义，同样防引号打坏）
            locator = p.locator("button", has_text=btn_text)

        if locator.count() > 0:
            # 页面上可能还留着同名旧按钮（上一轮的选项）：点最后一个，即最新一条回复里的
            BiometricMotor.human_click(locator.last, pre_delay_ms=100)
            BiometricMotor.post_action_relax_and_dwell(p, min_sec=0.3, max_sec=0.7)
            p.wait_for_timeout(800)
            # 按钮点击不伪造用户气泡（页面是否渲染由真实 DOM 决定）；仅登记 client_msg_id 以便页面若渲染了可绑定
            self.register_pending_client_msg(client_msg_id, btn_text)
            logger.info(f"Clicked action button: {btn_text}")
            return True
        logger.warning(f"Action button not found: {btn_text}")
        return False

    # -------------------------------------------------------------------------
    # 屏幕截图
    # -------------------------------------------------------------------------
    def screenshot(self, path: Optional[str] = None, full_page: bool = False) -> str:
        """截取当前页面状态截图（只读观察）"""
        p = self.page

        if not path:
            base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            shots_dir = os.path.join(base_dir, "screenshots")
            os.makedirs(shots_dir, exist_ok=True)
            timestamp = time.strftime("%Y%m%d_%H%M%S")
            path = os.path.join(shots_dir, f"shot_{timestamp}.png")

        abs_path = os.path.abspath(path)
        os.makedirs(os.path.dirname(abs_path), exist_ok=True)
        p.screenshot(path=abs_path, full_page=full_page)
        logger.info(f"Screenshot saved to: {abs_path}")
        return abs_path


# 向后兼容别名
MeseeClient = WebClient
