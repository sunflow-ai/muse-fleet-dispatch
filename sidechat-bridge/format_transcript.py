#!/usr/bin/env python3
"""Format history.py JSON into a chat transcript. No rewriting, no cursor moves."""
import json
import sys

PREFIXES = ("你：", "用户消息：", "助手消息：")


def strip_prefix(text):
    for p in PREFIXES:
        if text.startswith(p):
            return text[len(p):]
    return text


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("history_json")
    ap.add_argument("--machine", default="agent-alpha")
    args = ap.parse_args()
    with open(args.history_json, encoding="utf-8") as f:
        data = json.load(f)
    msgs = data["messages"]
    lines = ["以下是 %s 最近 %d 条对话记录（更早的在面板上看）：" % (args.machine, len(msgs))]
    for m in msgs:
        text = strip_prefix(m["text"])
        if len(text) > 300:
            text = text[:300] + "…"
        label = "你：" if m["role"] == "user" else "%s：" % args.machine
        block = label + text
        buttons = m.get("buttons") or []
        if buttons:
            block += "\n[按钮：" + " / ".join(buttons) + "]"
        lines.append(block)
    print("\n\n".join(lines))


if __name__ == "__main__":
    main()
