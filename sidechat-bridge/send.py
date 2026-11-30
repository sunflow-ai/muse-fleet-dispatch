"""Send a message to a machine via the web-auto daemon and wait for its reply.

Usage:
  send.py --machine agent-alpha --text "hello" [--client-msg-id ID] [--interrupt false]
          [--timeout 300]
  send.py --machine agent-alpha --text-file /path/to/message.txt [--timeout 300]

--text-file reads the message from a file (preferred: avoids shell quoting
issues with user text containing quotes, newlines, or special characters).

The script runs a small Python program ON 252 (via ssh252 stdin) that POSTs to
http://127.0.0.1:8920/api/chat, consumes the SSE stream, then fetches history for
reconciliation. Output is a single JSON object on stdout:

  {"status": "delivered"|"failed"|"empty",
   "machine": ..., "client_msg_id": ...,
   "full_text": ..., "buttons": [...], "images": [...], "files": [...],
   "version": ..., "last_msg_id": ..., "error": ...,
   "partial_possible": bool}

Rules (design.md §5):
- interrupt=false by default: queue in order, never interrupt a running generation.
- status==done does NOT prove a real reply: the verdict always comes from DOM
  history (the assistant message after our client_msg_id).
- On stream break / error, reconcile against history BEFORE reporting failure;
  never re-send without checking history first (would duplicate the user msg).
- Stream-trust branch cross-checks against DOM (2026-11-16 hardening, F5):
  when the stream says done but history shows no reply after our message, the
  stream's full_text is accepted ONLY if it differs from the last assistant
  message BEFORE our prompt; identical text means the daemon handed us the
  previous turn's reply (its 30s/timeout fallback grabs the latest assistant
  message with no turn check) and the verdict is "empty", not "delivered".
- This script does NOT advance the cursor: the caller delivers first, then
  advances via reconcile.py advance (design.md §6).
"""
import argparse
import json
import sys

sys.path.insert(0, __file__.rsplit("/", 1)[0])
import common  # noqa: E402

ON_252_SCRIPT = '''
import json, os, urllib.request, urllib.error

BASE = __BASE__
BODY = __BODY_JSON__
TIMEOUT = __TIMEOUT__

def daemon_headers():
    # bearer token：读 252 令牌文件（ssh 会话不带环境变量，os.environ 不可靠；
    # 文件不存在/读失败时返回空字典，daemon 未强制时仍可工作）
    try:
        with open(os.path.expanduser("~/.config/web-auto/token")) as f:
            tok = f.read().strip()
    except Exception:
        tok = ""
    return {"Authorization": "Bearer " + tok} if tok else {}

def get_messages(machine, limit=10):
    url = BASE + "/api/messages?machine_id=" + machine + "&limit=" + str(limit)
    req = urllib.request.Request(url, headers=daemon_headers())
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r)

def main():
    headers = {"Content-Type": "application/json"}
    headers.update(daemon_headers())
    req = urllib.request.Request(
        BASE + "/api/chat",
        data=json.dumps(BODY).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    full = ""
    buttons, images, files = [], [], []
    outcome = "unknown"
    error = None
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            for raw in r:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                try:
                    ev = json.loads(line[5:].strip())
                except Exception:
                    continue
                t = ev.get("type")
                if t == "delta":
                    full += ev.get("text", "")
                elif t == "done":
                    full = ev.get("full_text") or full
                    buttons = ev.get("buttons") or []
                    images = ev.get("images") or []
                    files = ev.get("files") or []
                    outcome = "done"
                    break
                elif t == "error":
                    error = ev.get("message", "stream error")
                    outcome = "error"
                    break
                elif t == "interrupted":
                    # daemon 明确告知流被打断（/api/interrupt 或新消息打断）：
                    # 不再等 EOF，直接终结；随后照旧走 history 对账。
                    outcome = "interrupted"
                    break
    except urllib.error.HTTPError as e:
        outcome = "http_error"
        try:
            detail = e.read().decode("utf-8", "replace")[:500]
        except Exception:
            detail = ""
        error = "HTTP %d: %s" % (e.code, detail)
    except Exception as e:
        outcome = "exception"
        error = "%s: %s" % (type(e).__name__, e)
    hist = None
    try:
        hist = get_messages(BODY["machine_id"], limit=10)
    except Exception as e:
        hist = {"error": str(e)}
    print("ZZMARK")
    print(json.dumps({"outcome": outcome, "error": error, "full_text": full,
                      "buttons": buttons, "images": images, "files": files,
                      "history": hist}, ensure_ascii=False))

main()
'''


def find_reply_after(history, client_msg_id):
    """Return (assistant_msg, version, last_msg_id, generating, user_found).

    The verdict comes from DOM history: the first assistant message after our
    user message (matched by client_msg_id). Synthetic streaming bubbles
    (id 's-...' / 'live-streaming') are never a verdict.
    user_found tells the caller whether our user message landed in history at
    all (False = the message may never have been sent, see Hark review §1).
    generating tells whether the machine is still generating (True + a
    non-done outcome = the reply may be partial).
    """
    if not isinstance(history, dict) or "messages" not in history:
        return None, None, None, False, False
    msgs = history.get("messages") or []
    version = history.get("version")
    last_id = msgs[-1].get("id") if msgs else None
    generating = bool(history.get("generating"))
    idx = None
    for i, m in enumerate(msgs):
        if m.get("role") == "user" and m.get("client_msg_id") == client_msg_id:
            idx = i
            break
    if idx is None:
        return None, version, last_id, generating, False
    for m in msgs[idx + 1:]:
        mid = m.get("id") or ""
        if mid.startswith("s-") or mid == "live-streaming":
            continue
        if m.get("role") == "assistant" and (m.get("text") or m.get("buttons") or m.get("images")):
            return m, version, last_id, generating, True
    return None, version, last_id, generating, True


def _norm_text(text):
    """Whitespace-collapsed text for stale comparisons (not the watchdog's
    full normalize: no emoji/prefix stripping needed for an equality check
    between two DOM/stream copies of the same message)."""
    import re
    return re.sub(r"\s+", " ", (text or "")).strip()


def find_pre_prompt_assistant_text(history, client_msg_id):
    """Normalized text of the last REAL assistant message BEFORE our user
    message (matched by client_msg_id), or None.

    Used to catch the daemon's stale-full_text fallback (2026-11-16
    hardening, finding F5): when a turn produces no stream content, the
    daemon's done event carries the latest assistant message in history
    regardless of turn (mesee_client/client.py: the 30s no-content
    fallback and the loop-end timeout fallback both call
    _get_latest_assistant_message() with no prompt-after check). If the
    stream's full_text is identical to the pre-prompt reply, it is the
    PREVIOUS turn's text, not this turn's.
    """
    if not isinstance(history, dict) or "messages" not in history:
        return None
    msgs = history.get("messages") or []
    idx = None
    for i, m in enumerate(msgs):
        if m.get("role") == "user" and m.get("client_msg_id") == client_msg_id:
            idx = i
            break
    if idx is None:
        return None
    for m in reversed(msgs[:idx]):
        mid = m.get("id") or ""
        if mid.startswith("s-") or mid == "live-streaming":
            continue
        if m.get("role") == "assistant" and (m.get("text") or "").strip():
            return _norm_text(m.get("text"))
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--machine", required=True)
    ap.add_argument("--text", default=None)
    ap.add_argument("--text-file", default=None)
    ap.add_argument("--client-msg-id", default=None)
    ap.add_argument("--interrupt", default="false", choices=["true", "false"])
    ap.add_argument("--timeout", type=int, default=300)
    args = ap.parse_args()

    try:
        common.validate_machine(args.machine)
    except ValueError as e:
        print(json.dumps({"status": "failed", "error": str(e)}, ensure_ascii=False))
        return 1
    if args.text_file:
        with open(args.text_file, encoding="utf-8") as f:
            text = f.read()
    elif args.text is not None:
        text = args.text
    else:
        print(json.dumps({"status": "failed", "error": "need --text or --text-file"},
                         ensure_ascii=False))
        return 1
    if not text.strip():
        print(json.dumps({"status": "failed", "error": "empty text"}, ensure_ascii=False))
        return 1

    cid = args.client_msg_id or common.new_client_msg_id()
    body = {
        "machine_id": args.machine,
        "text": text,
        "interrupt": args.interrupt == "true",
        "client_msg_id": cid,
        "timeout_sec": args.timeout,
    }
    script = ON_252_SCRIPT.replace("__BODY_JSON__", repr(body))
    script = script.replace("__TIMEOUT__", str(args.timeout))
    script = script.replace("__BASE__", repr(common.daemon_base(args.machine)))

    try:
        ok, payload, raw_out, err = common.run_on_252(script, timeout=args.timeout + 60)
    except Exception as e:
        print(json.dumps({"status": "failed", "machine": args.machine,
                          "client_msg_id": cid,
                          "error": "ssh252 failed: %s: %s" % (type(e).__name__, e)},
                         ensure_ascii=False))
        return 1
    if not ok:
        print(json.dumps({"status": "failed", "machine": args.machine,
                          "client_msg_id": cid,
                          "error": "remote script produced no marker; stdout=%s stderr=%s"
                                   % (raw_out[-800:], err[-800:])},
                         ensure_ascii=False))
        return 1
    try:
        res = json.loads(payload)
    except Exception as e:
        print(json.dumps({"status": "failed", "machine": args.machine,
                          "client_msg_id": cid,
                          "error": "bad remote JSON: %s: %s" % (e, payload[:500])},
                         ensure_ascii=False))
        return 1

    reply, version, last_id, generating, user_found = find_reply_after(res.get("history"), cid)
    out = {
        "status": None,
        "machine": args.machine,
        "client_msg_id": cid,
        "full_text": res.get("full_text") or "",
        "buttons": res.get("buttons") or [],
        "images": res.get("images") or [],
        "files": res.get("files") or [],
        "version": version,
        "last_msg_id": last_id,
        "reply_id": reply.get("id") if reply else None,
        "error": res.get("error"),
        "outcome": res.get("outcome"),
        "partial_possible": False,
    }
    if reply is not None:
        # DOM is the source of truth: prefer its text/buttons over the stream's.
        out["status"] = "delivered"
        out["full_text"] = reply.get("text") or out["full_text"]
        out["buttons"] = reply.get("buttons") or out["buttons"]
        out["images"] = reply.get("images") or out["images"]
        out["files"] = reply.get("files") or out["files"]
        out["error"] = None
        if res.get("outcome") != "done" and generating:
            # Stream broke mid-generation and the machine is still generating:
            # this reply may be only a part of what it will say.
            out["partial_possible"] = True
    elif res.get("outcome") == "done" and (res.get("full_text") or res.get("buttons")):
        # Stream said done with content but history hasn't caught up yet
        # (DOM scrape lag). Trust the stream -- UNLESS the stream's text is
        # byte-identical (modulo whitespace) to the reply BEFORE our prompt:
        # that is the daemon's stale fallback handing us the previous turn's
        # reply (finding F5; 2026-11-15 one machine got an old report this way).
        # A stale verdict is worse than none: the watchdog would deliver the
        # old text as the reply, and verify-replies would PASS it (it IS in
        # the DOM). Reject it; the reconcile hook delivers the real reply
        # when it arrives. The error says "发出了" so the relay still acks
        # "已转给<M>。" -- the user message did reach the machine.
        pre_text = find_pre_prompt_assistant_text(res.get("history"), cid)
        stream_text = _norm_text(res.get("full_text"))
        if pre_text and stream_text and stream_text == pre_text:
            out["status"] = "empty"
            out["error"] = ("发出了，但流回传的是上一轮的旧回复（stale full_text），"
                            "等对账投递真回复")
            out["full_text"] = ""
            out["buttons"] = []
        else:
            out["status"] = "delivered"
            out["error"] = None
    elif res.get("outcome") == "done":
        out["status"] = "empty"
        out["error"] = "stream ended (done) but no reply found in history"
    else:
        out["status"] = "failed"
        if not user_found:
            out["error"] = "消息可能没发出去（history 里找不到这条），请重发"
        elif res.get("outcome") == "interrupted":
            out["error"] = "被打断了，对方还没回"
        elif not out["error"]:
            out["error"] = "发出了，对方还没回 (outcome=%s)" % res.get("outcome")
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out["status"] == "delivered" else 1


if __name__ == "__main__":
    sys.exit(main())
