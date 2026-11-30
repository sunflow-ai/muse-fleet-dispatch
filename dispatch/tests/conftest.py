# -*- coding: utf-8 -*-
"""Shared fixtures for the dispatch server tests.

Every test runs against a throwaway dispatch.db so nothing leaks into the live
data/dispatch.db (the daemon-integration tests used to write straight into it).
The mailbox/trace/worker modules these fixtures once provisioned are retired;
communication now goes through the resident muse_daemon.
"""
import os
import shutil
import sys
import tempfile

import pytest

_FIXTURE_MACHINES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "machines.fixture.json")
os.environ.setdefault("DISPATCH_MACHINES_CONFIG", _FIXTURE_MACHINES)


@pytest.fixture(autouse=True)
def _use_fixture_machines(monkeypatch):
    from dispatch.server import machines as M

    monkeypatch.setenv("DISPATCH_MACHINES_CONFIG", _FIXTURE_MACHINES)
    monkeypatch.setattr(M, "CONFIG_PATHS", [_FIXTURE_MACHINES])
    M.load_config(force_reload=True)
    yield


@pytest.fixture(autouse=True)
def isolated_dispatch_db(monkeypatch):
    """Point DB_PATH/DATA_DIR at a temp dir and initialise a fresh schema."""
    from dispatch.server import db as D

    tmp = tempfile.mkdtemp(prefix="dispatch-test-db-")
    targets = [D]
    for name in ("dispatch", "dispatch_rt"):
        mod = sys.modules.get(name)
        if mod is not None:
            targets.append(mod)
    saved = {}
    for mod in targets:
        saved[id(mod)] = (getattr(mod, "DATA_DIR", None), getattr(mod, "DB_PATH", None))
        if hasattr(mod, "DATA_DIR"):
            monkeypatch.setattr(mod, "DATA_DIR", tmp)
        if hasattr(mod, "DB_PATH"):
            monkeypatch.setattr(mod, "DB_PATH", os.path.join(tmp, "dispatch.db"))
    D._init_db()
    try:
        yield tmp
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@pytest.fixture(autouse=True)
def isolated_router(monkeypatch, tmp_path):
    """Keep the routing singleton hermetic: no prober thread (no real
    network), fresh failover/poll state per test, and routes.json pointed
    at a temp file so no test ever writes the live routes.json."""
    from dispatch.server import routing

    routing.ROUTER.stop_prober()
    monkeypatch.setattr(routing.ROUTER, "_auto_probe", False)
    monkeypatch.setattr(routing.ROUTER, "routes_path", str(tmp_path / "routes.json"))
    routing.ROUTER.reset()
    yield
    routing.ROUTER.stop_prober()
    routing.ROUTER.reset()