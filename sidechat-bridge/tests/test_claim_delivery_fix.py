"""Tests for the fixed claim-delivery.py (F3/F7): TTL 600 and batch claims.

Runs the real CLI as a subprocess against a tmp_path sandbox state dir,
same pattern as the live test_claim_delivery.py. Live state is NEVER
touched.
"""
import json
import os
import subprocess
import sys
import time

FLOW_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(FLOW_DIR, "claim-delivery.py")


def run_claim(state_dir, machine="agent-alpha", msg_id=None, msg_ids=None,
              by="main", ttl=None):
    cmd = [sys.executable, SCRIPT, "--machine", machine,
           "--by", by, "--state-dir", str(state_dir)]
    if msg_id is not None:
        cmd += ["--msg-id", msg_id]
    if msg_ids is not None:
        cmd += ["--msg-ids", msg_ids]
    if ttl is not None:
        cmd += ["--ttl", str(ttl)]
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


def test_default_ttl_is_600():
    """TTL now equals the hook's 600s re-wake window (F3): a claim covers
    one full re-wake cycle instead of expiring halfway through it."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("claim_delivery", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.DEFAULT_TTL == 600


def test_claim_survives_300s_but_expires_at_600(tmp_path):
    """With TTL 600, a claim made 301s ago is still live (the old 300s
    TTL expired exactly here -- the watchdog-interval collision)."""
    rc, _ = run_claim(tmp_path, msg_id="assistant-msg-a")
    assert rc == 0
    p = os.path.join(str(tmp_path), "delivery-claims.json")
    claims = read_claims(tmp_path)
    claims["agent-alpha:assistant-msg-a"]["claimed_at"] = time.time() - 301
    with open(p, "w", encoding="utf-8") as f:
        json.dump(claims, f)
    rc, out = run_claim(tmp_path, msg_id="assistant-msg-a", by="watchdog")
    assert rc == 1  # still held at 301s under the new TTL
    assert out["existing"]["by"] == "main"
    claims["agent-alpha:assistant-msg-a"]["claimed_at"] = time.time() - 601
    with open(p, "w", encoding="utf-8") as f:
        json.dump(claims, f)
    rc, out = run_claim(tmp_path, msg_id="assistant-msg-a", by="watchdog")
    assert rc == 0  # expired past 600s: the other path may take over


def test_same_caller_reclaim_still_blocked_within_ttl(tmp_path):
    """Same-by re-claim is deliberately NOT a refresh (F3): a live claim
    means 'delivery in flight'; the retry path is the re-wake after
    expiry, not a refresh that could double-send a slow delivery."""
    rc, _ = run_claim(tmp_path, msg_id="assistant-msg-a", by="main")
    assert rc == 0
    rc, out = run_claim(tmp_path, msg_id="assistant-msg-a", by="main")
    assert rc == 1
    assert out["existing"]["by"] == "main"


def test_batch_claim_all_acquired(tmp_path):
    rc, out = run_claim(tmp_path, msg_ids="assistant-msg-a,assistant-msg-b",
                        by="main")
    assert rc == 0
    assert out["claimed"] is True
    assert out["acquired"] == ["assistant-msg-a", "assistant-msg-b"]
    assert out["blocked"] == {}
    assert len(read_claims(tmp_path)) == 2


def test_batch_claim_partial(tmp_path):
    """F7 repro: the watchdog already claimed the earlier message of a
    2-message batch; main's batch claim acquires only the new one (exit
    3) and the caller delivers just the acquired subset."""
    rc, _ = run_claim(tmp_path, msg_id="assistant-msg-a", by="watchdog")
    assert rc == 0
    rc, out = run_claim(tmp_path,
                        msg_ids="assistant-msg-a,assistant-msg-b", by="main")
    assert rc == 3
    assert out["claimed"] == "partial"
    assert out["acquired"] == ["assistant-msg-b"]
    assert "assistant-msg-a" in out["blocked"]
    assert out["blocked"]["assistant-msg-a"]["by"] == "watchdog"


def test_batch_claim_all_blocked(tmp_path):
    run_claim(tmp_path, msg_id="assistant-msg-a", by="watchdog")
    run_claim(tmp_path, msg_id="assistant-msg-b", by="watchdog")
    rc, out = run_claim(tmp_path,
                        msg_ids="assistant-msg-a,assistant-msg-b", by="main")
    assert rc == 1
    assert out["claimed"] is False
    assert out["acquired"] == []
    assert set(out["blocked"]) == {"assistant-msg-a", "assistant-msg-b"}


def test_batch_claim_dedupes_input_and_ignores_blanks(tmp_path):
    rc, out = run_claim(tmp_path,
                        msg_ids="assistant-msg-a, assistant-msg-a,, ",
                        by="main")
    assert rc == 0
    assert out["acquired"] == ["assistant-msg-a"]
    assert len(read_claims(tmp_path)) == 1


def test_msg_id_and_msg_ids_mutually_exclusive(tmp_path):
    cmd = [sys.executable, SCRIPT, "--machine", "agent-alpha",
           "--msg-id", "assistant-msg-a", "--msg-ids", "assistant-msg-b",
           "--by", "main", "--state-dir", str(tmp_path)]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, timeout=30)
    assert proc.returncode == 2
    cmd = [sys.executable, SCRIPT, "--machine", "agent-alpha",
           "--by", "main", "--state-dir", str(tmp_path)]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, timeout=30)
    assert proc.returncode == 2
