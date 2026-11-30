"""Reply watchdog: verify side-chat assistant messages actually came from the machine.

Companion to verify-relay.py, which checks the user-message direction (did the
user's words reach the machine?). This script checks the reply direction: every
assistant message shown in a machine's side chat must match text the machine
itself produced in its DOM history. Anything else is the relay agent speaking
in its own voice (2026-11-15: one relay self-answered "最近产出素材正常吗"
with Athena's knowledge, seq 254118/254119; and appended its own note about
images not transferring, seq 254385 -- neither is in the DOM).

Usage:
  verify-replies.py --input ../state/reply-check-input.json [--min-age 120] [--max-age 1800]
  verify-replies.py --mark-corrected <machine> <seq>   # record a seq as corrected

Input JSON: {"<machine>": [{"seq": int, "text": str, "ts": int(ms)}, ...]}
  (seq = the side-chat message's global seq; ts = occurred_at_ms)

Output JSON: {"misses": [...], "verified": [...], "skipped_young": [...],
              "skipped_stale": [...], "skipped_transcript": [...],
              "skipped_correction": [...], "skipped_ack": [...], "corrected": [...],
              "errors": {...}, "watermark": {...}}

Matching rules:
- DOM assistant text is normalized the same way as side-chat text: strip the
  "助手消息：" prefix, unwrap markdown links to their link text, unwrap
  l.meta.ai redirect URLs, strip bold markers, strip per-line list markers
  ("- " / "1. " / "• " -- the DOM render numbers lists the relay delivered as
  bullets), strip "[图片]" placeholders, strip emoji, collapse whitespace.
- Short side messages (<= 30 chars after normalize) must equal one normalized
  DOM assistant bubble exactly ("收到", "side chat 已联通").
- Long side messages are matched by sentence coverage against the DOM
  assistant blob (normalized DOM assistant bubbles joined in order, with
  short bubbles <15 chars dropped -- those are image captions like
  "三和人才市场" / "鹤岗" interleaved between fragments of one reply,
  which the consolidated side-chat message does not contain). The side
  text is split into sentences (>= 8 chars each); VERIFIED iff >= 75% of
  those characters appear in the blob. Exact substring is NOT required:
  the relay's delivered copy can legitimately drop small bits the DOM
  keeps (2026-11-15: one machine's reply -- DOM has
  "榜单在这：https://xbangdan.com/posts/" but the delivered copy has
  "榜单在这：" with no URL; coverage still ~93%). Self-answers score
  near 0% because their sentences appear nowhere in the DOM.
- Sentence coverage is whitespace-insensitive: both sides are compared
  with all whitespace removed, so a single space/newline difference
  cannot fail a whole long punctuation-free segment (2026-11-16:
  one machine, seq 262656, 249-char segment, coverage 0.57).
- The watchdog resend-delivery prefix ("上面那条是我自答的，不作数，
  这是 <M> 的原回复：") is stripped before the coverage/short judgement:
  it is relay-added wording, not machine speech (2026-11-16: one machine,
  seq 262143, coverage 0.625).
- Transcript messages ("以下是 <M> 最近 20 条对话记录...") are skipped: they
  are relay-compiled from DOM excerpts (truncated, relabelled) by design.
- Correction messages ("更正：...") are skipped: they are relay speech by
  design, posted only on the main agent's explicit instruction.
- Fixed confirmation sentences ("已转给<M>。", "这次没转过去，系统会补传。",
  "已点击。", "点击失败。", "已打断。", "打断失败。") are skipped: under the
  2026-11-15 "只转发不回话" protocol these are the only words the relay may
  say on its own. Exact match only -- a decorated ack is judged against the
  DOM like any other message. Skipping is safe: whether the forward itself
  happened is verified independently by verify-relay.py (user direction).
- Seqs listed in state/reply-corrected.json are reported as "corrected" and
  treated as verified for watermark purposes (a miss already corrected must
  not block the watermark forever, nor re-alert every run).
- Otherwise the same watermark discipline as verify-relay.py: the per-machine
  watermark (state/reply-watch.json, last_assistant_seq) advances only over a
  CONTIGUOUS verified prefix; misses and young messages block it.
"""
import argparse
import fcntl
import json
import os
import re
import sys
import time
import urllib.parse

sys.path.insert(0, __file__.rsplit("/", 1)[0])
import common  # noqa: E402
import reconcile  # noqa: E402

STATE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "state")
WATCH_FILE = os.path.join(STATE_DIR, "reply-watch.json")
CORRECTED_FILE = os.path.join(STATE_DIR, "reply-corrected.json")

PREFIX = "助手消息："
SHORT_LEN = 30        # <= this: exact single-bubble match
DROP_BUBBLE_LEN = 15  # DOM bubbles shorter than this are image captions

EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U00002B00-\U00002BFF"
    "\U0000FE00-\U0000FE0F\U0001F1E6-\U0001F1FF\U0000200D\U0001F900-\U0001F9FF]"
)
LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")
WIDGET_RE = re.compile(r"\[\[hatch_widget:[^\]]+\]\]")
LMETA_RE = re.compile(r"https://l\.meta\.ai/\?u=([^&\s\)]+)")
LIST_MARKER_RE = re.compile(r"^(?:[-•]|\d+[.)])\s+")


def _unwrap_lmeta(m):
    try:
        return urllib.parse.unquote(m.group(1))
    except Exception:
        return m.group(0)


def normalize(text):
    """Normalize DOM and side-chat reply text onto the same footing."""
    if text.startswith(PREFIX):
        text = text[len(PREFIX):]
    text = LMETA_RE.sub(_unwrap_lmeta, text)
    text = LINK_RE.sub(r"\1", text)
    text = WIDGET_RE.sub("", text)  # options/buttons widgets are UI, not words
    text = text.replace("**", "").replace("[图片]", "")
    lines = []
    for ln in text.split("\n"):
        lines.append(LIST_MARKER_RE.sub("", ln.strip()))
    text = " ".join(lines)
    text = EMOJI_RE.sub("", text)
    return re.sub(r"\s+", " ", text).strip()


def load_json(path, default):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_json(path, data):
    """Atomic write under a per-file lock (2026-11-16 hardening, finding
    F8): same rationale as verify-relay.save_watch -- overlapping watchdog
    runs must not lose each other's watermark/corrected updates. The lock
    file is separate from the data file (common.locked_cursor pattern)."""
    os.makedirs(STATE_DIR, exist_ok=True)
    fd = os.open(path + ".lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(fd)


def fetch_histories(machines):
    """One ssh call; returns {machine: messages-list} (None on error)."""
    requests = [{"machine_id": m, "since_version": None} for m in machines]
    script = reconcile.ON_252_SCRIPT.replace("__REQUESTS_JSON__", repr(requests))
    ok, payload, raw_out, err = common.run_on_252(script, timeout=120)
    if not ok:
        raise RuntimeError("no marker; stdout=%s stderr=%s" % (raw_out[-400:], err[-400:]))
    results = json.loads(payload)
    out = {}
    for m in machines:
        res = results.get(m) or {}
        if res.get("error") or not res.get("success", True):
            out[m] = None
        else:
            out[m] = res.get("messages") or []
    return out


SENTENCE_MIN = 8       # segments shorter than this carry no evidence
COVERAGE_MIN = 0.75     # fraction of sentence chars that must appear in DOM


def sentence_coverage(text, blob):
    """Fraction of the side text's sentence chars found in the DOM blob.

    Whitespace-insensitive: both sides are compared with all whitespace
    removed, so a single space/newline difference (DOM paragraph break vs
    the relay's collapsed copy) cannot fail a whole long punctuation-free
    segment (2026-11-16: one machine, seq 262656 -- one 249-char segment,
    coverage 0.57 -> false miss). Content still has to match verbatim:
    a changed character still fails its segment.
    """
    text_ns = re.sub(r"\s+", "", text)
    blob_ns = re.sub(r"\s+", "", blob)
    if text_ns in blob_ns:
        return 1.0
    segments = [s for s in re.split(r"[。！？；]", text_ns)]
    segments = [s for s in segments if len(s) >= SENTENCE_MIN]
    if not segments:
        return 1.0 if text_ns in blob_ns else 0.0
    total = sum(len(s) for s in segments)
    matched = sum(len(s) for s in segments if s in blob_ns)
    return matched / total if total else 0.0


def is_transcript(text):
    return text.startswith("以下是 ") and "最近 20 条对话记录" in text[:60]


def is_correction(text):
    return text.startswith("更正：")


FIXED_ACKS = ("这次没转过去，系统会补传。", "已点击。", "点击失败。", "已打断。", "打断失败。")


def is_fixed_ack(text, machine):
    """Fixed confirmation sentences from the relay-by-design protocol
    (2026-11-15 18:20: 只转发不回话). Exact match only -- any extra word
    means the relay improvised and must be judged against the DOM."""
    if text == "已转给%s。" % machine:
        return True
    return text in FIXED_ACKS


def strip_resend_prefix(text, machine):
    """Strip the watchdog resend-delivery prefix from a side-chat reply
    before judging it against the DOM.

    When the watchdog resends a missed user message (verify-relay.py miss),
    the delivery instruction tells the relay to prefix the machine's real
    reply with "上面那条是我自答的，不作数，这是 <M> 的原回复：" -- words
    the relay added, not the machine. Without stripping, the prefix merges
    with the first sentence segment and drags coverage below threshold
    (2026-11-16: one machine, seq 262143, coverage 0.625 -> false miss).
    Exact per-machine match at the start only; anything else is left alone.
    """
    prefix = "上面那条是我自答的，不作数，这是%s的原回复：" % machine
    if text.startswith(prefix):
        return text[len(prefix):].lstrip()
    return text


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input")
    ap.add_argument("--min-age", type=int, default=120)
    ap.add_argument("--max-age", type=int, default=1800)
    ap.add_argument("--mark-corrected", nargs=2, metavar=("MACHINE", "SEQ"))
    args = ap.parse_args()

    if args.mark_corrected:
        machine, seq = args.mark_corrected[0], int(args.mark_corrected[1])
        common.validate_machine(machine)
        corrected = load_json(CORRECTED_FILE, {})
        seqs = sorted(set(corrected.get(machine, [])) | {seq})
        corrected[machine] = seqs
        save_json(CORRECTED_FILE, corrected)
        print(json.dumps({"marked": {"machine": machine, "seq": seq},
                          "corrected": corrected}, ensure_ascii=False))
        return 0

    if not args.input:
        ap.error("--input is required (or use --mark-corrected)")
    with open(args.input, encoding="utf-8") as f:
        inputs = json.load(f)
    machines = [m for m in inputs if inputs[m]]
    for m in machines:
        common.validate_machine(m)
    watch = load_json(WATCH_FILE, {})
    corrected = load_json(CORRECTED_FILE, {})
    now_ms = int(time.time() * 1000)

    try:
        histories = fetch_histories(machines)
    except Exception as e:
        print(json.dumps({"misses": [], "verified": [], "skipped_young": [],
                          "skipped_stale": [], "skipped_transcript": [],
                          "skipped_correction": [], "skipped_ack": [], "corrected": [],
                          "errors": {"_fetch": str(e)},
                          "watermark": watch}, ensure_ascii=False))
        return 1

    misses, verified, young, stale = [], [], [], []
    transcripts, corrections, acks, corrected_hits, errors = [], [], [], [], {}
    for m in machines:
        msgs = histories.get(m)
        if msgs is None:
            errors[m] = "history fetch failed"
            continue
        dom_asst = [normalize(x.get("text") or "")
                    for x in msgs if x.get("role") == "assistant"]
        dom_asst = [t for t in dom_asst if t]
        blob = " ".join(t for t in dom_asst if len(t) >= DROP_BUBBLE_LEN)
        items = sorted(inputs[m], key=lambda i: i["seq"])
        old_mark = watch.get(m, {}).get("last_assistant_seq", 0)
        new_mark = old_mark
        blocked = False
        corrected_seqs = set(corrected.get(m, []))
        for it in items:
            seq, raw, ts = it["seq"], it.get("text") or "", it.get("ts", 0)
            text = normalize(raw)
            age = (now_ms - ts) / 1000.0
            if seq in corrected_seqs:
                corrected_hits.append({"machine": m, "seq": seq})
                if not blocked:
                    new_mark = seq
                continue
            if is_transcript(raw):
                transcripts.append({"machine": m, "seq": seq})
                if not blocked:
                    new_mark = seq
                continue
            if is_correction(raw):
                corrections.append({"machine": m, "seq": seq})
                if not blocked:
                    new_mark = seq
                continue
            if is_fixed_ack(text, m):
                acks.append({"machine": m, "seq": seq})
                if not blocked:
                    new_mark = seq
                continue
            if age < args.min_age:
                young.append({"machine": m, "seq": seq})
                blocked = True
                continue
            if age > args.max_age:
                stale.append({"machine": m, "seq": seq})
                if not blocked:
                    new_mark = seq
                continue
            # Relay-added resend prefix is not machine speech: strip it
            # before judging (skip rules above already ran on the raw text).
            text = strip_resend_prefix(text, m)
            if not text:
                verified.append({"machine": m, "seq": seq})
                if not blocked:
                    new_mark = seq
                continue
            if len(text) <= SHORT_LEN:
                ok = text in dom_asst
                cov = 1.0 if ok else 0.0
            else:
                cov = sentence_coverage(text, blob)
                ok = cov >= COVERAGE_MIN
            if not ok:
                misses.append({"machine": m, "seq": seq, "text": raw,
                               "coverage": round(cov, 3)})
                blocked = True
                continue
            verified.append({"machine": m, "seq": seq})
            if not blocked:
                new_mark = seq
        entry = watch.get(m, {})
        entry["last_assistant_seq"] = new_mark
        watch[m] = entry
    save_json(WATCH_FILE, watch)
    print(json.dumps({"misses": misses, "verified": verified, "skipped_young": young,
                      "skipped_stale": stale, "skipped_transcript": transcripts,
                      "skipped_correction": corrections, "skipped_ack": acks,
                      "corrected": corrected_hits,
                      "errors": errors, "watermark": watch}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
