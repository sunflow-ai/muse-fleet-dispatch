# -*- coding: utf-8 -*-
"""内存事件总线、长轮询信号量与 Delta 增量流管道"""
import re
import sqlite3
import threading
import time

SSE_MAX = 32
LP_MAX = 64
WAIT_MAX = 60.0
TICK = 0.5


class Bus:
    """版本号 + Condition。写入提交后 bump；等待方记下版本再查库，避免丢唤醒。"""

    def __init__(self):
        self.c = threading.Condition()
        self.v = 0

    def bump(self):
        with self.c:
            self.v += 1
            self.c.notify_all()

    def wait(self, v, timeout):
        with self.c:
            if self.v == v:
                self.c.wait(timeout)
            return self.v


BUS = Bus()
MREV = {"v": 0}

_SSE = threading.BoundedSemaphore(SSE_MAX)
_LP = threading.BoundedSemaphore(LP_MAX)
_AGENT_LP = {}
_AGENT_LP_LOCK = threading.Lock()


def _agent_lp(mid, d):
    """主 agent 挂长轮询（take/round）进出计数。d=+1 进入，-1 退出。"""
    if not mid:
        return
    with _AGENT_LP_LOCK:
        n = _AGENT_LP.get(mid, 0) + d
        if n > 0:
            _AGENT_LP[mid] = n
        else:
            _AGENT_LP.pop(mid, None)


def agent_online(mid):
    """当前这台机器的主 agent 是否正挂在长轮询上。"""
    with _AGENT_LP_LOCK:
        return _AGENT_LP.get(mid, 0) > 0


# ---------------------------------------------------------------- Token Delta 增量流式打字管道
_ACTIVE_DELTAS = {}            # turn_id -> {"chunks": [], "seq": 0, "last_at": float}
_ACTIVE_DELTAS_LOCK = threading.Lock()
_DELTA_SUBSCRIBERS = {}        # turn_id -> list of callback functions (chunk, done)
_DELTA_GLOBAL_LISTENERS = []   # list of callbacks (turn_id, chunk, done, thread_id)


def subscribe_deltas(turn_id, callback):
    """订阅单任务的 delta 推流，返回取消订阅函数。"""
    with _ACTIVE_DELTAS_LOCK:
        _DELTA_SUBSCRIBERS.setdefault(turn_id, []).append(callback)

    def unsubscribe():
        with _ACTIVE_DELTAS_LOCK:
            subs = _DELTA_SUBSCRIBERS.get(turn_id, [])
            if callback in subs:
                subs.remove(callback)
            if not subs:
                _DELTA_SUBSCRIBERS.pop(turn_id, None)

    return unsubscribe


def subscribe_global_deltas(callback):
    """订阅全局 delta 推流（给 SSE 实时广播用），返回取消订阅函数。"""
    with _ACTIVE_DELTAS_LOCK:
        _DELTA_GLOBAL_LISTENERS.append(callback)

    def unsubscribe():
        with _ACTIVE_DELTAS_LOCK:
            if callback in _DELTA_GLOBAL_LISTENERS:
                _DELTA_GLOBAL_LISTENERS.remove(callback)

    return unsubscribe


def get_active_deltas(turn_id):
    """获取指定任务当前在内存中累积的 delta 文本，没有则返回 None。"""
    with _ACTIVE_DELTAS_LOCK:
        info = _ACTIVE_DELTAS.get(turn_id)
        if not info:
            return None
        return "".join(info["chunks"])


def stream_delta(turn_id, mid, delta_text, done=False, thread_id=None):
    """核心 Delta 推流广播：将 token 增量推向所有活跃订阅方，并维护内存快照。"""
    callbacks = []
    global_cbs = []
    with _ACTIVE_DELTAS_LOCK:
        if delta_text:
            entry = _ACTIVE_DELTAS.setdefault(turn_id, {"chunks": [], "seq": 0, "last_at": time.time()})
            entry["chunks"].append(delta_text)
            entry["seq"] += 1
            entry["last_at"] = time.time()
        if done:
            _ACTIVE_DELTAS.pop(turn_id, None)

        callbacks = list(_DELTA_SUBSCRIBERS.get(turn_id, []))
        global_cbs = list(_DELTA_GLOBAL_LISTENERS)

    for cb in callbacks:
        try:
            cb(delta_text, done)
        except Exception:
            pass

    for gcb in global_cbs:
        try:
            gcb(turn_id, delta_text, done, thread_id)
        except Exception:
            pass


class NConn(sqlite3.Connection):
    """commit 时如果确有写入就唤醒等待方（dispatch._db 用它当连接工厂）。"""

    def commit(self):
        super().commit()
        try:
            tc = self.total_changes
            if tc != getattr(self, "_rt_tc", 0):
                self._rt_tc = tc
                if not getattr(self, "quiet", False):  # 心跳/游标这类内务写入不唤醒别人（防惊群）
                    BUS.bump()
        except Exception:
            pass
