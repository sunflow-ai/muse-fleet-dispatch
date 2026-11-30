"""Side-chat bridge shared helpers (runs on the Muse VM).

Bridge = the second manifestation of the web-auto daemon (see design.md §4).
All daemon calls go through ssh252 to 252 localhost (daemon binds 127.0.0.1:8920).

Cursor locking (Hark review 2026-11-15, fixed): the cursor file is read and
written by several processes (side-chat agents advancing after delivery, the
reconcile hook updating generating bookkeeping). Mutual exclusion MUST use a
dedicated per-machine .lock file held across the whole read-modify-write:
flocking the temp file before rename is useless (each writer has its own temp
file, so the locks never contend). All cursor writes go through locked_cursor().
"""
import contextlib
import fcntl
import json
import os
import subprocess
import tempfile
import uuid

BRIDGE_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = os.path.normpath(os.path.join(BRIDGE_DIR, "..", "state"))

# Machine configuration: machines.json next to this file (or the path in
# BRIDGE_MACHINES_JSON), see machines.example.json. Real deployments MUST
# create machines.json with their own machine ids, daemon addresses and
# side-chat ids. Without a config file the built-in placeholder fleet
# below is used, so the scripts and tests run out of the box; the
# placeholder addresses are TEST-NET documentation addresses and reach
# nothing. Single source of truth: reconcile/send/history/ctl all route
# through here.
#   machines: polled by reconcile.py, each has a side chat (chat_id).
#   extra_machines: addressable by send/history/ctl, but never iterated
#     by reconcile.py check -- they have no side chat and no cursor.
DEFAULT_CONFIG = {
    "daemon_base_default": "http://127.0.0.1:8920",
    "machines": {
        "agent-alpha": {
            "daemon_base": "http://127.0.0.1:8920",
            "chat_id": "00000000-0000-0000-0000-000000000000",
        },
        "agent-beta": {
            "daemon_base": "http://127.0.0.1:8920",
            "chat_id": "00000000-0000-0000-0000-000000000001",
        },
        "agent-gamma": {
            "daemon_base": "http://198.51.100.11:8920",
            "chat_id": "00000000-0000-0000-0000-000000000002",
        },
        "agent-delta": {
            "daemon_base": "http://198.51.100.12:8920",
            "chat_id": "00000000-0000-0000-0000-000000000003",
        },
    },
    "extra_machines": {
        "agent-epsilon": {"daemon_base": "http://198.51.100.13:8920"},
    },
}


def _load_config():
    path = os.environ.get("BRIDGE_MACHINES_JSON") or os.path.join(
        BRIDGE_DIR, "machines.json")
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
        if not isinstance(cfg, dict):
            return DEFAULT_CONFIG
        merged = dict(DEFAULT_CONFIG)
        merged.update(cfg)
        return merged
    except Exception:
        return DEFAULT_CONFIG


_CONFIG = _load_config()
DAEMON_BASE_DEFAULT = _CONFIG.get("daemon_base_default") or "http://127.0.0.1:8920"
_MACHINES_CFG = _CONFIG.get("machines") or {}
_EXTRA_CFG = _CONFIG.get("extra_machines") or {}
MACHINES = list(_MACHINES_CFG)
EXTRA_MACHINES = list(_EXTRA_CFG)
DAEMON_BASES = {}
for _name, _cfg in list(_MACHINES_CFG.items()) + list(_EXTRA_CFG.items()):
    if isinstance(_cfg, dict) and _cfg.get("daemon_base"):
        DAEMON_BASES[_name] = _cfg["daemon_base"]
# Side-chat ids, only for machines that have one (extra machines don't).
CHAT_IDS = {name: cfg["chat_id"] for name, cfg in _MACHINES_CFG.items()
            if isinstance(cfg, dict) and cfg.get("chat_id")}


def daemon_base(machine):
    """Base URL of the daemon serving `machine` (from 252's point of view)."""
    return DAEMON_BASES.get(machine, DAEMON_BASE_DEFAULT)
SSH252 = os.environ.get("BRIDGE_SSH252",
                        os.path.expanduser("~/workspace/bin/ssh252"))
MARKER = "ZZMARK"


def new_client_msg_id():
    return "sc-" + uuid.uuid4().hex[:16]


def cursor_path(machine):
    return os.path.join(STATE_DIR, "%s.cursor.json" % machine)


def lock_path(machine):
    return os.path.join(STATE_DIR, "%s.lock" % machine)


def default_cursor():
    return {
        "version": None,
        "last_msg_id": None,
        "last_client_msg_id": None,
        "delivered_at": None,
        "last_seen_generating": False,
        "generating_rounds": 0,
    }


def _read_cursor_file(machine):
    p = cursor_path(machine)
    if not os.path.exists(p):
        return default_cursor()
    with open(p, encoding="utf-8") as f:
        cur = json.load(f)
    d = default_cursor()
    d.update(cur)
    return d


def _write_cursor_file(machine, cursor):
    """Atomic write (temp file + rename). Callers must hold the machine lock."""
    os.makedirs(STATE_DIR, exist_ok=True)
    p = cursor_path(machine)
    fd, tmp = tempfile.mkstemp(dir=STATE_DIR, prefix=".%s." % machine, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(cursor, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_cursor(machine):
    """Unlocked snapshot read. Safe only for stale-tolerant uses (e.g. the
    since_version hint). Any read-modify-write MUST use locked_cursor()."""
    return _read_cursor_file(machine)


@contextlib.contextmanager
def locked_cursor(machine):
    """Hold the machine's .lock across a read-modify-write. The yielded dict
    is saved (atomic rename) on clean exit, still under the lock."""
    os.makedirs(STATE_DIR, exist_ok=True)
    fd = os.open(lock_path(machine), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        cur = _read_cursor_file(machine)
        yield cur
        _write_cursor_file(machine, cur)
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(fd)


def run_on_252(script, timeout=120):
    """Run a Python script on 252 via `ssh252 'python3'` (stdin).

    The ssh252 wrapper prints git-status header lines to stdout before the
    script's output, so the script must print MARKER on its own line before
    its JSON payload. Returns (ok, payload_str, raw_stdout, stderr):
      ok=True  -> payload_str is the text after MARKER
      ok=False -> payload_str is "" and raw_stdout/stderr carry the failure
    """
    proc = subprocess.run(
        [SSH252, "python3"],
        input=script.encode("utf-8"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
    )
    out = proc.stdout.decode("utf-8", "replace")
    err = proc.stderr.decode("utf-8", "replace")
    lines = out.split("\n")
    if MARKER in lines:
        idx = lines.index(MARKER)
        return True, "\n".join(lines[idx + 1:]).strip(), out, err
    return False, "", out, err


def validate_machine(machine):
    if machine not in MACHINES + EXTRA_MACHINES:
        raise ValueError("unknown machine: %s (expected one of %s)"
                         % (machine, MACHINES + EXTRA_MACHINES))
