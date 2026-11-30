# -*- coding: utf-8 -*-
"""Tests for dispatch/server/instabox_fleet.py (fleet status endpoint).

Pure-function tests on fixture scheduler state; daemon calls are injected
fakes — no network, no real state file, no /api/accounts anywhere.
"""
import json
import os
import time
from datetime import datetime, timedelta, timezone

from dispatch.server import instabox_fleet as F

NOW = datetime(2026, 11, 16, 15, 40, 0, tzinfo=timezone.utc)  # 23:40 CST


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000000+00:00")


def _fake_fetch(accounts):
    return {a: {"id": a, "ok": True, "logged_in": True, "busy": False}
            for a in accounts}


def _running_entry(started, max_run):
    return {"last_seen": {"at": _iso(NOW), "state": "running",
                          "runStartedAt": _iso(started),
                          "maxRunMinutes": max_run, "cooldownUntil": None},
            "last_decision": "wait"}


def test_running_box_math():
    started = NOW - timedelta(minutes=60)
    v = F.box_view("edge-box-2", ["hark"], _running_entry(started, 120), NOW, _fake_fetch(["hark"]))
    assert v["state"] == "running"
    assert v["state_label"] == "运行中"
    assert v["max_run_min"] == 120
    assert v["remaining_sec"] == 3600
    assert v["elapsed_sec"] == 3600
    assert v["progress"] == 0.5
    assert v["run_started_at"] == "11-16 22:40"
    assert v["deadline"] == "11-17 00:40"
    assert v["accounts"] == [{"id": "hark", "ok": True, "logged_in": True, "busy": False}]


def test_cooling_box():
    entry = {"last_seen": {"at": _iso(NOW), "state": "suspended",
                           "runStartedAt": None, "maxRunMinutes": 480,
                           "cooldownUntil": _iso(NOW + timedelta(minutes=32))},
             "last_decision": "cooling"}
    v = F.box_view("edge-box-1", ["agent-gamma"], entry, NOW, _fake_fetch(["agent-gamma"]))
    assert v["state"] == "cooling"
    assert v["state_label"] == "冷却中"
    assert v["cooldown_until"] == "11-17 00:12"
    assert v["cooldown_remaining_sec"] == 32 * 60
    assert v["progress"] is None
    assert v["deadline"] is None


def test_stale_cooldown_until_does_not_mean_cooling():
    # edge-box-3 实测：running 盒子挂着 10-29 的过期 cooldownUntil，必须仍判运行中。
    entry = _running_entry(NOW - timedelta(minutes=30), 240)
    entry["last_seen"]["cooldownUntil"] = "2026-10-29T00:36:04.031537Z"
    v = F.box_view("edge-box-3", [], entry, NOW, {})
    assert v["state"] == "running"
    assert v["cooldown_until"] is None


def test_paused_box():
    entry = {"last_seen": {"at": _iso(NOW), "state": "suspended",
                           "runStartedAt": None, "maxRunMinutes": 120,
                           "cooldownUntil": None},
             "last_decision": "wait"}
    v = F.box_view("edge-box-2", ["hark"], entry, NOW, _fake_fetch(["hark"]))
    assert v["state"] == "paused"
    assert v["state_label"] == "已暂停"


def test_missing_entry_is_unknown():
    v = F.box_view("edge-box-4", [], None, NOW, {})
    assert v["state"] == "unknown"
    assert v["accounts"] == []


def test_sort_cooling_first_then_running_by_remaining():
    boxes = [
        F.box_view("edge-box-3", [], _running_entry(NOW - timedelta(minutes=10), 240), NOW, {}),
        F.box_view("edge-box-1", [], {"last_seen": {"at": _iso(NOW), "state": "suspended",
                                                        "runStartedAt": None, "maxRunMinutes": 480,
                                                        "cooldownUntil": _iso(NOW + timedelta(minutes=5))},
                                          "last_decision": "cooling"}, NOW, {}),
        F.box_view("edge-box-2", [], _running_entry(NOW - timedelta(minutes=110), 120), NOW, {}),
        F.box_view("edge-box-4", [], None, NOW, {}),
    ]
    ordered = sorted(boxes, key=F._sort_key)
    assert [b["id"] for b in ordered] == ["edge-box-1", "edge-box-2", "edge-box-3", "edge-box-4"]


def test_account_view_unreachable_vs_logged_out():
    # get_daemon_status 失败时返回 logged_in=False + busy=True，必须收敛为不可达。
    v = F._account_view("hark", {"success": False, "logged_in": False, "busy": True})
    assert v == {"id": "hark", "ok": False, "logged_in": None, "busy": None}
    v = F._account_view("hark", None)
    assert v["ok"] is False and v["logged_in"] is None
    # 真登出：success=True + logged_in=False，保持原样。
    v = F._account_view("hark", {"success": True, "logged_in": False, "busy": False})
    assert v == {"id": "hark", "ok": True, "logged_in": False, "busy": False}


def test_parse_iso_and_fmt():
    assert F.parse_iso(None) is None
    assert F.parse_iso("garbage") is None
    assert F.parse_iso("2026-11-16T16:12:30.164445Z") == datetime(
        2026, 11, 16, 16, 12, 30, 164445, tzinfo=timezone.utc)
    assert F.fmt_cst(datetime(2026, 11, 16, 16, 12, 30, tzinfo=timezone.utc)) == "11-17 00:12"
    assert F.fmt_cst(None) is None


def test_status_full_response(tmp_path):
    state = {
        "edge-box-2": _running_entry(NOW - timedelta(minutes=60), 120),
        "edge-box-3": _running_entry(NOW - timedelta(minutes=30), 240),
        "edge-box-1": {"last_seen": {"at": _iso(NOW), "state": "suspended",
                                         "runStartedAt": None, "maxRunMinutes": 480,
                                         "cooldownUntil": _iso(NOW + timedelta(minutes=32))},
                           "last_decision": "cooling"},
        "edge-box-4": _running_entry(NOW - timedelta(minutes=10), 120),
    }
    p = tmp_path / "rhythm-state.json"
    p.write_text(json.dumps(state))
    res = F.status(state_path=str(p), fetch=_fake_fetch, now=NOW)
    assert res["success"] is True
    assert res["warning"] is None
    assert res["state_file"]["ok"] is True
    assert res["updated_at"] == "11-16 23:40:00"
    # 冷却最前；运行中按剩余升序：edge-box-2 60 分 < edge-box-4 110 分 < edge-box-3 210 分。
    assert [b["id"] for b in res["boxes"]] == ["edge-box-1", "edge-box-2", "edge-box-4", "edge-box-3"]
    edge_box_4 = res["boxes"][2]
    assert edge_box_4["accounts"] == []


def test_status_missing_file(tmp_path):
    res = F.status(state_path=str(tmp_path / "nope.json"), fetch=_fake_fetch, now=NOW)
    assert res["success"] is True
    assert res["warning"] is not None and "不存在" in res["warning"]
    assert res["state_file"]["ok"] is False
    assert all(b["state"] == "unknown" for b in res["boxes"])
    assert len(res["boxes"]) == 3


def test_status_stale_file_warns(tmp_path):
    p = tmp_path / "rhythm-state.json"
    p.write_text(json.dumps({"edge-box-2": _running_entry(NOW, 120)}))
    old = time.time() - 3600
    os.utime(p, (old, old))
    res = F.status(state_path=str(p), fetch=_fake_fetch, now=NOW)
    assert res["warning"] is not None and "未更新" in res["warning"]
    assert res["state_file"]["age_sec"] >= 3600
