# -*- coding: utf-8 -*-
"""Unit tests for Machines SSOT Configuration."""
import json
import os
import sqlite3
import pytest
from dispatch.server import machines, web_daemon, live_gateway, db as D


def test_machines_ssot_config_loading():
    cfg = machines.load_config()
    assert "machines" in cfg
    assert cfg.get("default_machine") == "agent-alpha"
    all_m = machines.get_all_machines()
    assert len(all_m) >= 6
    ids = [m["id"] for m in all_m]
    assert "agent-alpha" in ids
    assert "hark" in ids
    assert "agent-zeta" in ids


def test_machines_ssot_get_machine():
    m = machines.get_machine("hark")
    assert m is not None
    assert m["id"] == "hark"
    assert m["platform"] == "hark"
    assert m["account"] == "agent-hark@example.com"
    assert m["is_local_daemon"] is True
    assert m["passthrough"] is True

    assert machines.get_machine("non_existent_mid") is None


def test_machines_ssot_predicates():
    assert machines.is_local_daemon("agent-alpha") is True
    assert machines.is_local_daemon("hark") is True
    assert machines.is_local_daemon("random_fake") is False
    assert machines.is_local_daemon(None) is False

    assert machines.is_passthrough("agent-alpha") is True
    assert machines.is_passthrough("hark") is True
    assert machines.is_passthrough("random_fake") is False
    assert machines.is_passthrough(None) is False


def test_machines_ssot_daemon_routes_and_fleet_boxes():
    routes = machines.get_daemon_routes()
    assert "agent-gamma" in routes
    assert "hark" in routes
    assert "agent-zeta" in routes
    assert routes["agent-gamma"][0].startswith("http")
    assert routes["agent-gamma"][1].startswith("http")

    fleet_boxes = machines.get_instabox_fleet_boxes(known_box_ids=["edge-box-4"])
    box_map = {b["id"]: b["accounts"] for b in fleet_boxes}
    assert "edge-box-1" in box_map
    assert "agent-gamma" in box_map["edge-box-1"]
    assert "agent-delta" in box_map["edge-box-1"]
    assert "edge-box-2" in box_map
    assert "hark" in box_map["edge-box-2"]
    assert "edge-box-3" in box_map
    assert "agent-zeta" in box_map["edge-box-3"]
    assert "edge-box-4" in box_map
    assert box_map["edge-box-4"] == []


def test_machines_ssot_proxies_compatibility():
    # web_daemon.LOCAL_DAEMON_MACHINES compatibility
    assert "hark" in web_daemon.LOCAL_DAEMON_MACHINES
    assert "agent-alpha" in web_daemon.LOCAL_DAEMON_MACHINES
    assert "unknown" not in web_daemon.LOCAL_DAEMON_MACHINES
    assert len(web_daemon.LOCAL_DAEMON_MACHINES) > 0
    tup = tuple(web_daemon.LOCAL_DAEMON_MACHINES)
    assert "hark" in tup

    # live_gateway.VALID_ACCOUNTS compatibility
    assert "hark" in live_gateway.VALID_ACCOUNTS
    assert "agent-alpha" in live_gateway.VALID_ACCOUNTS
    assert "unknown" not in live_gateway.VALID_ACCOUNTS
    assert len(live_gateway.VALID_ACCOUNTS) > 0


def test_machines_ssot_sync_to_db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    c.execute("""
        CREATE TABLE machines(
            id TEXT PRIMARY KEY, display_name TEXT, tailscale_ip TEXT, os TEXT,
            token_hash TEXT NOT NULL, created_at REAL NOT NULL,
            last_seen_at REAL, last_heartbeat_at REAL, revoked INTEGER NOT NULL DEFAULT 0,
            proto INTEGER, caps TEXT, proto_at REAL, runner TEXT,
            hark_account TEXT, hark_account_src TEXT, hark_account_at REAL,
            hb_gap_s REAL, hb_gap_at REAL, sop_version TEXT, sop_protocol_version TEXT,
            sop_at REAL, wake_mode TEXT, wake_max_s INTEGER, wake_at REAL
        )
    """)
    # Sync configured machines to DB
    machines.sync_to_db(c)
    conn.commit()

    rows = c.execute("SELECT id, display_name, hark_account, revoked FROM machines").fetchall()
    row_dict = {r["id"]: dict(r) for r in rows}
    assert "hark" in row_dict
    assert row_dict["hark"]["hark_account"] == "agent-hark@example.com"
    assert row_dict["hark"]["revoked"] == 0
    assert "agent-alpha" in row_dict
    assert row_dict["agent-alpha"]["revoked"] == 0
