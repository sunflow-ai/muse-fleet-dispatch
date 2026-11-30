"""Fetch recent history for one machine via an explicit daemon base URL
(e.g. a 252-local SSH tunnel port). Persistent replacement for the old
/tmp/*-history-tunnel.py copies that /tmp cleanup kept eating.

Usage:
  history-tunnel.py --machine M --base http://127.0.0.1:8923 [--limit 10]

Same output shape as history.py. BASE is passed through repr() so the
double-quote stripping in ssh252's argument handling cannot break it.
"""
import argparse
import json
import sys

sys.path.insert(0, __file__.rsplit("/", 1)[0])
import common  # noqa: E402
from history import ON_252_SCRIPT  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--machine", required=True)
    ap.add_argument("--base", required=True)
    ap.add_argument("--limit", type=int, default=10)
    args = ap.parse_args()
    try:
        common.validate_machine(args.machine)
    except ValueError as e:
        print(json.dumps({"error": str(e)}, ensure_ascii=False))
        return 1
    if not 1 <= args.limit <= 50:
        print(json.dumps({"error": "limit must be 1..50"}, ensure_ascii=False))
        return 1
    script = ON_252_SCRIPT.replace("__MACHINE__", repr(args.machine))
    script = script.replace("__LIMIT__", str(args.limit))
    script = script.replace("__BASE__", repr(args.base))
    try:
        ok, payload, raw_out, err = common.run_on_252(script, timeout=60)
    except Exception as e:
        print(json.dumps({"error": "ssh252 failed: %s: %s" % (type(e).__name__, e)},
                         ensure_ascii=False))
        return 1
    if not ok:
        print(json.dumps({"error": "remote script produced no marker; stdout=%s stderr=%s"
                                   % (raw_out[-800:], err[-800:])}, ensure_ascii=False))
        return 1
    try:
        d = json.loads(payload)
    except Exception as e:
        print(json.dumps({"error": "bad remote JSON: %s: %s" % (e, payload[:500])},
                         ensure_ascii=False))
        return 1
    if d.get("error") or not d.get("success", True):
        print(json.dumps({"error": d.get("error") or "fetch failed"}, ensure_ascii=False))
        return 1
    msgs = []
    for m in d.get("messages") or []:
        mid = m.get("id") or ""
        if mid.startswith("s-") or mid == "live-streaming":
            continue
        msgs.append({"id": m.get("id"), "role": m.get("role"),
                     "text": m.get("text") or "", "buttons": m.get("buttons") or []})
    print(json.dumps({"machine": args.machine, "generating": d.get("generating"),
                      "version": d.get("version"), "messages": msgs}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
