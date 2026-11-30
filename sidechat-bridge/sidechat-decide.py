"""Hook decision for sidechat-reconcile (extracted from sidechat-reconcile.sh
so the logic is unit-testable; the .sh is now a thin wrapper around this).

Usage:
  sidechat-decide.py <check-out.json> <woken-state.json> <dry 0|1>

Reads reconcile.py check output, decides wake/silent, prints one JSON object:
  {"action": "wake"|"silent", "reason": ..., "payload": {"deliveries": [...],
   "stuck": [...]}}  (payload only on wake)

Rules (2026-11-16 hardening):
- Delivery dedup key is the BATCH id (last NEW assistant message id), NOT
  version|last_msg_id (finding F2): version is a hash of the whole DOM
  message list, so any DOM change re-keyed the batch and defeated the
  10-minute re-wake dedup (34 same-batch re-wakes in the hook log, e.g.
  one machine 2026-11-16 13:47:27 + 13:49:27, same last_msg_id, versions
  4ac79e76... -> cd9abcea...). Falls back to last_msg_id when the check
  output predates batch_id.
- Stuck comes from reconcile.py's time-based `stuck` list (finding F1),
  NOT from `generating_rounds == 6`: round counting flagged every long
  generation (36/40 false positives). Stuck reports are deduped per
  machine+episode (episode = generating_since from the check output):
  one wake per episode, re-reported only after STUCK_REWAKE_SECS if the
  machine is still stuck.
- Same 10-minute re-wake window for deliveries (REWAKE_SECS=600).
- Dry run (dry=1) never writes the woken state file.
"""
import json
import os
import sys
import time

sys.path.insert(0, __file__.rsplit("/", 1)[0])
import common  # noqa: E402

# Side-chat ids come from machines.json (common.CHAT_IDS); machines
# without a chat_id never get a delivery (decide() uses .get()).
CHAT_IDS = common.CHAT_IDS
REWAKE_SECS = 600
STUCK_REWAKE_SECS = 600


def _load_woken(woken_path):
    if not os.path.exists(woken_path):
        return {}
    try:
        with open(woken_path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_woken(woken_path, woken):
    tmp = woken_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(woken, f, ensure_ascii=False)
    os.replace(tmp, woken_path)


def decide(check_data, woken, now=None, dry=False):
    """Pure decision over an already-loaded check dict + woken state.

    Mutates `woken` in place (callers persist it unless dry). Returns the
    decision dict. `now` is injectable for tests (epoch seconds).
    """
    if now is None:
        now = int(time.time())
    if not isinstance(check_data, dict):
        return {"action": "silent", "reason": "bad check json: not an object"}
    if check_data.get("error"):
        return {"action": "silent",
                "reason": "check error: %s" % str(check_data["error"])[:120]}

    machines = check_data.get("machines") or {}
    stuck_reported = woken.setdefault("stuck", {})
    if not isinstance(stuck_reported, dict):
        stuck_reported = woken["stuck"] = {}

    deliveries = []
    stuck = []
    for m, e in machines.items():
        if e.get("error"):
            continue
        new = e.get("new_messages") or []
        if new:
            # Batch identity: the last NEW assistant message id. Stable
            # across version churn and across later user messages (both
            # used to re-key the batch and defeat the dedup).
            batch_id = e.get("batch_id") or (new[-1].get("id")
                                             if new else None)
            key = batch_id or e.get("last_msg_id")
            prev = woken.get(m) or {}
            if prev.get("key") == key and now - int(prev.get("at", 0)) < REWAKE_SECS:
                pass  # same batch woken within 10 minutes: wait for delivery
            else:
                deliveries.append({
                    "machine": m,
                    "chat_id": CHAT_IDS.get(m),
                    "messages": new,
                    "version": e.get("version"),
                    "last_msg_id": e.get("last_msg_id"),
                    "batch_id": batch_id,
                    "gap_possible": bool(e.get("gap_possible")),
                })
                woken[m] = {"key": key, "at": now}
    for m in (check_data.get("stuck") or []):
        e = machines.get(m) or {}
        # Episode identity: generating_since is stable for one generating
        # episode and changes when a new generation starts. Fall back to
        # the current version when the check output predates it.
        episode = e.get("generating_since")
        if episode is None:
            episode = e.get("version")
        prev = stuck_reported.get(m) or {}
        if prev.get("episode") == episode and now - int(prev.get("at", 0)) < STUCK_REWAKE_SECS:
            continue  # same episode already reported: don't nag every round
        stuck.append(m)
        stuck_reported[m] = {"episode": episode, "at": now}

    if not deliveries and not stuck:
        return {"action": "silent", "reason": "no new sidechat messages"}
    reason = "sidechat: %d machine(s) with new replies" % len(deliveries)
    if stuck:
        reason += "; stuck: %s" % ",".join(stuck)
    return {"action": "wake", "reason": reason,
            "payload": {"deliveries": deliveries, "stuck": stuck}}


def main(argv):
    if len(argv) != 4:
        print(json.dumps({"action": "silent",
                          "reason": "usage: sidechat-decide.py <check-out> <woken-state> <dry>"}))
        return 0
    out_path, woken_path, dry = argv[1], argv[2], argv[3]
    try:
        with open(out_path, encoding="utf-8") as f:
            check_data = json.load(f)
    except Exception as e:
        print(json.dumps({"action": "silent", "reason": "bad check json: %s" % e}))
        return 0
    woken = _load_woken(woken_path)
    decision = decide(check_data, woken, dry=(dry == "1"))
    if decision["action"] == "wake" and dry != "1":
        _save_woken(woken_path, woken)
    print(json.dumps(decision, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
