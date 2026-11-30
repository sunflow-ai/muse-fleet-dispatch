"""Delivery claim: mutual exclusion between the two delivery-instruction paths.

Two paths can deliver the same machine reply to a side chat (design.md §9.4):
  (a) the reconcile hook -> main agent (reconcile delivery),
  (b) the relay watchdog's补传 flow (watchdog delivery).
2026-11-15 18:36 both fired for one machine's reply and the user saw it
twice. This script is the mutex: before sending a delivery instruction for
(machine, msg_id), the sender claims it here.

Usage:
  claim-delivery.py --machine M --msg-id ID [--ttl 600] [--by NAME]
                    [--state-dir DIR]
  claim-delivery.py --machine M --msg-ids ID1,ID2,... [--ttl 600] [--by NAME]
                    [--state-dir DIR]

  --by: caller identity, "main" (reconcile path) or "watchdog" (补传 path).
  --state-dir: default is the live state dir (../state); tests MUST point
               this at a /tmp sandbox, never at live state.
  --msg-ids: claim a whole delivery batch at once (2026-11-16 hardening,
             finding F7): the old single-key claim keyed on the batch's
             last_msg_id could not cover an earlier message in the same
             batch that the other path had already claimed separately
             (multi-message batches are 94/369 deliveries in the hook
             log). The caller delivers only the ids this call acquired.

Exit codes (callers MUST honor them):
  0  claim acquired -> send the delivery instruction.
  1  already claimed within TTL -> SKIP the instruction (the other path is
     delivering it). Stdout carries the existing claim as JSON.
  2  tool error (bad args, corrupt claims file, I/O failure) -> the claim
     state is unknown; the caller should proceed with the delivery anyway
     (a duplicate is better than a lost delivery) and report the error.
  3  (--msg-ids only) PARTIAL: some ids acquired, some blocked by the other
     path. Stdout carries per-id results; the caller delivers ONLY the
     acquired ids and skips the blocked ones.

TTL (2026-11-16 hardening, finding F3): DEFAULT_TTL is 600, exactly the
hook's 10-minute re-wake window (REWAKE_SECS). Rationale: the old 300s
expired halfway through a re-wake cycle, so a version-churn re-wake after
300s could re-claim and duplicate a delivery; 600s covers one full cycle
(a lost instruction is retried at the next re-wake after expiry, worst
case ~20 min, same as before in the worst case). Same-caller re-claim
within TTL is still rejected (exit 1): a claim means "delivery in
flight", and the retry path is the re-wake after expiry, not a refresh.

Claims file: <state-dir>/delivery-claims.json
  {"<machine>:<msg_id>": {"claimed_at": <epoch seconds>, "by": "<caller>"}}
Expired claims (older than TTL) are pruned on write. Concurrency uses the
same pattern as common.locked_cursor: a dedicated .lock file held across the
whole read-modify-write, temp file + rename for the write.
"""
import argparse
import contextlib
import fcntl
import json
import os
import sys
import tempfile
import time

sys.path.insert(0, __file__.rsplit("/", 1)[0])
import common  # noqa: E402

CLAIMS_FILE = "delivery-claims.json"
LOCK_FILE = "delivery-claims.lock"
DEFAULT_TTL = 600


def _claims_path(state_dir):
    return os.path.join(state_dir, CLAIMS_FILE)


def _lock_path(state_dir):
    return os.path.join(state_dir, LOCK_FILE)


def _read_claims(state_dir):
    p = _claims_path(state_dir)
    if not os.path.exists(p):
        return {}
    with open(p, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("claims file is not a JSON object: %s" % p)
    return data


def _write_claims(state_dir, claims):
    """Atomic write (temp file + rename). Caller must hold the lock."""
    os.makedirs(state_dir, exist_ok=True)
    p = _claims_path(state_dir)
    fd, tmp = tempfile.mkstemp(dir=state_dir, prefix=".claims.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(claims, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


@contextlib.contextmanager
def _locked_claims(state_dir):
    """Hold the claims .lock across a read-modify-write. Yields the claims
    dict; the caller mutates it in place and returns True to save it."""
    os.makedirs(state_dir, exist_ok=True)
    fd = os.open(_lock_path(state_dir), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield _read_claims(state_dir)
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(fd)


def claim(machine, msg_id, ttl, by, state_dir):
    """Try to claim (machine, msg_id). Returns (acquired, info_dict).

    acquired=True  -> info is the new claim {"claimed_at":..., "by":...}.
    acquired=False -> info is the existing claim plus "age_sec".
    """
    key = "%s:%s" % (machine, msg_id)
    now = time.time()
    with _locked_claims(state_dir) as claims:
        existing = claims.get(key)
        if existing:
            age = now - float(existing.get("claimed_at", 0))
            if age < ttl:
                info = dict(existing)
                info["age_sec"] = round(age, 1)
                return False, info
        # Fresh key, or the old claim expired: prune all expired claims,
        # then record the new one.
        for k in [k for k, v in claims.items()
                  if now - float(v.get("claimed_at", 0)) >= ttl]:
            del claims[k]
        new_claim = {"claimed_at": now, "by": by}
        claims[key] = new_claim
        _write_claims(state_dir, claims)
        return True, dict(new_claim)


def claim_many(machine, msg_ids, ttl, by, state_dir):
    """Claim a whole batch: one lock hold, per-id results.

    Returns {"acquired": [ids newly claimed by this call],
             "blocked": {id: existing-claim-info for ids held by others}}.
    Expired claims are pruned once for the whole batch. A duplicate id in
    the input is claimed once (reported once).
    """
    now = time.time()
    acquired, blocked = [], {}
    seen = set()
    with _locked_claims(state_dir) as claims:
        dirty = False
        for k in [k for k, v in claims.items()
                  if now - float(v.get("claimed_at", 0)) >= ttl]:
            del claims[k]
            dirty = True
        for msg_id in msg_ids:
            if msg_id in seen:
                continue
            seen.add(msg_id)
            key = "%s:%s" % (machine, msg_id)
            existing = claims.get(key)
            if existing:
                age = now - float(existing.get("claimed_at", 0))
                if age < ttl:
                    info = dict(existing)
                    info["age_sec"] = round(age, 1)
                    blocked[msg_id] = info
                    continue
                del claims[key]
                dirty = True
            claims[key] = {"claimed_at": now, "by": by}
            acquired.append(msg_id)
            dirty = True
        if dirty:
            _write_claims(state_dir, claims)
    return {"acquired": acquired, "blocked": blocked}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--machine", required=True)
    ap.add_argument("--msg-id", default=None)
    ap.add_argument("--msg-ids", default=None,
                    help="comma-separated msg ids for a batch claim")
    ap.add_argument("--ttl", type=int, default=DEFAULT_TTL)
    ap.add_argument("--by", default="unknown")
    ap.add_argument("--state-dir", default=None)
    args = ap.parse_args()
    try:
        common.validate_machine(args.machine)
    except ValueError as e:
        print(json.dumps({"claimed": False, "error": str(e)}, ensure_ascii=False))
        return 2
    if bool(args.msg_id) == bool(args.msg_ids):
        print(json.dumps({"claimed": False,
                          "error": "exactly one of --msg-id / --msg-ids is required"},
                         ensure_ascii=False))
        return 2
    if args.ttl <= 0:
        print(json.dumps({"claimed": False, "error": "--ttl must be positive"},
                         ensure_ascii=False))
        return 2
    state_dir = args.state_dir or common.STATE_DIR
    if args.msg_ids is not None:
        ids = [x.strip() for x in args.msg_ids.split(",") if x.strip()]
        if not ids:
            print(json.dumps({"claimed": False, "error": "empty --msg-ids"},
                             ensure_ascii=False))
            return 2
        try:
            res = claim_many(args.machine, ids, args.ttl, args.by, state_dir)
        except Exception as e:
            print(json.dumps({"claimed": False,
                              "error": "claim failed: %s: %s" % (type(e).__name__, e)},
                             ensure_ascii=False))
            return 2
        out = {"machine": args.machine, "by": args.by,
               "acquired": res["acquired"], "blocked": res["blocked"]}
        if res["acquired"] and not res["blocked"]:
            out["claimed"] = True
            print(json.dumps(out, ensure_ascii=False))
            return 0
        if not res["acquired"] and res["blocked"]:
            out["claimed"] = False
            print(json.dumps(out, ensure_ascii=False))
            return 1
        out["claimed"] = "partial"
        print(json.dumps(out, ensure_ascii=False))
        return 3
    if not args.msg_id.strip():
        print(json.dumps({"claimed": False, "error": "empty --msg-id"},
                         ensure_ascii=False))
        return 2
    try:
        acquired, info = claim(args.machine, args.msg_id, args.ttl,
                               args.by, state_dir)
    except Exception as e:
        print(json.dumps({"claimed": False,
                          "error": "claim failed: %s: %s" % (type(e).__name__, e)},
                         ensure_ascii=False))
        return 2
    if acquired:
        print(json.dumps({"claimed": True, "machine": args.machine,
                          "msg_id": args.msg_id, "by": args.by,
                          "claimed_at": info["claimed_at"]}, ensure_ascii=False))
        return 0
    print(json.dumps({"claimed": False, "machine": args.machine,
                      "msg_id": args.msg_id, "existing": info}, ensure_ascii=False))
    return 1


if __name__ == "__main__":
    sys.exit(main())
