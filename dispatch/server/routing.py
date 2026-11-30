# -*- coding: utf-8 -*-
"""Gateway routing + health-aware failover + tracing helpers (v2).

Implements design v2-design.md section 2.5 (gateway health-aware
auto-failover), section 2.6 (per-message tracing) and the frozen timeout
table (section 2.2.2).

BOUNDARY (hard, section 2.5): the gateway only chooses *which URL to
call*. It never starts, stops, restarts, or reconfigures tunnels,
Tailscale, the tunnel watchdog, or any daemon.

Routing table (contract C10): one table. ``machines.json`` carries a
``daemon_routes`` block per migrated machine (primary = Tailscale route,
fallback = SSH tunnel route). The built-in ``_DEFAULT_ROUTES`` below is
only a fallback for machines without the block; it holds the SAME
addresses. Failover SELECTS between the two routes; it never changes
them. controller-local machines (agent-alpha/agent-beta) have no fallback route.

Failover policy (frozen, section 2.5.1; per machine, independent):
- primary -> fallback: 2 consecutive probe failures on primary, OR
  1 probe failure + 1 request failure on primary.
- fallback -> primary: 3 consecutive probe successes on primary AND
  >=60s since the last switch.
- max 1 switch per 60s per machine; 3 switches within 10 minutes latches
  the current route for 30 minutes (``route_flapping``).
- epoch guard: if primary and fallback report *different* daemon epochs,
  the two routes reach different daemon instances -- failover is
  DISABLED, the router sticks to primary, and an alarm is logged.

Health probe (pre-A1 compatible): GET /api/health (3s). A 404 means the
daemon predates lane A1, so the probe falls back to GET /api/status as
the liveness signal (no epoch is available from /api/status, so the epoch
guard stays inert until A1 lands). Once A1 lands, the same probe
automatically starts using /api/health + epoch -- no config change is
needed (this is the clean switch).
"""

import hashlib
import json
import logging
import errno
import os
import secrets
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Dict, Optional, Tuple

logger = logging.getLogger("dispatch.routing")

# ---------------------------------------------------------------------------
# Frozen timeout table (v2-design.md section 2.2.2 / appendix A).
# Numbers are frozen; changing one requires updating the fault matrix.
# ---------------------------------------------------------------------------
CHAT_CONNECT_TIMEOUT = 5.0      # gateway -> daemon connect (/api/chat)
HISTORY_TIMEOUT = 12.0          # /api/messages (+1 retry on fallback route)
STATUS_TIMEOUT = 6.0            # /api/status, gateway (live) path
STATUS_TIMEOUT_TURNS = 2.0      # /api/status, turns path
CLICK_TIMEOUT = 45.0            # /api/click, both gateways (fixes N1)
INTERRUPT_TIMEOUT = 3.0         # /api/interrupt, /api/cancel
HEALTH_PROBE_TIMEOUT = 6.0      # /api/health probe (v2-resilience: 6s gives Tailscale WAN/DERP enough time)
HEALTH_PROBE_INTERVAL = 10.0    # probe cadence per route
TURN_STATE_TIMEOUT = 5.0        # GET /api/chat/{cid}
GATEWAY_HEARTBEAT_SEC = 15.0    # `: gw-ping` cadence to the panel
GATEWAY_WATCHDOG_SEC = 60.0     # no byte from daemon -> gateway_error
GENERATION_CAP_SEC = 900.0      # daemon-side safety cap; the gateway relies
                                # on it (plus the 60s silence watchdog) and
                                # does not add its own generation timer.
SCREENSHOT_TIMEOUT = 6.0        # /api/screenshot (unchanged)
READ_WAKEUP_SEC = 10.0          # socket read timeout on streaming responses.
                                # Purely a wake-up tick so reader threads can
                                # notice the stop flag; NOT a failure signal.

# Failover policy constants (section 2.5.1).
SWITCH_MIN_INTERVAL_S = 60.0
SWITCHBACK_MIN_INTERVAL_S = 60.0
SWITCHBACK_PROBE_SUCCESSES = 3
FLAP_WINDOW_S = 600.0
FLAP_MAX_SWITCHES = 3
FLAP_LATCH_S = 1800.0
PRIMARY_FAIL_PROBES = 2

# Poll-failure signal (section 2.7.2): the panel renders the "disconnected"
# banner at 5 consecutive history-poll failures; the gateway owns the count.
POLL_DOWN_THRESHOLD = 5

# routes.json freshness: the bridge treats the file as stale after 120s
# (section 2.5.4), so the router rewrites it at least every 60s.
ROUTES_FILE_MAX_AGE_S = 60.0

LOCAL_DAEMON_BASE = os.environ.get("LOCAL_DAEMON_BASE", "http://127.0.0.1:8920")

def _load_default_routes() -> Dict[str, Tuple[str, str]]:
    """从 machines.json 动态提取 (primary, fallback) 路由 (SSOT)，零硬编码 IP"""
    try:
        from . import machines
        return machines.get_daemon_routes()
    except Exception:
        return {}

# 动态加载 SSOT 默认路由字典与 Primary Bases
_DEFAULT_ROUTES = _load_default_routes()
PRIMARY_BASES = {mid: pair[0] for mid, pair in _DEFAULT_ROUTES.items()}

USER_AGENT = "Workbench-Gateway/2.0"

_ROUTES_FILE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "routes.json"
)

_direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _urlopen(req, timeout=None):
    """Direct connection, bypassing any HTTP proxy; test mocks win."""
    if hasattr(urllib.request.urlopen, "return_value") or hasattr(
        urllib.request.urlopen, "side_effect"
    ):
        return urllib.request.urlopen(req, timeout=timeout)
    return _direct_opener.open(req, timeout=timeout)


# ---------------------------------------------------------------------------
# Tracing (section 2.6)
# ---------------------------------------------------------------------------

def new_trace_id() -> str:
    """tr_ + 16 lowercase hex chars (frozen format, section 2.6.1)."""
    return "tr_" + secrets.token_hex(8)


def trace_id_for_turn(turn_id: str) -> str:
    """Stable per-turn trace id, format-compliant.

    The design says the turns worker uses ``tr_<turn_id suffix>``; turn-id
    suffixes are 12 hex chars, which cannot satisfy the frozen 16-hex
    format, so the id is derived deterministically (sha256, first 16 hex)
    instead. Same turn -> same trace id, every time.
    """
    digest = hashlib.sha256((turn_id or "").encode("utf-8")).hexdigest()
    return "tr_" + digest[:16]


def tfmt(trace_id: Optional[str], mid: Optional[str], msg: str) -> str:
    """Log-line fragment: ``[tr_...] [machine] message`` (section 2.6.2).

    The workbench logging format already supplies ``asctime level [name]``,
    so a full line reads e.g.
    ``2026-11-17 04:12:03 INFO [live_gateway] [tr_...] [agent-epsilon] ...``.
    """
    return f"[{trace_id or '-'}] [{mid or '-'}] {msg}"


# ---------------------------------------------------------------------------
# Daemon auth headers (contract C11: token file, reads cached 5 min)
# ---------------------------------------------------------------------------

_TOKEN_CACHE = {"path": None, "mtime": 0.0, "tok": "", "at": 0.0}
_TOKEN_TTL_S = 300.0


def daemon_headers() -> dict:
    """Bearer auth header for daemon calls (env var, else token file).

    The file read is cached (5-min TTL, contract C11) keyed by resolved
    path + mtime, so a HOME change or a token rotation is picked up
    immediately while the steady-state cost is one stat per call.
    """
    tok = os.environ.get("WEB_AUTO_TOKEN", "").strip()
    if tok:
        return {"Authorization": f"Bearer {tok}"}
    path = os.path.expanduser("~/.config/web-auto/token")
    now = time.time()
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        mtime = 0.0
    cache = _TOKEN_CACHE
    if (cache["path"] == path and cache["mtime"] == mtime
            and now - cache["at"] <= _TOKEN_TTL_S):
        tok = cache["tok"]
    else:
        try:
            with open(path) as f:
                tok = f.read().strip()
        except OSError:
            tok = ""
        cache.update({"path": path, "mtime": mtime, "tok": tok, "at": now})
    return {"Authorization": f"Bearer {tok}"} if tok else {}


def set_response_read_timeout(resp, secs: float) -> None:
    """Best-effort socket read timeout on a streaming urllib response.

    Used to bound reader wake-ups (READ_WAKEUP_SEC) and the turns-path
    stream watchdog. A no-op for mocked responses and anything without a
    real socket underneath; never raises.
    """
    try:
        sock = resp.fp.raw._sock  # noqa: SLF001 - CPython internals
        sock.settimeout(secs)
    except Exception:
        pass


def is_connect_failure(exc: Exception) -> bool:
    """True only if the failure proves the daemon never received the
    request (TCP connect refused / DNS failure / host unreachable).

    This is the reconciliation of design sections 2.5.2 ("retry once on
    the fallback route on connect failure") and 2.2.3 ("the gateway NEVER
    retries /api/chat POSTs"): a retry is safe only when the request
    provably never arrived. A *timeout* while awaiting response headers is
    NOT a connect failure -- the daemon sends /api/chat headers only
    after get_client, so on a cold start the POST is already in the
    daemon's hands when the 5s timer fires; retrying it would double-send
    against a pre-A1 daemon (which has no client_msg_id dedup). Timeouts
    therefore fail fast with a 502 and leave the retry to the client,
    which holds the cid (safe under A1's dedup/attach).
    """
    err = exc
    if isinstance(exc, urllib.error.HTTPError):
        return False  # the daemon answered
    if isinstance(exc, urllib.error.URLError):
        err = exc.reason
    if isinstance(err, (ConnectionRefusedError, socket.gaierror)):
        return True
    if isinstance(err, OSError) and err.errno in (
            errno.ECONNREFUSED, errno.EHOSTUNREACH, errno.ENETUNREACH,
            errno.EHOSTDOWN):
        return True
    return False


# ---------------------------------------------------------------------------
# Health probe
# ---------------------------------------------------------------------------

class ProbeResult:
    """Outcome of one route probe. ``epoch``/``build`` are None when the
    daemon predates /api/health (pre-A1: /api/status carries neither)."""

    __slots__ = ("ok", "epoch", "build")

    def __init__(self, ok: bool, epoch=None, build=None):
        self.ok = bool(ok)
        self.epoch = epoch
        self.build = build

    def __repr__(self):  # pragma: no cover - debugging aid
        return f"ProbeResult(ok={self.ok}, epoch={self.epoch!r})"


def _probe_route(base: str, timeout: float = HEALTH_PROBE_TIMEOUT) -> ProbeResult:
    """Probe one daemon route. /api/health first; a 404 means a pre-A1
    daemon, so /api/status is the liveness signal instead (a 200 means the
    daemon answers on this route -- logged_in is NOT consulted: /api/status
    fails optimistic, finding N4). Never touches Playwright."""
    try:
        req = urllib.request.Request(
            base + "/api/health",
            headers={"User-Agent": USER_AGENT, **daemon_headers()},
        )
        with _urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if isinstance(data, dict) and data.get("ok") is True:
                return ProbeResult(True, data.get("epoch"), data.get("build"))
            return ProbeResult(False)
    except urllib.error.HTTPError as e:
        if e.code != 404:
            return ProbeResult(False)
        # Pre-A1 daemon: no /api/health yet. Fall back to /api/status.
        try:
            req = urllib.request.Request(
                base + "/api/status",
                headers={"User-Agent": USER_AGENT, **daemon_headers()},
            )
            with _urlopen(req, timeout=timeout) as resp:
                json.loads(resp.read().decode("utf-8"))
            return ProbeResult(True)
        except Exception:
            return ProbeResult(False)
    except Exception:
        return ProbeResult(False)


# ---------------------------------------------------------------------------
# Router
# ---------------------------------------------------------------------------

class _RouteState:
    """Per-machine failover state (in-memory; a workbench restart resets
    to primary, which is the correct default -- section 2.5.1)."""

    __slots__ = (
        "current", "probe_fails_primary", "req_fails_primary",
        "probe_ok_primary", "last_switch_at", "switch_times",
        "flapping", "flap_until", "split_brain",
        "primary_epoch", "fallback_epoch",
        "primary_up", "fallback_up", "last_probe_at",
    )

    def __init__(self):
        self.current = "primary"
        self.probe_fails_primary = 0
        self.req_fails_primary = 0
        self.probe_ok_primary = 0
        self.last_switch_at = 0.0
        self.switch_times = []
        self.flapping = False
        self.flap_until = 0.0
        self.split_brain = False
        self.primary_epoch = None
        self.fallback_epoch = None
        self.primary_up = None  # None = never probed
        self.fallback_up = None
        self.last_probe_at = 0.0


class _PollState:
    """Per-machine consecutive history-poll failures (section 2.7.2)."""

    __slots__ = ("consecutive", "last_success_at", "last_failure_at")

    def __init__(self):
        self.consecutive = 0
        self.last_success_at = None
        self.last_failure_at = None


class Router:
    """Health-aware route selection for the daemon fleet (section 2.5.1).

    ``probe`` and ``clock`` are injectable for tests. The prober thread
    starts lazily on first use (``auto_probe=True``); tests use fresh
    Router instances with ``auto_probe=False`` or the disabled singleton.
    """

    def __init__(self, probe=None, clock=None, routes_path=None,
                 auto_probe=True):
        self._probe = probe or _probe_route
        self._clock = clock or time.time
        self.routes_path = routes_path if routes_path is not None else _ROUTES_FILE
        self._auto_probe = auto_probe
        self._lock = threading.RLock()
        self._states: Dict[str, _RouteState] = {}
        self._polls: Dict[str, _PollState] = {}
        self._prober_thread = None
        self._prober_stop = threading.Event()
        self._routes_file_dirty = True
        self._routes_file_written_at = 0.0

    # -- routing table ----------------------------------------------------

    def routes_for(self, mid) -> Tuple[str, Optional[str]]:
        """(primary, fallback|None) for a machine.

        machines.json ``daemon_routes`` is the SSOT; the built-in table is
        the fallback for machines without the block; unknown machines are
        controller-local (no fallback)."""
        raw = (mid or "").strip().lower()
        try:
            from . import machines

            m = machines.get_machine(raw)
            block = (m or {}).get("daemon_routes") or {}
            primary = block.get("primary")
            fallback = block.get("fallback")
            if isinstance(primary, str) and primary.startswith("http"):
                if isinstance(fallback, str) and fallback.startswith("http"):
                    return primary, fallback
                return primary, None
        except Exception as e:  # pragma: no cover - defensive
            logger.debug("routes_for(%s): machines.json read failed: %s", raw, e)
        if raw in _DEFAULT_ROUTES:
            return _DEFAULT_ROUTES[raw]
        return LOCAL_DAEMON_BASE, None

    def route_of_base(self, mid, base: str):
        """Which route a base URL is for this machine (or None)."""
        primary, fallback = self.routes_for(mid)
        if base == primary:
            return "primary"
        if fallback is not None and base == fallback:
            return "fallback"
        return None

    # -- route selection --------------------------------------------------

    def current_route(self, mid) -> str:
        with self._lock:
            return self._state(mid).current

    def get_daemon_base(self, mid) -> str:
        """The base URL to call for `mid` right now.

        Both routes probed down -> primary (best effort, fails visibly);
        otherwise the current route. Starts the prober thread lazily.
        """
        primary, fallback = self.routes_for(mid)
        if fallback is None:
            return primary
        self._maybe_start_prober()
        with self._lock:
            st = self._state(mid)
            if st.primary_up is False and st.fallback_up is False:
                return primary
            return primary if st.current == "primary" else fallback

    def other_base(self, mid):
        """The base URL of the route NOT currently selected (None for
        single-route machines). Used for one-shot retries, not switches."""
        primary, fallback = self.routes_for(mid)
        if fallback is None:
            return None
        with self._lock:
            return fallback if self._state(mid).current == "primary" else primary

    # -- signals ----------------------------------------------------------

    def record_probe(self, mid, route: str, ok: bool, epoch=None, build=None):
        """Active signal: one probe result for one route."""
        now = self._clock()
        with self._lock:
            st = self._state(mid)
            st.last_probe_at = now
            if route == "primary":
                st.primary_up = bool(ok)
                if ok:
                    st.probe_fails_primary = 0
                    st.req_fails_primary = 0
                    st.probe_ok_primary += 1
                    if epoch:
                        st.primary_epoch = epoch
                else:
                    st.probe_fails_primary += 1
                    st.probe_ok_primary = 0
            else:
                st.fallback_up = bool(ok)
                if ok and epoch:
                    st.fallback_epoch = epoch
            self._check_epoch_guard(mid, st)
            self._evaluate(mid, st, now)

    def record_request(self, mid, base: str, ok: bool):
        """Passive signal: one gateway->daemon request outcome.

        A failure on the current route counts as one failure signal; a
        success resets that route's consecutive-failure count to 0.
        """
        route = self.route_of_base(mid, base)
        if route is None:
            return
        now = self._clock()
        with self._lock:
            st = self._state(mid)
            if route != "primary":
                return  # only primary failures drive the switch policy
            if ok:
                st.probe_fails_primary = 0
                st.req_fails_primary = 0
            else:
                st.req_fails_primary += 1
            self._evaluate(mid, st, now)

    # -- policy -----------------------------------------------------------

    def _check_epoch_guard(self, mid, st: _RouteState):
        """Split-brain guard: two routes, two epochs -> failover disabled,
        stick to primary, alarm. Clears when the epochs agree again."""
        pe, fe = st.primary_epoch, st.fallback_epoch
        if pe and fe and pe != fe:
            if not st.split_brain:
                st.split_brain = True
                logger.error(
                    "[routing] SPLIT-BRAIN RISK %s: primary epoch %s != "
                    "fallback epoch %s, failover disabled",
                    mid, pe, fe,
                )
                if st.current != "primary":
                    self._switch(mid, st, "primary", self._clock(),
                                 "split-brain guard")
                else:
                    self._routes_file_dirty = True
        elif pe and fe and pe == fe and st.split_brain:
            st.split_brain = False
            logger.info("[routing] split-brain cleared for %s (epoch %s)",
                        mid, pe)
            self._routes_file_dirty = True

    def _evaluate(self, mid, st: _RouteState, now: float):
        if st.split_brain:
            return  # failover disabled by the epoch guard
        if st.flapping:
            if now < st.flap_until:
                return  # latched
            st.flapping = False  # 30 min of stability: auto-clear
            logger.info("[routing] flap latch cleared for %s", mid)
            self._routes_file_dirty = True
        _, fallback = self.routes_for(mid)
        if fallback is None:
            return  # single-route machine: nothing to switch to
        if now - st.last_switch_at < SWITCH_MIN_INTERVAL_S:
            return  # max 1 switch per 60s
        if st.current == "primary":
            if (st.probe_fails_primary >= PRIMARY_FAIL_PROBES
                    or (st.probe_fails_primary >= 1
                        and st.req_fails_primary >= 1)):
                self._switch(mid, st, "fallback", now,
                             f"primary unhealthy "
                             f"(probe_fails={st.probe_fails_primary}, "
                             f"req_fails={st.req_fails_primary})")
        else:
            if (st.probe_ok_primary >= SWITCHBACK_PROBE_SUCCESSES
                    and now - st.last_switch_at >= SWITCHBACK_MIN_INTERVAL_S):
                self._switch(mid, st, "primary", now,
                             f"primary recovered "
                             f"({st.probe_ok_primary} healthy probes)")

    def _switch(self, mid, st: _RouteState, to: str, now: float, reason: str):
        st.current = to
        st.last_switch_at = now
        st.probe_fails_primary = 0
        st.req_fails_primary = 0
        st.probe_ok_primary = 0
        st.switch_times.append(now)
        st.switch_times = [t for t in st.switch_times
                           if now - t < FLAP_WINDOW_S]
        logger.warning("[routing] %s switched to %s: %s", mid, to, reason)
        if len(st.switch_times) >= FLAP_MAX_SWITCHES and not st.flapping:
            st.flapping = True
            st.flap_until = now + FLAP_LATCH_S
            logger.error(
                "[routing] FLAP LATCH %s: %d switches in %.0fs, latched to "
                "%s for %.0f min", mid, len(st.switch_times), FLAP_WINDOW_S,
                to, FLAP_LATCH_S / 60.0)
        self._routes_file_dirty = True
        self.write_routes_file()

    def clear_flap_latch(self, mid):
        """Manual clear of a flap latch (operator action; auto-clears after
        30 min of stability)."""
        with self._lock:
            st = self._state(mid)
            if st.flapping:
                st.flapping = False
                st.flap_until = 0.0
                st.switch_times = []
                self._routes_file_dirty = True
                logger.info("[routing] flap latch manually cleared for %s", mid)

    # -- poll-failure signal (section 2.7.2) -------------------------------

    def record_poll_result(self, mid, ok: bool):
        """One history-poll outcome for a machine. Success resets the
        consecutive-failure count; failure increments it."""
        now = self._clock()
        with self._lock:
            ps = self._poll(mid)
            if ok:
                ps.consecutive = 0
                ps.last_success_at = now
            else:
                ps.consecutive += 1
                ps.last_failure_at = now

    def poll_state(self, mid) -> dict:
        with self._lock:
            ps = self._poll(mid)
            return {
                "consecutive_failures": ps.consecutive,
                "poll_down": ps.consecutive >= POLL_DOWN_THRESHOLD,
                "last_success_at": ps.last_success_at,
                "last_failure_at": ps.last_failure_at,
            }

    def poll_state_snapshot(self, mid=None) -> dict:
        if mid:
            return {(mid or "").strip().lower(): self.poll_state(mid)}
        out = {}
        for m in self._known_machines():
            out[m] = self.poll_state(m)
        return out

    # -- snapshots / routes.json -------------------------------------------

    def route_health_snapshot(self, mid=None) -> dict:
        if mid:
            mids = [(mid or "").strip().lower()]
        else:
            mids = self._known_machines()
        out = {}
        for m in mids:
            primary, fallback = self.routes_for(m)
            with self._lock:
                st = self._state(m)
                out[m] = {
                    "current": st.current,
                    "primary": primary,
                    "fallback": fallback if fallback is not None else primary,
                    "primary_up": st.primary_up,
                    "fallback_up": st.fallback_up,
                    "flapping": st.flapping,
                    "split_brain": st.split_brain,
                    "primary_epoch": st.primary_epoch,
                    "fallback_epoch": st.fallback_epoch,
                    "last_switch_at": st.last_switch_at or None,
                }
        return out

    def write_routes_file(self):
        """Atomic routes.json write (section 2.5.4). Shape is frozen."""
        if not self.routes_path:
            return
        now = self._clock()
        payload = {}
        for m in self._known_machines():
            primary, fallback = self.routes_for(m)
            with self._lock:
                st = self._state(m)
                payload[m] = {
                    "current": st.current,
                    "primary": primary,
                    "fallback": fallback if fallback is not None else primary,
                    "primary_epoch": st.primary_epoch,
                    "fallback_epoch": st.fallback_epoch,
                    "flapping": st.flapping,
                    "updated_at": now,
                }
        try:
            tmp = self.routes_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False)
            os.replace(tmp, self.routes_path)
            self._routes_file_dirty = False
            self._routes_file_written_at = now
        except OSError as e:
            logger.warning("[routing] routes.json write failed: %s", e)

    # -- prober thread ------------------------------------------------------

    def _probed_machines(self):
        return [m for m in self._known_machines()
                if self.routes_for(m)[1] is not None]

    def _maybe_start_prober(self):
        if not self._auto_probe:
            return
        with self._lock:
            if self._prober_thread is not None and self._prober_thread.is_alive():
                return
            self._prober_stop.clear()
            t = threading.Thread(target=self._probe_loop,
                                 name="routing-prober", daemon=True)
            self._prober_thread = t
            t.start()
            logger.info("[routing] health prober started "
                        "(%d machines)", len(self._probed_machines()))

    def start_prober(self):
        self._auto_probe = True
        self._maybe_start_prober()

    def stop_prober(self):
        self._prober_stop.set()
        t = self._prober_thread
        if t is not None and t.is_alive():
            t.join(timeout=HEALTH_PROBE_INTERVAL + 5)
        self._prober_thread = None

    def _probe_loop(self):
        while not self._prober_stop.is_set():
            t0 = time.time()
            for mid in self._probed_machines():
                primary, fallback = self.routes_for(mid)
                for route, base in (("primary", primary),
                                    ("fallback", fallback)):
                    try:
                        res = self._probe(base)
                    except Exception as e:  # pragma: no cover - defensive
                        logger.debug("[routing] probe %s %s raised: %s",
                                     mid, route, e)
                        res = ProbeResult(False)
                    self.record_probe(mid, route, res.ok, res.epoch, res.build)
                    if self._prober_stop.is_set():
                        return
            # Keep routes.json fresh for the bridge (stale after 120s).
            if (self._routes_file_dirty
                    or time.time() - self._routes_file_written_at
                    > ROUTES_FILE_MAX_AGE_S):
                self.write_routes_file()
            self._prober_stop.wait(
                max(0.0, HEALTH_PROBE_INTERVAL - (time.time() - t0)))

    # -- internals ----------------------------------------------------------

    def _state(self, mid) -> _RouteState:
        raw = (mid or "").strip().lower()
        st = self._states.get(raw)
        if st is None:
            st = _RouteState()
            self._states[raw] = st
        return st

    def _poll(self, mid) -> _PollState:
        raw = (mid or "").strip().lower()
        ps = self._polls.get(raw)
        if ps is None:
            ps = _PollState()
            self._polls[raw] = ps
        return ps

    def _known_machines(self):
        """Machines from machines.json plus any with router state."""
        seen = []
        try:
            from . import machines

            for m in machines.get_all_machines():
                mid = (m.get("id") or "").strip().lower()
                if mid and mid not in seen:
                    seen.append(mid)
        except Exception:  # pragma: no cover - defensive
            pass
        with self._lock:
            for mid in list(self._states) + list(self._polls):
                if mid not in seen:
                    seen.append(mid)
        return seen

    def reset(self):
        """Test helper: drop all state (routes reset to primary)."""
        with self._lock:
            self._states = {}
            self._polls = {}
            self._routes_file_dirty = True


# ---------------------------------------------------------------------------
# Module singleton + convenience wrappers (used by both gateways)
# ---------------------------------------------------------------------------

ROUTER = Router()


def get_daemon_base(mid) -> str:
    return ROUTER.get_daemon_base(mid)


def other_base(mid):
    return ROUTER.other_base(mid)


def record_request(mid, base: str, ok: bool):
    ROUTER.record_request(mid, base, ok)


def record_probe(mid, route: str, ok: bool, epoch=None, build=None):
    ROUTER.record_probe(mid, route, ok, epoch, build)


def record_poll_result(mid, ok: bool):
    ROUTER.record_poll_result(mid, ok)


def poll_state(mid) -> dict:
    return ROUTER.poll_state(mid)


def route_health_snapshot(mid=None) -> dict:
    return ROUTER.route_health_snapshot(mid)


def poll_state_snapshot(mid=None) -> dict:
    return ROUTER.poll_state_snapshot(mid)


def reset_router():
    """Test helper: reset the singleton (routes back to primary)."""
    ROUTER.reset()


# ---------------------------------------------------------------------------
# Turn-state query (section 2.3.2) -- shared by both gateways.
# ---------------------------------------------------------------------------

def get_turn_state(mid, cid, trace_id=None,
                   timeout: float = TURN_STATE_TIMEOUT):
    """GET /api/chat/{cid} on the current route (one retry on the other
    route after a transport failure).

    Returns ``(status, data)``:
    - ``(200, {...})`` -- turn-state object (section 2.3.2).
    - ``(404, None)`` -- endpoint absent (pre-A1 daemon) or unknown cid;
      the caller falls back to history backfill.
    - ``(None, None)`` -- transport failure / 5xx on both routes; the
      caller falls back to history backfill.
    """
    bases = [ROUTER.get_daemon_base(mid)]
    other = ROUTER.other_base(mid)
    if other and other != bases[0]:
        bases.append(other)
    for base in bases:
        url = (base + "/api/chat/"
               + urllib.parse.quote(str(cid), safe="")
               + "?machine_id=" + urllib.parse.quote(str(mid), safe=""))
        headers = {"User-Agent": USER_AGENT, **daemon_headers()}
        if trace_id:
            headers["X-Trace-Id"] = trace_id
        try:
            req = urllib.request.Request(url, headers=headers)
            with _urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            ROUTER.record_request(mid, base, True)
            return 200, data
        except urllib.error.HTTPError as e:
            ROUTER.record_request(mid, base, True)  # daemon answered
            if e.code == 404:
                return 404, None
            # Other 4xx/5xx: same daemon on both routes; do not retry.
            return None, None
        except Exception:
            ROUTER.record_request(mid, base, False)
            continue
    return None, None
