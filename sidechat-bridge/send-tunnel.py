"""Send a message to a machine via an explicit daemon base URL (e.g. a
252-local SSH tunnel port). Persistent replacement for the old
/tmp/*-send-tunnel.py copies that /tmp cleanup kept eating.

Usage:
  send-tunnel.py --machine M --base http://127.0.0.1:8923 --text-file FILE
                 [--timeout 300]

Same output shape and verdict rules as send.py; only the daemon base
differs. BASE is passed through repr() so ssh252's argument handling
cannot strip its quotes.
"""
import argparse
import json
import sys

sys.path.insert(0, __file__.rsplit("/", 1)[0])
import common  # noqa: E402
from send import (  # noqa: E402
    ON_252_SCRIPT,
    find_pre_prompt_assistant_text,
    find_reply_after,
    _norm_text,
)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--machine", required=True)
    ap.add_argument("--base", required=True)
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
    script = script.replace("__BASE__", repr(args.base))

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
        out["status"] = "delivered"
        out["full_text"] = reply.get("text") or out["full_text"]
        out["buttons"] = reply.get("buttons") or out["buttons"]
        out["images"] = reply.get("images") or out["images"]
        out["files"] = reply.get("files") or out["files"]
        out["error"] = None
        if res.get("outcome") != "done" and generating:
            out["partial_possible"] = True
    elif res.get("outcome") == "done" and (res.get("full_text") or res.get("buttons")):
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
