"""Tests for claim-delivery.py (Fix 1: delivery-claim mutex).

All tests run the real CLI as a subprocess against a tmp_path sandbox
state dir. Live state is NEVER touched.
"""
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

BRIDGE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(BRIDGE_DIR, "claim-delivery.py")


def run_claim(state_dir, machine="agent-alpha", msg_id="assistant-msg-test-1",
              by="main", ttl=None, extra=()):
    cmd = [sys.executable, SCRIPT, "--machine", machine, "--msg-id", msg_id,
           "--by", by, "--state-dir", str(state_dir)]
    if ttl is not None:
        cmd += ["--ttl", str(ttl)]
    cmd += list(extra)
    proc = subprocess.run(cmd, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=30)
    try:
        out = json.loads(proc.stdout.decode("utf-8"))
    except Exception:
        out = {"_unparsed_stdout": proc.stdout.decode("utf-8", "replace"),
               "_stderr": proc.stderr.decode("utf-8", "replace")}
    return proc.returncode, out


def read_claims(state_dir):
    p = os.path.join(str(state_dir), "delivery-claims.json")
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def test_fresh_claim_acquired(tmp_path):
    rc, out = run_claim(tmp_path)
    assert rc == 0
    assert out["claimed"] is True
    assert out["machine"] == "agent-alpha"
    assert out["msg_id"] == "assistant-msg-test-1"
    assert out["by"] == "main"
    claims = read_claims(tmp_path)
    assert claims["agent-alpha:assistant-msg-test-1"]["by"] == "main"


def test_immediate_reclaim_rejected(tmp_path):
    rc1, _ = run_claim(tmp_path, by="main")
    assert rc1 == 0
    rc2, out2 = run_claim(tmp_path, by="watchdog")
    assert rc2 == 1
    assert out2["claimed"] is False
    assert out2["existing"]["by"] == "main"
    assert out2["existing"]["age_sec"] >= 0
    # The original claim is untouched (not overwritten by the loser).
    claims = read_claims(tmp_path)
    assert claims["agent-alpha:assistant-msg-test-1"]["by"] == "main"


def test_expired_claim_reacquired(tmp_path):
    rc1, _ = run_claim(tmp_path, ttl=300)
    assert rc1 == 0
    # Backdate the claim past its TTL, then claim again.
    p = os.path.join(str(tmp_path), "delivery-claims.json")
    claims = read_claims(tmp_path)
    claims["agent-alpha:assistant-msg-test-1"]["claimed_at"] = time.time() - 301
    with open(p, "w", encoding="utf-8") as f:
        json.dump(claims, f)
    rc2, out2 = run_claim(tmp_path, by="watchdog", ttl=300)
    assert rc2 == 0
    assert out2["claimed"] is True
    claims = read_claims(tmp_path)
    assert claims["agent-alpha:assistant-msg-test-1"]["by"] == "watchdog"


def test_different_keys_independent(tmp_path):
    rc1, _ = run_claim(tmp_path, machine="agent-alpha", msg_id="assistant-msg-a")
    rc2, _ = run_claim(tmp_path, machine="agent-alpha", msg_id="assistant-msg-b")
    rc3, _ = run_claim(tmp_path, machine="agent-beta", msg_id="assistant-msg-a")
    assert (rc1, rc2, rc3) == (0, 0, 0)
    claims = read_claims(tmp_path)
    assert len(claims) == 3


def test_concurrent_race_exactly_one_winner(tmp_path):
    # Two processes claim the same key at once: exactly one must win.
    with ThreadPoolExecutor(max_workers=2) as ex:
        f1 = ex.submit(run_claim, tmp_path, "agent-alpha", "assistant-msg-race", "main")
        f2 = ex.submit(run_claim, tmp_path, "agent-alpha", "assistant-msg-race", "watchdog")
        (rc1, _), (rc2, _) = f1.result(), f2.result()
    assert sorted([rc1, rc2]) == [0, 1]
    claims = read_claims(tmp_path)
    assert len(claims) == 1
    assert claims["agent-alpha:assistant-msg-race"]["by"] in ("main", "watchdog")


def test_claims_file_stays_valid_json(tmp_path):
    run_claim(tmp_path, msg_id="assistant-msg-a", by="main")
    run_claim(tmp_path, msg_id="assistant-msg-a", by="watchdog")  # rejected
    run_claim(tmp_path, msg_id="assistant-msg-b", by="watchdog")
    run_claim(tmp_path, machine="agent-gamma", msg_id="assistant-msg-c")
    claims = read_claims(tmp_path)  # raises if the file is not valid JSON
    assert len(claims) == 3
    for v in claims.values():
        assert isinstance(v["claimed_at"], float)
        assert isinstance(v["by"], str)


def test_bad_args_exit_2(tmp_path):
    rc, out = run_claim(tmp_path, machine="no-such-machine")
    assert rc == 2
    rc, out = run_claim(tmp_path, msg_id="   ")
    assert rc == 2
    rc, out = run_claim(tmp_path, ttl=0)
    assert rc == 2
