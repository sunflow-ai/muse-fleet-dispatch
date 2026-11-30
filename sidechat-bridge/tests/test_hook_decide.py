"""Tests for sidechat-decide.py (F1/F2): batch-id dedup and episode-based
stuck reporting. Drives decide() directly with explicit `now` (no clock
dependence, no files except tmp woken state in the CLI test).
"""
import importlib.util
import json
import os
import subprocess
import sys

FLOW_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_decide():
    path = os.path.join(FLOW_DIR, "sidechat-decide.py")
    spec = importlib.util.spec_from_file_location("sidechat_decide", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


decide_mod = _load_decide()
T0 = 1794837000


def _check(machine="agent-alpha", version="v1", last="assistant-msg-1",
           new_ids=("assistant-msg-1",), stuck=(), gen_since=None):
    msgs = [{"id": i, "text": "t", "buttons": []} for i in new_ids]
    entry = {"generating": False, "version": version, "changed": True,
             "new_messages": msgs, "last_msg_id": last,
             "batch_id": new_ids[-1] if new_ids else None,
             "generating_since": gen_since, "error": None}
    return {"machines": {machine: entry}, "stuck": list(stuck)}


def test_first_wake_for_new_batch():
    d = decide_mod.decide(_check(), {}, now=T0)
    assert d["action"] == "wake"
    assert len(d["payload"]["deliveries"]) == 1
    assert d["payload"]["deliveries"][0]["batch_id"] == "assistant-msg-1"
    assert d["payload"]["stuck"] == []


def test_same_batch_version_churn_does_not_rewake():
    """One machine, 2026-11-16 13:47:27 + 13:49:27 repro: same batch, version
    changed (4ac79e76 -> cd9abcea), 120s apart. The OLD key
    (version|last_msg_id) re-woke; the batch-id key must stay silent."""
    woken = {}
    d1 = decide_mod.decide(_check(version="4ac79e76edd889d9"), woken, now=T0)
    assert d1["action"] == "wake"
    d2 = decide_mod.decide(_check(version="cd9abacea9c12d66"), woken,
                           now=T0 + 120)
    assert d2["action"] == "silent"
    assert d2["reason"] == "no new sidechat messages"


def test_same_batch_rewakes_after_window():
    woken = {}
    decide_mod.decide(_check(), woken, now=T0)
    d = decide_mod.decide(_check(version="other-version"), woken,
                          now=T0 + 601)
    assert d["action"] == "wake"  # delivery never landed: retry is intended


def test_new_batch_wakes_immediately():
    woken = {}
    decide_mod.decide(_check(), woken, now=T0)
    d = decide_mod.decide(
        _check(version="v2", last="assistant-msg-2",
               new_ids=("assistant-msg-2",)), woken, now=T0 + 30)
    assert d["action"] == "wake"
    assert d["payload"]["deliveries"][0]["batch_id"] == "assistant-msg-2"


def test_old_check_output_without_batch_id_falls_back():
    """Back-compat: a check dict without batch_id dedups on the last new
    message id, then on last_msg_id."""
    woken = {}
    c1 = _check()
    del c1["machines"]["agent-alpha"]["batch_id"]
    assert decide_mod.decide(c1, woken, now=T0)["action"] == "wake"
    c2 = _check(version="v-changed")
    del c2["machines"]["agent-alpha"]["batch_id"]
    assert decide_mod.decide(c2, woken, now=T0 + 60)["action"] == "silent"


def test_stuck_reported_once_per_episode():
    """Stuck uses reconcile.py's time-based list + per-episode dedup:
    same episode (same generating_since) within 10 min -> silent."""
    woken = {}
    c = _check(new_ids=(), stuck=("agent-beta",), gen_since=T0 - 200)
    c["machines"] = {"agent-beta": {"generating": True, "version": "g1",
                                  "changed": False, "new_messages": [],
                                  "last_msg_id": None, "batch_id": None,
                                  "generating_since": T0 - 200,
                                  "stuck_reason": "stalled", "error": None}}
    d1 = decide_mod.decide(c, woken, now=T0)
    assert d1["action"] == "wake"
    assert d1["payload"]["stuck"] == ["agent-beta"]
    assert d1["payload"]["deliveries"] == []
    d2 = decide_mod.decide(c, woken, now=T0 + 30)
    assert d2["action"] == "silent"
    # same episode, 10 minutes later and still stuck: re-report once
    d3 = decide_mod.decide(c, woken, now=T0 + 601)
    assert d3["action"] == "wake"
    assert d3["payload"]["stuck"] == ["agent-beta"]


def test_stuck_new_episode_reports_again():
    woken = {}
    c1 = {"machines": {"agent-beta": {"generating": True, "version": "g1",
                                    "changed": False, "new_messages": [],
                                    "last_msg_id": None, "batch_id": None,
                                    "generating_since": 1000,
                                    "stuck_reason": "stalled", "error": None}},
          "stuck": ["agent-beta"]}
    assert decide_mod.decide(c1, woken, now=T0)["action"] == "wake"
    c2 = {"machines": {"agent-beta": {"generating": True, "version": "g2",
                                    "changed": False, "new_messages": [],
                                    "last_msg_id": None, "batch_id": None,
                                    "generating_since": 2000,
                                    "stuck_reason": "stalled", "error": None}},
          "stuck": ["agent-beta"]}
    d = decide_mod.decide(c2, woken, now=T0 + 60)
    assert d["action"] == "wake"  # new episode: new report


def test_generating_rounds_six_alone_does_not_wake():
    """The old hook fired stuck on generating_rounds == 6 alone. The new
    hook only trusts reconcile.py's `stuck` list: rounds==6 with an empty
    stuck list (long generation still progressing) stays silent."""
    c = {"machines": {"agent-beta": {"generating": True, "version": "g1",
                                   "changed": False, "new_messages": [],
                                   "last_msg_id": None, "batch_id": None,
                                   "generating_rounds": 6,
                                   "generating_since": T0 - 180,
                                   "stuck_reason": None, "error": None}},
         "stuck": []}
    d = decide_mod.decide(c, {}, now=T0)
    assert d["action"] == "silent"


def test_check_error_silents():
    d = decide_mod.decide({"error": "ssh252 failed"}, {}, now=T0)
    assert d["action"] == "silent"
    assert "ssh252" in d["reason"]


def test_cli_roundtrip_with_real_files(tmp_path):
    """The .sh calls the CLI: check-out + woken-state files, dry flag."""
    check_p = tmp_path / "check.json"
    woken_p = tmp_path / "woken.json"
    check_p.write_text(json.dumps(_check()), encoding="utf-8")
    script = os.path.join(FLOW_DIR, "sidechat-decide.py")
    proc = subprocess.run([sys.executable, script, str(check_p),
                           str(woken_p), "0"],
                          stdout=subprocess.PIPE, timeout=30)
    d = json.loads(proc.stdout.decode("utf-8"))
    assert d["action"] == "wake"
    assert json.loads(woken_p.read_text(encoding="utf-8"))["agent-alpha"]["key"] \
        == "assistant-msg-1"
    # second CLI call with churned version: silent, woken untouched
    check_p.write_text(json.dumps(_check(version="v-changed")),
                       encoding="utf-8")
    proc = subprocess.run([sys.executable, script, str(check_p),
                           str(woken_p), "0"],
                          stdout=subprocess.PIPE, timeout=30)
    assert json.loads(proc.stdout.decode("utf-8"))["action"] == "silent"
