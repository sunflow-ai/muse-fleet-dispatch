"""Tests for the reconcile.py advance guard (Fix 3: whitespace-only values).

cmd_advance is called by import (never the CLI against a live cursor) with
common.STATE_DIR monkeypatched to a tmp_path sandbox.
"""
import argparse
import json
import os

import common
import reconcile


def _args(machine="agent-alpha", version="abc123", last_msg_id="assistant-msg-1",
          client_msg_id=None):
    return argparse.Namespace(machine=machine, version=version,
                              last_msg_id=last_msg_id,
                              client_msg_id=client_msg_id)


def test_empty_values_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "STATE_DIR", str(tmp_path))
    assert reconcile.cmd_advance(_args(version="")) == 1
    assert reconcile.cmd_advance(_args(last_msg_id="")) == 1
    assert not os.path.exists(os.path.join(str(tmp_path), "agent-alpha.cursor.json"))


def test_whitespace_only_version_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "STATE_DIR", str(tmp_path))
    assert reconcile.cmd_advance(_args(version="   ")) == 1
    assert reconcile.cmd_advance(_args(version="\t\n")) == 1
    assert not os.path.exists(os.path.join(str(tmp_path), "agent-alpha.cursor.json"))


def test_whitespace_only_last_msg_id_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "STATE_DIR", str(tmp_path))
    assert reconcile.cmd_advance(_args(last_msg_id="  ")) == 1
    assert not os.path.exists(os.path.join(str(tmp_path), "agent-alpha.cursor.json"))


def test_valid_values_accepted_sandbox_only(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "STATE_DIR", str(tmp_path))
    assert reconcile.cmd_advance(_args()) == 0
    p = os.path.join(str(tmp_path), "agent-alpha.cursor.json")
    with open(p, encoding="utf-8") as f:
        cur = json.load(f)
    assert cur["version"] == "abc123"
    assert cur["last_msg_id"] == "assistant-msg-1"
    # Nothing was written outside the sandbox: the live state dir has no
    # cursor touched by this test (checked by the caller: this process only
    # ever saw the monkeypatched STATE_DIR).
    assert os.listdir(str(tmp_path)) == ["agent-alpha.cursor.json", "agent-alpha.lock"]
