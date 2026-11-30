"""Reconcile hook support: poll all configured machines' histories in ONE ssh call.

Usage:
  reconcile.py check [--machine X]  # read-only poll; prints JSON with new messages per machine
  reconcile.py advance --machine X --version V --last-msg-id ID [--client-msg-id CID]

check output:
  {"machines": {id: {"generating": bool, "version": str, "changed": bool,
                     "new_messages": [{"id":..., "text":..., "buttons":[...]}],
                     "bootstrapped": bool, "gap_possible": bool,
                     "generating_rounds": int, "error": str|None}},
   "stuck": [machine ids generating for >=3 rounds with no new message]}

Rules (design.md §7-§8):
- Deliver ONLY when generating=false (a generating machine's last assistant
  message may be partial; waiting one round is cheap, a partial delivery is not).
- Fresh cursor (no last_msg_id): bootstrap to current state, deliver NOTHING
  (never flood the side chat with old history on first run).
- last_msg_id not found in the returned window: deliver at most the last 3
  assistant messages with gap_possible=true (history rotated past the window).
- Cursor writes go through common.locked_cursor (dedicated .lock file held
  across read-modify-write). The since_version snapshot read at the start is
  deliberately unlocked: it is only an optimization hint, and delivery
  detection always re-reads last_msg_id fresh under the lock, so a stale
  snapshot can only cost an extra payload, never a duplicate or a loss.
- check updates ONLY the generating bookkeeping in the cursor file; version /
  last_msg_id advance ONLY via `advance`, after the agent has delivered.
- STUCK (2026-11-16 hardening, finding F1): a machine is stuck only when it
  is generating AND its version has not moved for STALL_SECS (no visible
  progress -- the daemon's version hashes the whole message list including
  the synthetic streaming bubble, so a live generation changes version
  every round), OR it has been generating for STUCK_ABSOLUTE_SECS. Round
  counting (generating_rounds) is still reported but no longer decides
  stuck: rounds are not wall-clock (hook polls get skipped, killed by
  timeout, or fire early), and counting rounds alone flagged every long
  generation as stuck (36 of 40 stuck wakes 2026-11-15/16 were false
  positives, replies arriving 30-420s later).
- batch_id (2026-11-16 hardening, finding F2): the last NEW assistant
  message id in this check's batch. It -- not version|last_msg_id -- is the
  stable identity of a delivery batch: version is a hash of the whole DOM
  message list, so any DOM change re-keys the batch and defeated the
  hook's 10-minute re-wake dedup (34 same-batch re-wakes in the log).
"""
import argparse
import datetime
import json
import sys
import time

sys.path.insert(0, __file__.rsplit("/", 1)[0])
import common  # noqa: E402

STUCK_ROUNDS = 6  # kept for reporting/back-compat; no longer the stuck trigger
STALL_SECS = 180.0        # generating with no version progress for this long -> stuck
STUCK_ABSOLUTE_SECS = 1200.0  # generating this long at all -> stuck (20 min)
LIMIT = 50

ON_252_SCRIPT = '''
import json, os, urllib.request, urllib.error, urllib.parse
from concurrent.futures import ThreadPoolExecutor

BASES = __BASES_JSON__
DEFAULT_BASE = "http://127.0.0.1:8920"
REQUESTS = __REQUESTS_JSON__

def daemon_headers():
    # bearer token：读 252 令牌文件（ssh 会话不带环境变量，os.environ 不可靠；
    # 文件不存在/读失败时返回空字典，daemon 未强制时仍可工作）
    try:
        with open(os.path.expanduser("~/.config/web-auto/token")) as f:
            tok = f.read().strip()
    except Exception:
        tok = ""
    return {"Authorization": "Bearer " + tok} if tok else {}

def fetch(machine, since_version, limit):
    q = {"machine_id": machine, "limit": limit}
    if since_version:
        q["since_version"] = since_version
    base = BASES.get(machine, DEFAULT_BASE)
    url = base + "/api/messages?" + urllib.parse.urlencode(q)
    try:
        req = urllib.request.Request(url, headers=daemon_headers())
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        return {"success": False, "error": "HTTP %d" % e.code}
    except Exception as e:
        return {"success": False, "error": "%s: %s" % (type(e).__name__, e)}

# Parallel fetch (2026-11-16 hardening, finding F4): the old sequential loop
# stacked up to 5 x 15s = 75s of per-machine timeouts, past the hook's 60s
# kill, so one slow daemon took down the whole round for all 5 machines
# (40 failed rounds 2026-11-16 09:xx-10:xx UTC, longest run 24 rounds =
# 12 minutes with no reconcile at all). Parallel worst case is ~15s.
# fetch() keeps its (machine, since_version, limit) signature: the live
# test_daemon_routing test execs this script and calls fetch directly.
out = {}
with ThreadPoolExecutor(max_workers=5) as ex:
    results = list(ex.map(
        lambda req: fetch(req["machine_id"], req.get("since_version"), LIMIT),
        REQUESTS))
for req, res in zip(REQUESTS, results):
    out[req["machine_id"]] = res
print("ZZMARK")
print(json.dumps(out, ensure_ascii=False))
'''.replace("LIMIT", str(LIMIT)).replace(
    "__BASES_JSON__", repr(common.DAEMON_BASES))


def update_generating_bookkeeping(cur, generating, version, now):
    """Time-based stuck detection. Mutates the cursor dict in place.

    New cursor fields (absent in old cursors -> treated as None):
      generating_since: epoch seconds the current generating episode started
      last_gen_version: version seen in the latest generating round
      gen_version_since: epoch seconds last_gen_version was first seen
    generating_rounds is still maintained for reporting/back-compat.

    Returns (stuck, stuck_reason, stalled_secs, generating_elapsed_secs);
    stuck_reason is "stalled" (no version progress for STALL_SECS),
    "absolute" (generating for STUCK_ABSOLUTE_SECS), or None.
    """
    if not generating:
        cur["generating_rounds"] = 0
        cur["generating_since"] = None
        cur["last_gen_version"] = None
        cur["gen_version_since"] = None
        cur["last_seen_generating"] = False
        return False, None, 0.0, 0.0
    cur["last_seen_generating"] = True
    cur["generating_rounds"] = cur.get("generating_rounds", 0) + 1
    if cur.get("generating_since") is None:
        cur["generating_since"] = now
    if cur.get("last_gen_version") != version:
        cur["last_gen_version"] = version
        cur["gen_version_since"] = now
    if cur.get("gen_version_since") is None:
        cur["gen_version_since"] = now
    stalled = now - cur["gen_version_since"]
    elapsed = now - cur["generating_since"]
    if stalled >= STALL_SECS:
        return True, "stalled", stalled, elapsed
    if elapsed >= STUCK_ABSOLUTE_SECS:
        return True, "absolute", stalled, elapsed
    return False, None, stalled, elapsed


def cmd_check(machine=None, now=None):
    if now is None:
        now = time.time()
    if machine is not None:
        common.validate_machine(machine)
        targets = [machine]
    else:
        targets = list(common.MACHINES)
    # Unlocked snapshot, used ONLY for the since_version hint (stale-tolerant).
    requests = []
    for m in targets:
        requests.append({"machine_id": m,
                         "since_version": common.load_cursor(m).get("version")})
    script = ON_252_SCRIPT.replace("__REQUESTS_JSON__", repr(requests))
    try:
        # timeout 50: the hook kills this process at 60s, so a 120s ssh
        # timeout here is dead code on the hook path; 50 keeps the failure
        # inside this script (clean JSON error) instead of a SIGTERM.
        ok, payload, raw_out, err = common.run_on_252(script, timeout=50)
    except Exception as e:
        print(json.dumps({"error": "ssh252 failed: %s: %s" % (type(e).__name__, e)},
                         ensure_ascii=False))
        return 1
    if not ok:
        print(json.dumps({"error": "remote script produced no marker; stdout=%s stderr=%s"
                                   % (raw_out[-800:], err[-800:])}, ensure_ascii=False))
        return 1
    try:
        results = json.loads(payload)
    except Exception as e:
        print(json.dumps({"error": "bad remote JSON: %s: %s" % (e, payload[:500])},
                         ensure_ascii=False))
        return 1

    machines_out = {}
    stuck = []
    for m in targets:
        res = results.get(m) or {}
        entry = {"generating": False, "version": None, "changed": False,
                 "new_messages": [], "bootstrapped": False, "gap_possible": False,
                 "generating_rounds": 0, "error": None, "last_msg_id": None,
                 "batch_id": None, "generating_since": None,
                 "stalled_secs": 0.0, "stuck_reason": None}
        machines_out[m] = entry
        if res.get("error") or not res.get("success", True):
            entry["error"] = res.get("error") or "fetch failed"
            continue
        generating = bool(res.get("generating"))
        version = res.get("version")
        entry["generating"] = generating
        entry["version"] = version
        entry["changed"] = bool(res.get("changed"))
        msgs = res.get("messages") or []
        entry["last_msg_id"] = msgs[-1].get("id") if msgs else None
        with common.locked_cursor(m) as cur:
            # Generating bookkeeping on a FRESH read under the lock.
            is_stuck, reason, stalled, _elapsed = update_generating_bookkeeping(
                cur, generating, version, now)
            entry["generating_rounds"] = cur["generating_rounds"]
            entry["generating_since"] = cur.get("generating_since")
            entry["stalled_secs"] = round(stalled, 1)
            entry["stuck_reason"] = reason
            if generating:
                if is_stuck:
                    stuck.append(m)
                continue  # never deliver while generating (partial last message)
            last_id = cur.get("last_msg_id")
            if last_id is None:
                # Bootstrap: record current state, deliver nothing.
                if msgs:
                    cur["version"] = version
                    cur["last_msg_id"] = msgs[-1].get("id")
                entry["bootstrapped"] = True
                continue
            if not entry["changed"]:
                continue
            idx = None
            for i, msg in enumerate(msgs):
                if msg.get("id") == last_id:
                    idx = i
                    break
            if idx is None:
                # History rotated past our cursor: deliver at most the last 3
                # assistant messages and flag the gap.
                tail = [x for x in msgs if x.get("role") == "assistant"
                        and (x.get("text") or x.get("buttons") or x.get("images"))][-3:]
                entry["new_messages"] = [
                    {"id": x.get("id"), "text": x.get("text") or "",
                     "buttons": x.get("buttons") or []} for x in tail]
                entry["gap_possible"] = True
                if entry["new_messages"]:
                    entry["batch_id"] = entry["new_messages"][-1]["id"]
                continue
            new = []
            for msg in msgs[idx + 1:]:
                mid = msg.get("id") or ""
                if mid.startswith("s-") or mid == "live-streaming":
                    continue
                if msg.get("role") == "assistant" and (msg.get("text") or msg.get("buttons") or msg.get("images")):
                    new.append({"id": msg.get("id"), "text": msg.get("text") or "",
                                "buttons": msg.get("buttons") or []})
            entry["new_messages"] = new
            if new:
                entry["batch_id"] = new[-1]["id"]
    print(json.dumps({"machines": machines_out, "stuck": stuck}, ensure_ascii=False))
    return 0


def cmd_advance(args):
    common.validate_machine(args.machine)
    # Never advance to an empty version/last_msg_id: an empty last_msg_id is
    # not None (so no bootstrap) and matches no message (so every check would
    # take the gap_possible path and re-deliver the last 3 messages forever).
    # (2026-11-15: a shell pipeline bug fed empty values here and corrupted
    # one machine's cursor; restored from the pre-run snapshot.)
    # Whitespace-only values are equally bogus (2026-11-15 review finding):
    # strip before the falsiness check so " " is rejected like "".
    if not (args.version or "").strip() or not (args.last_msg_id or "").strip():
        print(json.dumps({"error": "advance requires non-empty --version and --last-msg-id"},
                         ensure_ascii=False))
        return 1
    with common.locked_cursor(args.machine) as cur:
        cur["version"] = args.version
        cur["last_msg_id"] = args.last_msg_id
        if args.client_msg_id:
            cur["last_client_msg_id"] = args.client_msg_id
        cur["delivered_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        cur["generating_rounds"] = 0
    print(json.dumps({"advanced": args.machine, "version": args.version,
                      "last_msg_id": args.last_msg_id}, ensure_ascii=False))
    return 0


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    chk = sub.add_parser("check")
    chk.add_argument("--machine", default=None,
                     help="poll only this machine (default: all configured machines)")
    adv = sub.add_parser("advance")
    adv.add_argument("--machine", required=True)
    adv.add_argument("--version", required=True)
    adv.add_argument("--last-msg-id", required=True)
    adv.add_argument("--client-msg-id", default=None)
    args = ap.parse_args()
    if args.cmd == "check":
        return cmd_check(machine=args.machine)
    return cmd_advance(args)


if __name__ == "__main__":
    sys.exit(main())
