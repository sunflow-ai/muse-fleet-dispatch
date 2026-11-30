# -*- coding: utf-8 -*-
"""Prewarm app-mount verification v2 (prewarm-mount rework).

2026-11-17 incident: after a controller daemon restart, agent-alpha/agent-beta browsers
were stuck on a skeleton screen (bodyLen=7, 0 messages) while the composer
shell had already rendered, so the old "composer exists" warmup check passed
and the dead pages stayed silent until E2E first-token timed out at 120s.
A single location.reload() recovered them (bodyLen 11783).

v1 (11:57) hooked verification at the end of every navigate_if_needed() with
no cooldown and a 2500ms re-sample: it stormed production (26 warnings +
25 errors in 5 minutes, accelerating, pages never mounted) and was rolled
back at 12:01.

v2 (this file): verification runs ONCE per client, at the end of start()
(prewarm only); waits a grace period for the app to mount (load event +
polling) before judging; skips judgment on bodyLen==0 (navigating);
reloads at most once and only on a concrete stuck-skeleton observation;
fail-open everywhere.
"""
import logging
import os
import sys
import time
from unittest.mock import MagicMock

import pytest

CUR_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CUR_DIR not in sys.path:
    sys.path.insert(0, CUR_DIR)

from web_client.client import WebClient  # noqa: E402
import web_client.client as wc  # noqa: E402
from web_client.dom import JS_HARK_TAGGER  # noqa: E402

# getattr fallbacks keep the tests runnable (and failing) on pre-change code:
# the constant tests fail on value, the pure tests fail calling None, and the
# behaviour tests fail on the missing verify_prewarm_mount method.
MOUNT_MIN_BODY_LEN = getattr(wc, "MOUNT_MIN_BODY_LEN", None)
MOUNT_GRACE_SEC = getattr(wc, "MOUNT_GRACE_SEC", None)
MOUNT_POLL_SEC = getattr(wc, "MOUNT_POLL_SEC", None)
MOUNT_MAX_RELOADS = getattr(wc, "MOUNT_MAX_RELOADS", None)
MOUNT_LOAD_WAIT_MAX_SEC = getattr(wc, "MOUNT_LOAD_WAIT_MAX_SEC", None)
is_app_mounted = getattr(wc, "is_app_mounted", None)
JS_MOUNT_PROBE = getattr(wc, "JS_MOUNT_PROBE", object())

STUCK = {"bodyLen": 7, "msgCount": 0}
ZERO = {"bodyLen": 0, "msgCount": 0}
HEALTHY = {"bodyLen": 6259, "msgCount": 40}


class FakePage:
    """Minimal Playwright page stand-in for verify_prewarm_mount."""

    def __init__(self, url="https://muse.ai/", probes=None, probe_fn=None,
                 probe_error=False, load_mode="instant", closed=False,
                 crash_markers=None):
        self.url = url
        self.probes = probes
        self.probe_fn = probe_fn
        self.probe_error = probe_error
        self.load_mode = load_mode
        self.closed = closed
        # crash_markers：locator 选择器里出现这些子串即视为元素存在
        # （P2-2 崩溃屏测试用，如 {"应用程序错误"} / {"重新加载"}）。
        self.crash_markers = crash_markers or set()
        self._probe_idx = 0
        self.reload_calls = 0
        self.probe_calls = 0
        self.load_calls = []
        self.reload_raises = False

    def is_closed(self):
        return self.closed

    def evaluate(self, js):
        if js == JS_MOUNT_PROBE:
            self.probe_calls += 1
            if self.probe_error:
                raise RuntimeError("eval boom")
            if self.probe_fn is not None:
                return self.probe_fn(self)
            if isinstance(self.probes, list):
                i = min(self._probe_idx, len(self.probes) - 1)
                self._probe_idx += 1
                return self.probes[i]
            return HEALTHY
        return None

    def wait_for_load_state(self, state, timeout=None):
        self.load_calls.append((state, timeout))
        if self.load_mode == "timeout":
            raise TimeoutError("load never fired")
        if self.load_mode == "blocking":
            # load 从不触发：等满请求的 timeout 再超时（真实时序，P2-1 用）。
            time.sleep((timeout or 0) / 1000.0)
            raise TimeoutError("load never fired")

    def locator(self, sel):
        m = MagicMock()
        if any(marker in sel for marker in self.crash_markers):
            m.count.return_value = 1
        elif "textarea" in sel:
            m.count.return_value = 1  # input present: skip the rest
        else:
            m.count.return_value = 0
        return m

    def reload(self, **kwargs):
        self.reload_calls += 1
        if self.reload_raises:
            raise RuntimeError("reload boom")

    def wait_for_timeout(self, ms):
        pass

    def goto(self, *a, **k):
        pass


@pytest.fixture
def tiny_grace(monkeypatch):
    """Shrink the grace/poll windows so behaviour tests run in ~0.1s."""
    monkeypatch.setattr(wc, "MOUNT_GRACE_SEC", 0.06)
    monkeypatch.setattr(wc, "MOUNT_POLL_SEC", 0.01)


def make_client(url="https://muse.ai/", **page_kwargs):
    c = WebClient(cookies_file="fake.txt")
    c.web_url = "https://muse.ai/"
    sess = MagicMock()
    page = FakePage(url=url, **page_kwargs)
    sess.page = page
    c.session = sess
    return c, page


def test_mount_constants():
    assert MOUNT_MIN_BODY_LEN == 100
    assert MOUNT_GRACE_SEC == 90.0
    assert MOUNT_POLL_SEC == 5.0
    assert MOUNT_MAX_RELOADS == 1


def test_is_app_mounted_skeleton_state():
    assert callable(is_app_mounted)
    # 2026-11-17 measured skeleton: bodyLen=7, 0 messages.
    assert is_app_mounted(7, 0) is False
    assert is_app_mounted(0, 0) is False


def test_is_app_mounted_healthy_pages():
    # Measured healthy baselines (2026-11-17): agent-alpha 6259/40,
    # agent-beta 5947/40, hark 5188/14.
    assert is_app_mounted(6259, 40) is True
    assert is_app_mounted(5947, 40) is True
    assert is_app_mounted(5188, 14) is True
    assert is_app_mounted(11783, 40) is True


def test_is_app_mounted_body_only_and_boundary():
    # Empty-session healthy page: UI chrome text alone clears the bar.
    assert is_app_mounted(500, 0) is True
    assert is_app_mounted(100, 0) is True
    assert is_app_mounted(99, 0) is False
    assert is_app_mounted(None, 0) is False


def test_is_app_mounted_messages_only():
    # Any rendered message proves the app mounted, whatever the body says.
    assert is_app_mounted(0, 1) is True
    assert is_app_mounted(7, 1) is True


def test_healthy_page_no_reload(tiny_grace):
    c, page = make_client()
    assert c.verify_prewarm_mount() is True
    assert page.reload_calls == 0
    # Load event is awaited before judging.
    assert len(page.load_calls) == 1
    assert page.load_calls[0][0] == "load"
    assert 1 <= page.load_calls[0][1] <= 60


def test_hark_healthy_page_no_reload(tiny_grace):
    c, page = make_client(url="https://hark.com/chat",
                          probes=[{"bodyLen": 5188, "msgCount": 14}])
    c.web_url = "https://hark.com/"
    assert c.verify_prewarm_mount() is True
    assert page.reload_calls == 0


def test_load_timeout_is_not_stuck(tiny_grace):
    # Load event never fires, but sampling still finds the app mounted:
    # a load timeout must not by itself trigger a reload.
    c, page = make_client(probes=[STUCK, HEALTHY], load_mode="timeout")
    assert c.verify_prewarm_mount() is True
    assert page.reload_calls == 0
    assert len(page.load_calls) == 1


def test_grace_poll_recovers_without_reload(tiny_grace):
    # Slow mount (stuck samples, then healthy inside the grace window):
    # patience, not a reload, fixes it.
    c, page = make_client(probes=[STUCK, STUCK, HEALTHY])
    assert c.verify_prewarm_mount() is True
    assert page.reload_calls == 0
    assert page.probe_calls == 3


def test_bodylen_zero_skipped_then_mounted(tiny_grace):
    # bodyLen==0 means "still navigating": skip the judgment, keep waiting.
    c, page = make_client(probes=[ZERO, ZERO, HEALTHY])
    assert c.verify_prewarm_mount() is True
    assert page.reload_calls == 0


def test_bodylen_zero_all_through_grace_no_reload(tiny_grace):
    # Never a non-zero sample in the whole grace window: no concrete
    # stuck-skeleton observation, so no reload (fail-open).
    c, page = make_client(probes=[ZERO])
    assert c.verify_prewarm_mount() is True
    assert page.reload_calls == 0


def test_skeleton_persists_one_reload_and_error(tiny_grace, caplog):
    c, page = make_client(probes=[STUCK])
    with caplog.at_level(logging.ERROR, logger="web_client"):
        assert c.verify_prewarm_mount() is False
    # Exactly one reload in the whole client lifetime: no storm possible.
    assert page.reload_calls == 1
    errs = [r.message for r in caplog.records
            if r.levelname == "ERROR" and "挂载失败" in r.message]
    assert len(errs) == 1
    assert "[fake]" in errs[0]
    assert "bodyLen=7" in errs[0]
    assert "messages=0" in errs[0]


def test_skeleton_reload_recovers(tiny_grace, caplog):
    # Stuck until the reload, healthy right after: the 2026-11-17 10:27 case.
    def _probe_fn(p):
        return HEALTHY if p.reload_calls >= 1 else STUCK

    c, page = make_client(probe_fn=_probe_fn)
    with caplog.at_level(logging.INFO, logger="web_client"):
        assert c.verify_prewarm_mount() is True
    assert page.reload_calls == 1
    healed = [r.message for r in caplog.records
              if "挂载自愈成功" in r.message]
    assert len(healed) == 1
    assert "bodyLen=6259" in healed[0]
    assert "messages=40" in healed[0]


def test_verify_runs_only_once(tiny_grace):
    # Second call returns the cached result: no re-probe, no second reload.
    c, page = make_client(probes=[STUCK])
    assert c.verify_prewarm_mount() is False
    probes_after_first = page.probe_calls
    assert page.reload_calls == 1
    assert c.verify_prewarm_mount() is False
    assert page.reload_calls == 1
    assert page.probe_calls == probes_after_first
    assert len(page.load_calls) == 2  # phase A + phase C of the first run


def test_verify_runs_only_once_healthy(tiny_grace):
    c, page = make_client()
    assert c.verify_prewarm_mount() is True
    probes_after_first = page.probe_calls
    assert c.verify_prewarm_mount() is True
    assert page.probe_calls == probes_after_first
    assert page.reload_calls == 0


def test_navigate_if_needed_does_not_verify(tiny_grace):
    # v1's storm came from verifying inside navigate_if_needed(): the v2
    # rule is prewarm-only, so a stuck page here must NOT be probed or
    # reloaded by the mount check.
    c, page = make_client(probes=[STUCK])
    c.navigate_if_needed()
    assert page.probe_calls == 0
    assert page.reload_calls == 0


def test_start_calls_verify_once(monkeypatch):
    c = WebClient(cookies_file="fake.txt")
    sess = MagicMock()
    page = MagicMock()
    page.url = "https://muse.ai/"
    sess.page = page
    sess.start.return_value = page
    c.session = sess
    calls = []
    monkeypatch.setattr(
        WebClient, "verify_prewarm_mount",
        lambda self: calls.append(1) or True)
    c.start()
    assert len(calls) == 1


def test_probe_failure_fail_open_no_reload(tiny_grace):
    c, page = make_client(probe_error=True)
    assert c.verify_prewarm_mount() is True  # must not raise
    assert page.reload_calls == 0


def test_reload_failure_still_single_attempt(tiny_grace, caplog):
    # Reload itself throws: still exactly one attempt, error logged, no crash.
    c, page = make_client(probes=[STUCK])
    page.reload_raises = True
    with caplog.at_level(logging.ERROR, logger="web_client"):
        assert c.verify_prewarm_mount() is False
    assert page.reload_calls == 1
    errs = [r.message for r in caplog.records
            if r.levelname == "ERROR" and "挂载失败" in r.message]
    assert len(errs) == 1


def test_wrong_domain_skips_verification(tiny_grace):
    # Restored tab is not on the app domain: skip, don't reload a foreign page.
    c, page = make_client(url="https://example.com/")
    assert c.verify_prewarm_mount() is True
    assert page.probe_calls == 0
    assert page.reload_calls == 0
    assert page.load_calls == []


def test_closed_page_skips_verification(tiny_grace):
    c, page = make_client(closed=True)
    assert c.verify_prewarm_mount() is True
    assert page.probe_calls == 0
    assert page.reload_calls == 0


def test_verify_exception_fail_open(monkeypatch, tiny_grace, caplog):
    # The wrapper must swallow any inner failure: startup never breaks.
    c, page = make_client()

    def _boom(self):
        raise RuntimeError("inner boom")

    monkeypatch.setattr(WebClient, "_verify_prewarm_mount_inner", _boom)
    with caplog.at_level(logging.WARNING, logger="web_client"):
        assert c.verify_prewarm_mount() is True
    assert page.reload_calls == 0


def test_reload_cap_guard(tiny_grace, caplog):
    # Defense in depth: with the reload budget already spent, the inner
    # check refuses to reload again even when called directly.
    c, page = make_client(probes=[STUCK])
    c._mount_reloads = 1
    with caplog.at_level(logging.ERROR, logger="web_client"):
        assert c._verify_prewarm_mount_inner() is False
    assert page.reload_calls == 0
    errs = [r.message for r in caplog.records
            if r.levelname == "ERROR" and "已达 reload 上限" in r.message]
    assert len(errs) == 1


# ---------------------------------------------------------------------------
# P1-1：失败标记（_mount_failed_at）——失败不再静默
# ---------------------------------------------------------------------------

def test_mount_failure_marks_failed_at(tiny_grace):
    # definitive 失败时 _mount_ok=False 且 _mount_failed_at 置时间戳；
    # 二次调用返回缓存结果，时间戳不变。
    c, page = make_client(probes=[STUCK])
    t0 = time.time()
    assert c.verify_prewarm_mount() is False
    assert c._mount_ok is False
    assert c._mount_failed_at is not None
    assert t0 <= c._mount_failed_at <= time.time()
    failed_at = c._mount_failed_at
    assert c.verify_prewarm_mount() is False
    assert c._mount_failed_at == failed_at


def test_mount_failure_marks_failed_at_reload_error(tiny_grace):
    # reload 本身抛错也是 definitive 失败：同样打标记。
    c, page = make_client(probes=[STUCK])
    page.reload_raises = True
    assert c.verify_prewarm_mount() is False
    assert c._mount_ok is False
    assert c._mount_failed_at is not None


def test_mount_failure_marks_failed_at_cap_guard(tiny_grace):
    # reload 预算已用完时直接走上限守卫：同样打标记。
    c, page = make_client(probes=[STUCK])
    c._mount_reloads = 1
    assert c._verify_prewarm_mount_inner() is False
    assert c._mount_ok is False
    assert c._mount_failed_at is not None


def test_mount_success_failed_at_none(tiny_grace):
    c, page = make_client()
    assert c.verify_prewarm_mount() is True
    assert c._mount_ok is True
    assert c._mount_failed_at is None


def test_verify_exception_clears_failed_at(monkeypatch, tiny_grace):
    # 外层 fail-open：内层异常时不留失败标记。
    c, page = make_client()
    c._mount_failed_at = 1234567.0

    def _boom(self):
        raise RuntimeError("inner boom")

    monkeypatch.setattr(WebClient, "_verify_prewarm_mount_inner", _boom)
    assert c.verify_prewarm_mount() is True
    assert c._mount_ok is True
    assert c._mount_failed_at is None


def test_fresh_client_mount_state_unchecked():
    # recycle 刷新契约：新 client 对象 _mount_checked 为 False（重跑验证），
    # _mount_ok 默认 True、_mount_failed_at 为 None——recycle 后验证自然重跑，
    # 无需显式重置。
    c = WebClient(cookies_file="fake.txt")
    assert c._mount_checked is False
    assert c._mount_ok is True
    assert c._mount_failed_at is None


# ---------------------------------------------------------------------------
# P2-1：load 等待上限（MOUNT_LOAD_WAIT_MAX_SEC）
# ---------------------------------------------------------------------------

def test_load_wait_cap_constant():
    assert MOUNT_LOAD_WAIT_MAX_SEC == 30.0


def test_load_wait_capped_at_30s():
    # 宽限期 90 秒时，load 等待的 timeout 必须被 cap 到 30 秒，而不是 90 秒。
    c, page = make_client(probes=[HEALTHY], load_mode="timeout")
    assert c._wait_for_mount_until(time.time() + 90.0) is True
    assert len(page.load_calls) == 1
    assert page.load_calls[0][1] == 30000


def test_load_wait_cap_lets_polling_start_early(monkeypatch):
    # load 从不触发（等满 timeout 才超时）+ 页面在第 3 次采样时挂载：
    # 有 cap 时采样 0.05 秒后就开始，挂载被及时发现；无 cap 时整个
    # 0.3 秒宽限期都耗在 load 等待里，判定只能等宽限期末尾。
    monkeypatch.setattr(wc, "MOUNT_GRACE_SEC", 0.3)
    monkeypatch.setattr(wc, "MOUNT_POLL_SEC", 0.01)
    monkeypatch.setattr(wc, "MOUNT_LOAD_WAIT_MAX_SEC", 0.05)

    def _probe_fn(p):
        return HEALTHY if p.probe_calls >= 3 else STUCK

    c, page = make_client(probe_fn=_probe_fn, load_mode="blocking")
    t0 = time.time()
    assert c.verify_prewarm_mount() is True
    assert time.time() - t0 < 0.3
    assert page.reload_calls == 0


# ---------------------------------------------------------------------------
# P2-2：崩溃自愈检测认中文崩溃屏
# ---------------------------------------------------------------------------

def test_crash_self_heal_chinese_text(tiny_grace):
    # 中文崩溃屏「应用程序错误」触发自愈刷新（2026-11-17 实测样本）。
    c, page = make_client(crash_markers={"应用程序错误"})
    c.navigate_if_needed()
    assert page.reload_calls == 1
    assert page.probe_calls == 0  # 崩溃自愈不走挂载验证


def test_crash_self_heal_chinese_button(tiny_grace):
    # 中文「重新加载」按钮触发自愈刷新。
    c, page = make_client(crash_markers={"重新加载"})
    c.navigate_if_needed()
    assert page.reload_calls == 1


def test_crash_self_heal_english_still_works(tiny_grace):
    # 英文崩溃屏与 Try again 按钮仍触发自愈（回归 pin）。
    c, page = make_client(crash_markers={"Application Error"})
    c.navigate_if_needed()
    assert page.reload_calls == 1
    c2, page2 = make_client(crash_markers={"Try again"})
    c2.navigate_if_needed()
    assert page2.reload_calls == 1
