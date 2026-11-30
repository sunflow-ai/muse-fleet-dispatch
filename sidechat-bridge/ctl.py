"""Control commands for one machine via the web-auto daemon (all on 252, one ssh call each).

Usage:
  ctl.py status --machine M
      -> GET /api/status; prints the daemon's JSON (busy/logged_in/is_locked/...).
  ctl.py click --machine M --text "按钮文本" [--wait 180]
      -> POST /api/click, then VERIFY the click's effect: poll history for
         up to 15s for a real user bubble matching the button text. The
         daemon's click success only means "element found and clicked"
         (2026-11-15: a click returned 200 but the web UI produced no user
         bubble and no reply). If no bubble appears, fall back to sending
         the button text as a chat message via send.py (the result gains
         "fallback": "send"). With --wait, polls history until the machine's
         follow-up reply appears (or the timeout) and returns it.
  ctl.py interrupt --machine M
      -> POST /api/interrupt; stops the current generation + stream.
  ctl.py wait --machine M --after-msg-id ID [--timeout 180]
      -> polls history until a new assistant message appears after ID
         (and generating=false), or the timeout.

All output is a single JSON object on stdout.
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, __file__.rsplit("/", 1)[0])
import common  # noqa: E402

# Click verification window: how long to wait for the click's user bubble,
# and how often to poll history. Module constants so tests can shrink them.
VERIFY_TIMEOUT_SEC = 15
VERIFY_INTERVAL_SEC = 2
# Timeout for the send.py fallback (its own ssh margin is timeout+60).
SEND_FALLBACK_TIMEOUT_SEC = 300

BASE_SNIPPET = '''
import json, os, time, urllib.request, urllib.error, urllib.parse

BASE = __BASE__

def daemon_headers():
    # bearer token：读 252 令牌文件（ssh 会话不带环境变量，os.environ 不可靠；
    # 文件不存在/读失败时返回空字典，daemon 未强制时仍可工作）
    try:
        with open(os.path.expanduser("~/.config/web-auto/token")) as f:
            tok = f.read().strip()
    except Exception:
        tok = ""
    return {"Authorization": "Bearer " + tok} if tok else {}

def api(method, path, body=None, timeout=15):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data else {}
    headers.update(daemon_headers())
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        try:
            detail = e.read().decode("utf-8", "replace")[:500]
        except Exception:
            detail = ""
        return e.code, {"error": detail}
    except Exception as e:
        return 0, {"error": "%s: %s" % (type(e).__name__, e)}

def get_messages(machine, limit=10):
    q = urllib.parse.urlencode({"machine_id": machine, "limit": limit})
    status, res = api("GET", "/api/messages?" + q)
    return res

def wait_for_reply(machine, after_id, timeout):
    """Poll until a new assistant message appears after after_id with
    generating=false. Returns (message_or_None, version, last_msg_id)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        hist = get_messages(machine, limit=10)
        msgs = hist.get("messages") or []
        if not hist.get("generating") and msgs:
            idx = None
            for i, m in enumerate(msgs):
                if m.get("id") == after_id:
                    idx = i
                    break
            start = idx + 1 if idx is not None else 0
            for m in msgs[start:]:
                mid = m.get("id") or ""
                if mid.startswith("s-") or mid == "live-streaming":
                    continue
                if m.get("role") == "assistant" and (m.get("text") or m.get("buttons") or m.get("images")):
                    return m, hist.get("version"), msgs[-1].get("id")
        time.sleep(3)
    hist = get_messages(machine, limit=10)
    msgs = hist.get("messages") or []
    return None, hist.get("version"), (msgs[-1].get("id") if msgs else None)
'''


def run_script(script, timeout=120, machine=None):
    # Route to the daemon serving this machine (default 252 daemon when the
    # caller passes no machine, preserving the old behaviour).
    base = common.daemon_base(machine) if machine else common.DAEMON_BASE_DEFAULT
    script = script.replace("__BASE__", repr(base))
    ok, payload, raw_out, err = common.run_on_252(script, timeout=timeout)
    if not ok:
        return {"status": "failed",
                "error": "remote script produced no marker; stdout=%s stderr=%s"
                         % (raw_out[-800:], err[-800:])}
    try:
        return json.loads(payload)
    except Exception as e:
        return {"status": "failed", "error": "bad remote JSON: %s: %s" % (e, payload[:500])}


def emit(obj):
    print(json.dumps(obj, ensure_ascii=False))


_VERIFY_RELAY = None


def _load_verify_relay():
    """Load verify-relay.py (hyphenated filename: importlib, not import).
    Reuses its normalize() + fetch_histories() so click verification matches
    user text exactly the way the watchdog does. Cached after first load."""
    global _VERIFY_RELAY
    if _VERIFY_RELAY is None:
        import importlib.util
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "verify-relay.py")
        spec = importlib.util.spec_from_file_location("verify_relay", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _VERIFY_RELAY = mod
    return _VERIFY_RELAY


def fetch_history(machine):
    """Fetch recent history via verify-relay's fetch path (one ssh call).
    Returns the messages list, or None on fetch failure."""
    vr = _load_verify_relay()
    return vr.fetch_histories([machine]).get(machine)


def poll_for_bubble(machine, text, after_id=None, timeout=None, interval=None):
    """Poll history until a REAL user bubble matching `text` appears after
    `after_id` (the last message id before the click), or `timeout` seconds
    pass. Returns True iff the bubble appeared.

    Matching is verify-relay.normalize() on both sides (DOM prefix + emoji
    stripped, whitespace collapsed). Synthetic bubbles (id 's-...' /
    'live-streaming') never count: they are the daemon's optimistic
    synthesis, not proof the web UI accepted the click (2026-11-15: the
    daemon clicked the button and returned 200, yet no real bubble ever
    appeared). Only messages after after_id count, so an old identical
    message can't false-positive; if after_id is absent from the window
    (rotated out, or empty history), all messages are considered.
    """
    if timeout is None:
        timeout = VERIFY_TIMEOUT_SEC
    if interval is None:
        interval = VERIFY_INTERVAL_SEC
    vr = _load_verify_relay()
    want = vr.normalize(text)
    deadline = time.time() + timeout
    while True:
        try:
            msgs = fetch_history(machine)
        except Exception:
            msgs = None
        if msgs:
            start = 0
            if after_id is not None:
                for i, m in enumerate(msgs):
                    if m.get("id") == after_id:
                        start = i + 1
                        break
            for m in msgs[start:]:
                mid = m.get("id") or ""
                if mid.startswith("s-") or mid == "live-streaming":
                    continue
                if m.get("role") == "user" and vr.normalize(m.get("text") or "") == want:
                    return True
        if time.time() >= deadline:
            return False
        time.sleep(interval)


def send_fallback(machine, text, timeout=None):
    """Send `text` as a chat message via send.py (subprocess). Used when a
    click produced no user bubble: the button tap still has to reach the
    machine. Returns send.py's parsed JSON (a failure dict on transport
    failure). Does NOT advance any cursor (send.py never does)."""
    if timeout is None:
        timeout = SEND_FALLBACK_TIMEOUT_SEC
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(prefix="ctl-click-fallback-", suffix=".txt")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        send_py = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "send.py")
        proc = subprocess.run(
            [sys.executable, send_py, "--machine", machine,
             "--text-file", tmp, "--timeout", str(timeout)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=timeout + 100)
        try:
            return json.loads(proc.stdout.decode("utf-8", "replace"))
        except Exception:
            return {"status": "failed",
                    "error": "bad send.py JSON: %s"
                             % proc.stdout.decode("utf-8", "replace")[:300]}
    except subprocess.TimeoutExpired:
        return {"status": "failed",
                "error": "send fallback timed out after %ds" % (timeout + 100)}
    except Exception as e:
        return {"status": "failed",
                "error": "send fallback failed: %s: %s" % (type(e).__name__, e)}
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def cmd_status(args):
    common.validate_machine(args.machine)
    script = BASE_SNIPPET + '''
status, res = api("GET", "/api/status?" + urllib.parse.urlencode({"machine_id": __MACHINE__}))
print("ZZMARK")
print(json.dumps({"status": "ok" if status == 200 else "failed", "http": status, "result": res}, ensure_ascii=False))
'''.replace("__MACHINE__", repr(args.machine))
    emit(run_script(script, machine=args.machine))


def cmd_interrupt(args):
    common.validate_machine(args.machine)
    script = BASE_SNIPPET + '''
status, res = api("POST", "/api/interrupt", {"machine_id": __MACHINE__})
print("ZZMARK")
print(json.dumps({"status": "ok" if status == 200 else "failed", "http": status, "result": res}, ensure_ascii=False))
'''.replace("__MACHINE__", repr(args.machine))
    emit(run_script(script, machine=args.machine))


def cmd_click(args):
    common.validate_machine(args.machine)
    cid = args.client_msg_id or common.new_client_msg_id()
    # Step 1: the click itself (one ssh). The remote script also captures
    # last0 (last message id before the click) as the anchor for the
    # verification poll and the --wait logic. The /api/click call gets a
    # 45s timeout (design §2.2.2, frozen): the daemon's click budget is
    # 18s queue + 5s lock + ~3s click + 10s verify = 36s, and the old
    # 15s default cut off worst-case clicks while the daemon still
    # executed them (A1 review P1-3). Other api() calls keep 15s.
    script = BASE_SNIPPET + '''
MACHINE = __MACHINE__
TEXT = __TEXT__
CID = __CID__
hist0 = get_messages(MACHINE, limit=5)
msgs0 = hist0.get("messages") or []
last0 = msgs0[-1].get("id") if msgs0 else None
status, res = api("POST", "/api/click", {"machine_id": MACHINE, "text": TEXT, "client_msg_id": CID}, timeout=45)
print("ZZMARK")
print(json.dumps({"status": "ok" if status == 200 else "failed", "http": status, "result": res,
                  "client_msg_id": CID, "reply": None, "version": None, "last_msg_id": None,
                  "last0": last0}, ensure_ascii=False))
'''.replace("__MACHINE__", repr(args.machine)).replace("__TEXT__", repr(args.text))
    script = script.replace("__CID__", repr(cid))
    out = run_script(script, timeout=120, machine=args.machine)
    if not isinstance(out, dict) or out.get("status") != "ok":
        # Click failed (daemon 404/504, transport failure, ...): report as
        # before; no verification, no fallback, no wait. last0 is internal
        # (not part of the historical output shape): strip it.
        if isinstance(out, dict):
            out.pop("last0", None)
        emit(out)
        return
    last0 = out.pop("last0", None)
    # Step 2: verify the click's effect. The daemon's 200 only means
    # "element found and clicked" — the web UI may still produce no user
    # bubble and no reply (2026-11-15 incident on one machine).
    if not poll_for_bubble(args.machine, args.text, after_id=last0):
        # Step 3: no bubble within the window -> send the button text as a
        # chat message so the tap still reaches the machine.
        send_out = send_fallback(args.machine, args.text)
        if send_out.get("status") != "delivered":
            emit({"status": "failed", "http": out.get("http"),
                  "result": out.get("result"), "client_msg_id": cid,
                  "reply": None, "version": None, "last_msg_id": None,
                  "fallback": "send-failed",
                  "error": "click produced no user bubble and send fallback "
                           "failed: %s"
                           % (send_out.get("error") or send_out.get("status"))})
            return
        out["fallback"] = "send"
    # Step 4: --wait (unchanged semantics: wait for the follow-up reply
    # after the click). Runs after verification/fallback either way.
    if args.wait > 0:
        wait_script = BASE_SNIPPET + '''
msg, version, last_id = wait_for_reply(__MACHINE__, __AFTER__, __TIMEOUT__)
print("ZZMARK")
print(json.dumps({"status": "ok", "reply": msg, "version": version, "last_msg_id": last_id}, ensure_ascii=False))
'''.replace("__MACHINE__", repr(args.machine)).replace("__AFTER__", repr(last0))
        wait_script = wait_script.replace("__TIMEOUT__", str(args.wait))
        w = run_script(wait_script, timeout=args.wait + 120, machine=args.machine)
        if isinstance(w, dict) and w.get("status") == "ok":
            out["reply"] = w.get("reply")
            out["version"] = w.get("version")
            out["last_msg_id"] = w.get("last_msg_id")
            if w.get("reply") is None:
                out["wait"] = "timeout: no reply within %ds" % args.wait
        else:
            out["wait"] = "wait failed: %s" % (w.get("error") if isinstance(w, dict) else w)
    emit(out)


def cmd_wait(args):
    common.validate_machine(args.machine)
    script = BASE_SNIPPET + '''
msg, version, last_id = wait_for_reply(__MACHINE__, __AFTER__, __TIMEOUT__)
print("ZZMARK")
print(json.dumps({"status": "ok", "reply": msg, "version": version, "last_msg_id": last_id}, ensure_ascii=False))
'''.replace("__MACHINE__", repr(args.machine)).replace("__AFTER__", repr(args.after_msg_id))
    script = script.replace("__TIMEOUT__", str(args.timeout))
    emit(run_script(script, timeout=args.timeout + 120, machine=args.machine))


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("status")
    p.add_argument("--machine", required=True)
    p = sub.add_parser("click")
    p.add_argument("--machine", required=True)
    p.add_argument("--text", required=True)
    p.add_argument("--client-msg-id", default=None)
    p.add_argument("--wait", type=int, default=0, help="seconds to wait for a follow-up reply (0 = don't wait)")
    p = sub.add_parser("interrupt")
    p.add_argument("--machine", required=True)
    p = sub.add_parser("wait")
    p.add_argument("--machine", required=True)
    p.add_argument("--after-msg-id", required=True)
    p.add_argument("--timeout", type=int, default=180)
    args = ap.parse_args()
    try:
        {"status": cmd_status, "click": cmd_click,
         "interrupt": cmd_interrupt, "wait": cmd_wait}[args.cmd](args)
    except ValueError as e:
        emit({"status": "failed", "error": str(e)})
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
