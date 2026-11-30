"""Relay watchdog: verify side-chat user messages actually reached the machine.

The side-chat agent is a language model: no prompt can *guarantee* it relays
instead of self-answering (2026-11-15: two relays self-answered and the
messages never reached the machines). This script is the deterministic backstop:
it matches side-chat user messages against the machine's DOM history and reports
misses, so the caller can re-relay them.

Usage:
  verify-relay.py --input ../state/relay-check-input.json [--min-age 120] [--max-age 1800]
  verify-relay.py --mark-scanned <machine> <newest-seq> --floor <oldest-seq>

Input JSON: {"<machine>": [{"seq": int, "text": str, "ts": int(ms)}, ...]}
  (seq = the side-chat message's global seq; ts = occurred_at_ms)

Output JSON: {"misses": [...], "verified": [...], "skipped_young": [...],
              "skipped_stale": [...], "errors": {...}, "watermark": {...}}

Two watermarks (2026-11-23: split, see design.md §9.6):
- last_user_seq ("verified through"): advances only over a CONTIGUOUS
  verified prefix of user messages, as before. A miss or young message
  blocks it; misses never advance it (retried next run).
- last_scanned_seq ("scanned through"): advances when a scan has covered
  every side-chat message with seq <= its value, whether or not any user
  message was found there. This is what the watchdog pages back to.
  Before the split, the scan target WAS last_user_seq -- and an idle user
  channel (one machine: no side-chat user message for ~20h, user talks via
  the panel) left it stale while deliveries pushed the newest seq on,
  forcing an unbounded re-scan of already-checked history every round
  (2026-11-22: ~24k seq gap; 2026-11-23: same gap regrown). Splitting
  the two removes the growth at the root: the scan floor advances with
  every completed scan, the user watermark only when a user message is
  actually verified.

--mark-scanned advances last_scanned_seq after one completed scan:
  <newest-seq> = the largest seq among ALL messages read in this round's
  scan for that machine (any role); --floor = the smallest.
  Contiguity is ENFORCED here, not trusted to the caller: the scan must
  have reached at or below the previous last_scanned_seq (floor <= old),
  otherwise there is an unscanned hole and the advance is refused
  (exit 2, no write). The first mark (no previous value) is exempt: it
  is the one-time backfill, done by hand after a full scan back to the
  old last_user_seq. Monotonic: never moves backward, even when two
  watchdog runs overlap (load+modify+save runs under one lock).

Rules:
- A message is VERIFIED iff an equal user message (after stripping the DOM's
  "你：" / "用户消息：" prefix) appears in the machine's DOM history, matched
  in order (pointer-based subsequence match, so duplicate texts match in order).
- Messages younger than min_age seconds are SKIPPED (left for the next run):
  the relay agent needs time to start send.py; flagging them immediately would
  cause duplicate sends.
- Messages older than max_age seconds are SKIPPED as stale (too old to relay
  out of context) and the watermark advances past them.
- The per-machine watermark (state/relay-watch.json) advances only over a
  CONTIGUOUS verified prefix: a miss or young message blocks it, so nothing
  is silently skipped. Misses never advance the watermark (retried next run).
- DOM fetch failure for a machine -> error entry, watermark untouched.
"""
import argparse
import contextlib
import datetime
import fcntl
import json
import os
import re
import sys
import time

sys.path.insert(0, __file__.rsplit("/", 1)[0])
import common  # noqa: E402
import reconcile  # noqa: E402

STATE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "state")
WATCH_FILE = os.path.join(STATE_DIR, "relay-watch.json")
LIMIT = 50

PREFIXES = ("你：", "用户消息：")

# Emoji / pictograph ranges: the DOM scrape sometimes appends UI chrome to the
# user text (2026-11-15: DOM showed "...挖掘不够👍" while the outbox file and
# the side-chat transcript both have no 👍). Strip emoji on both sides before
# comparing, so scraper chrome never causes a false miss.
EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U00002B00-\U00002BFF"
    "\U0000FE00-\U0000FE0F\U0001F1E6-\U0001F1FF\U0000200D\U0001F900-\U0001F9FF]"
)


def normalize(text):
    """Strip DOM prefix + emoji, collapse whitespace. Both sides normalized."""
    text = strip_prefix(text)
    text = EMOJI_RE.sub("", text)
    return re.sub(r"\s+", " ", text).strip()


def strip_prefix(text):
    for p in PREFIXES:
        if text.startswith(p):
            return text[len(p):]
    return text


def load_watch():
    if not os.path.exists(WATCH_FILE):
        return {}
    with open(WATCH_FILE, encoding="utf-8") as f:
        return json.load(f)


def save_watch(watch):
    """Atomic watermark write under a dedicated lock (2026-11-16 hardening,
    finding F8): the watchdog cron's timeout (900s) exceeds its cadence
    (300s), so a run doing a补传 (send.py timeout 300s) can overlap the
    next run; two concurrent runs writing relay-watch.json without a lock
    lose each other's watermark updates. The lock file is separate from
    the data file (same pattern as common.locked_cursor)."""
    os.makedirs(STATE_DIR, exist_ok=True)
    fd = os.open(WATCH_FILE + ".lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        tmp = WATCH_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(watch, f, ensure_ascii=False, indent=2)
        os.replace(tmp, WATCH_FILE)
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(fd)


@contextlib.contextmanager
def locked_watch():
    """Hold the watch-file lock across load+modify+save (atomic update).

    save_watch() above only serializes the write itself: two overlapping
    runs could each load the pre-update file and the second save would
    silently drop the first run's watermark advance (lost update). The
    watchdog cron's timeout (900s) exceeds its cadence (300s), so overlap
    is real whenever a run does a 300s send.py补传. Holding one lock from
    load to save closes that race. On exception inside the block the file
    is left untouched (the save after yield is skipped).
    NOTE: do not call save_watch() inside this block -- it opens a second
    fd and re-locks the same file, which deadlocks (flock locks conflict
    even within one process across separate opens)."""
    os.makedirs(STATE_DIR, exist_ok=True)
    fd = os.open(WATCH_FILE + ".lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        watch = load_watch()
        yield watch
        tmp = WATCH_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(watch, f, ensure_ascii=False, indent=2)
        os.replace(tmp, WATCH_FILE)
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(fd)


def mark_scanned(machine, seq, floor):
    """Advance last_scanned_seq after one completed, contiguous scan.

    seq = largest seq among ALL messages read in this round's scan for
    the machine (any role); floor = smallest. Returns a result dict;
    raises ValueError (no write) when the scan did not reach the
    previous last_scanned_seq, i.e. there is an unscanned hole.
    Monotonic: a seq at or below the current value is a no-op.
    """
    common.validate_machine(machine)
    if floor > seq:
        raise ValueError(
            "refusing to mark scanned: floor %d is above newest seq %d "
            "(a scan's smallest seq cannot exceed its largest)"
            % (floor, seq))
    with locked_watch() as watch:
        entry = watch.get(machine, {})
        old = entry.get("last_scanned_seq", 0)
        if old and floor > old:
            if floor == old + 1:
                detail = ("scan floor %d is just above previous "
                          "last_scanned_seq %d (the scan did not touch it)"
                          % (floor, old))
            else:
                detail = ("scan floor %d is above previous "
                          "last_scanned_seq %d (unscanned hole %d..%d)"
                          % (floor, old, old + 1, floor - 1))
            raise ValueError("refusing to mark scanned: " + detail)
        if seq <= old:
            return {"machine": machine, "seq": seq, "advanced": False,
                    "last_scanned_seq": old, "watermark": watch}
        entry["last_scanned_seq"] = seq
        entry["last_scan_floor"] = floor
        entry["last_scan_at"] = (datetime.datetime.now(datetime.timezone.utc)
                                 .isoformat())
        watch[machine] = entry
        return {"machine": machine, "seq": seq, "advanced": True,
                "last_scanned_seq": seq, "watermark": watch}


def fetch_histories(machines):
    """One ssh call; returns {machine: messages-list} (empty list on error)."""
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


def main(argv=None):
    ap = argparse.ArgumentParser()
    grp = ap.add_mutually_exclusive_group()
    grp.add_argument("--input")
    grp.add_argument("--mark-scanned", nargs=2, metavar=("MACHINE", "SEQ"))
    ap.add_argument("--min-age", type=int, default=120)
    ap.add_argument("--max-age", type=int, default=1800)
    ap.add_argument("--floor", type=int, default=None)
    args = ap.parse_args(argv)

    if args.mark_scanned:
        if args.floor is None:
            ap.error("--mark-scanned requires --floor (smallest seq read)")
        machine = args.mark_scanned[0]
        try:
            seq = int(args.mark_scanned[1])
        except ValueError:
            print(json.dumps({"error": "SEQ must be an integer, got %r"
                              % args.mark_scanned[1]}, ensure_ascii=False))
            return 2
        try:
            result = mark_scanned(machine, seq, args.floor)
        except ValueError as e:
            print(json.dumps({"error": str(e)}, ensure_ascii=False))
            return 2
        print(json.dumps(result, ensure_ascii=False))
        return 0

    if not args.input:
        ap.error("--input is required (or use --mark-scanned)")

    with open(args.input, encoding="utf-8") as f:
        inputs = json.load(f)
    machines = [m for m in inputs if inputs[m]]
    for m in machines:
        common.validate_machine(m)
    now_ms = int(time.time() * 1000)

    try:
        histories = fetch_histories(machines)
    except Exception as e:
        print(json.dumps({"misses": [], "verified": [], "skipped_young": [],
                          "skipped_stale": [], "errors": {"_fetch": str(e)},
                          "watermark": load_watch()}, ensure_ascii=False))
        return 1

    misses, verified, young, stale, errors = [], [], [], [], {}
    computed_marks = {}
    for m in machines:
        msgs = histories.get(m)
        if msgs is None:
            errors[m] = "history fetch failed"
            continue
        dom_users = [normalize(x.get("text") or "")
                     for x in msgs if x.get("role") == "user"]
        items = sorted(inputs[m], key=lambda i: i["seq"])
        old_mark = load_watch().get(m, {}).get("last_user_seq", 0)
        new_mark = old_mark
        ptr = 0
        blocked = False
        for it in items:
            seq, text, ts = it["seq"], normalize(it.get("text") or ""), it.get("ts", 0)
            age = (now_ms - ts) / 1000.0
            if age < args.min_age:
                young.append({"machine": m, "seq": seq})
                blocked = True
                continue
            if age > args.max_age:
                stale.append({"machine": m, "seq": seq})
                if not blocked:
                    new_mark = seq
                continue
            found = None
            for j in range(ptr, len(dom_users)):
                if dom_users[j] == text:
                    found = j
                    break
            if found is None:
                misses.append({"machine": m, "seq": seq, "text": it.get("text") or ""})
                blocked = True
                continue
            ptr = found + 1
            verified.append({"machine": m, "seq": seq})
            if not blocked:
                new_mark = seq
        computed_marks[m] = new_mark
    # Merge under one lock against FRESH state: a concurrent run may have
    # advanced the watermark (or last_scanned_seq) while we were fetching
    # histories; max() keeps the higher value, and other keys (notably
    # last_scanned_seq) are preserved because we only touch last_user_seq.
    with locked_watch() as watch:
        for m, new_mark in computed_marks.items():
            entry = watch.get(m, {})
            entry["last_user_seq"] = max(entry.get("last_user_seq", 0), new_mark)
            watch[m] = entry
    print(json.dumps({"misses": misses, "verified": verified, "skipped_young": young,
                      "skipped_stale": stale, "errors": errors,
                      "watermark": watch}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
