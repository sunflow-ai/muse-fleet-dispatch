# -*- coding: utf-8 -*-
"""Hark reconnect self-heal backoff (fixround-b): after N consecutive
ineffective reloads the self-heal suspends (one warning, no more reloads);
the banner clearing resets the counter and the suspension.

2026-11-17 storm: 59 reloads in 50 minutes, none effective. The reload loop
itself became the problem; messaging (REST/polling) is unaffected.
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
from web_client.dom import JS_HARK_RECONNECTING  # noqa: E402

# getattr fallback keeps the behaviour tests meaningful on pre-change code
# (where the constant does not exist): they then fail on reload counts,
# which is the precise reverse-verification signal.
MAX_RELOADS = getattr(wc, "HARK_RECONNECT_MAX_RELOADS", 3)


class FakePage:
    """Minimal Playwright page stand-in for navigate_if_needed."""

    def __init__(self, url="https://hark.com/chat", stuck=True):
        self.url = url
        self.stuck = stuck
        self.reload_calls = 0

    def evaluate(self, js):
        if js == JS_HARK_RECONNECTING:
            return self.stuck
        return None

    def locator(self, sel):
        m = MagicMock()
        if "textarea" in sel:
            m.count.return_value = 1  # input present: skip the rest
        else:
            m.count.return_value = 0
        return m

    def reload(self, **kwargs):
        self.reload_calls += 1

    def wait_for_timeout(self, ms):
        pass

    def goto(self, *a, **k):
        pass


def make_client(stuck=True):
    c = WebClient(cookies_file="fake.txt")
    sess = MagicMock()
    page = FakePage(stuck=stuck)
    sess.page = page
    c.session = sess
    return c, page


def _age_timer(c, secs=31):
    c._hark_reconnect_since = time.time() - secs


def test_max_reloads_constant_is_three():
    assert wc.HARK_RECONNECT_MAX_RELOADS == 3


def test_first_stuck_sighting_only_arms_timer():
    # Behaviour pin (passes on old code too): first sighting arms the
    # 30s timer, it does not reload.
    c, page = make_client(stuck=True)
    assert getattr(c, "_hark_reconnect_since", None) is None
    c.navigate_if_needed()
    assert getattr(c, "_hark_reconnect_since", None) is not None
    assert page.reload_calls == 0


def test_three_ineffective_reloads_then_suspend(caplog):
    c, page = make_client(stuck=True)
    with caplog.at_level(logging.WARNING, logger="web_client"):
        for _ in range(MAX_RELOADS):
            _age_timer(c)
            c.navigate_if_needed()
    assert page.reload_calls == MAX_RELOADS
    # 4th and 5th triggers: suspended, no more reloads, exactly one warning.
    with caplog.at_level(logging.WARNING, logger="web_client"):
        _age_timer(c)
        c.navigate_if_needed()
        _age_timer(c)
        c.navigate_if_needed()
    assert page.reload_calls == MAX_RELOADS
    susp = [r.message for r in caplog.records
            if "self-heal suspended" in r.message]
    assert len(susp) == 1
    assert "3 ineffective reloads" in susp[0]
    assert getattr(c, "_hark_reconnect_suspended", False) is True


def test_banner_clear_resets_counter_and_suspension():
    c, page = make_client(stuck=True)
    for _ in range(MAX_RELOADS + 1):
        _age_timer(c)
        c.navigate_if_needed()
    assert page.reload_calls == MAX_RELOADS
    assert getattr(c, "_hark_reconnect_suspended", False) is True
    # Banner clears: counter + suspension reset.
    page.stuck = False
    c.navigate_if_needed()
    assert getattr(c, "_hark_reconnect_reloads", None) == 0
    assert getattr(c, "_hark_reconnect_suspended", None) is False
    assert getattr(c, "_hark_reconnect_since", None) is None
    # A new stuck episode gets a fresh reload budget.
    page.stuck = True
    c.navigate_if_needed()  # arms timer
    _age_timer(c)
    c.navigate_if_needed()
    assert page.reload_calls == MAX_RELOADS + 1


def test_reload_that_clears_banner_does_not_count():
    c, page = make_client(stuck=True)
    _age_timer(c)
    c.navigate_if_needed()
    assert page.reload_calls == 1
    assert getattr(c, "_hark_reconnect_reloads", None) == 1
    page.stuck = False
    c.navigate_if_needed()
    assert getattr(c, "_hark_reconnect_reloads", None) == 0
