# -*- coding: utf-8 -*-
import pytest
from unittest.mock import patch
import sys
import os

CUR_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CUR_DIR not in sys.path:
    sys.path.insert(0, CUR_DIR)

_FIXTURE_MACHINES = os.path.join(
    os.path.dirname(CUR_DIR), "dispatch", "tests", "machines.fixture.json"
)
os.environ.setdefault("DISPATCH_MACHINES_CONFIG", _FIXTURE_MACHINES)

import daemon


@pytest.fixture(autouse=True)
def _isolate_test_turn_db(tmp_path):
    """确保单元测试使用隔离的临时 SQLite 数据库与干净的内存状态，测试间互不污染"""
    test_db = tmp_path / "test_daemon_state.db"
    with patch("daemon.DB_PATH", test_db):
        daemon._init_turn_db()
        daemon._turns.clear()
        daemon._turn_order.clear()
        daemon._seq_counters.clear()
        yield
