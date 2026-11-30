"""Fetch recent history for one machine (read-only).

Usage:
  history.py --machine M [--limit 20]

Prints one JSON object: {"machine":..., "generating":..., "version":...,
"messages":[{"id":...,"role":...,"text":...,"buttons":[...]}]}.
Messages are chronological (oldest first). Synthetic streaming bubbles
(id 's-...' / 'live-streaming') are filtered out.
"""
import argparse
import json
import sys

sys.path.insert(0, __file__.rsplit("/", 1)[0])
import common  # noqa: E402

ON_252_SCRIPT = '''
import json, os, urllib.request, urllib.parse

BASE = __BASE__
MACHINE = __MACHINE__
LIMIT = __LIMIT__

def daemon_headers():
    # bearer token：读 252 令牌文件（ssh 会话不带环境变量，os.environ 不可靠；
    # 文件不存在/读失败时返回空字典，daemon 未强制时仍可工作）
    try:
        with open(os.path.expanduser("~/.config/web-auto/token")) as f:
            tok = f.read().strip()
    except Exception:
        tok = ""
    return {"Authorization": "Bearer " + tok} if tok else {}

q = urllib.parse.urlencode({"machine_id": MACHINE, "limit": LIMIT})
try:
    req = urllib.request.Request(BASE + "/api/messages?" + q, headers=daemon_headers())
    with urllib.request.urlopen(req, timeout=15) as r:
        d = json.load(r)
except Exception as e:
    d = {"success": False, "error": "%s: %s" % (type(e).__name__, e)}
print("ZZMARK")
print(json.dumps(d, ensure_ascii=False))
'''


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--machine", required=True)
    ap.add_argument("--limit", type=int, default=20)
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
    script = script.replace("__BASE__", repr(common.daemon_base(args.machine)))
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
