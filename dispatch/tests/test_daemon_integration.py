# -*- coding: utf-8 -*-
"""Integration tests for Dispatch server connected to Muse Web Auto Daemon."""
import pytest
from unittest.mock import patch, MagicMock

from dispatch.server import web_daemon, muse_daemon, threads, db as D


def test_daemon_alias_compatibility():
    assert muse_daemon.dispatch_chat_streaming is web_daemon.dispatch_chat_streaming
    assert muse_daemon.get_daemon_status is web_daemon.get_daemon_status


def test_daemon_status():
    with patch("urllib.request.urlopen") as mock_urlopen:
        mock_resp = MagicMock()
        mock_resp.read.return_value = b'{"success": true, "logged_in": true, "busy": false}'
        mock_urlopen.return_value.__enter__.return_value = mock_resp

        status = muse_daemon.get_daemon_status()
        assert status["success"] is True
        assert status["logged_in"] is True


def test_daemon_screenshot():
    with patch("urllib.request.urlopen") as mock_urlopen:
        mock_resp = MagicMock()
        mock_resp.read.return_value = b"\xff\xd8\xff\xe0fakejpeg"
        mock_resp.headers = {"Content-Type": "image/jpeg"}
        mock_urlopen.return_value.__enter__.return_value = mock_resp

        img_bytes, ctype = muse_daemon.get_screenshot_bytes()
        assert img_bytes.startswith(b"\xff\xd8")
        assert ctype == "image/jpeg"


def test_daemon_click():
    with patch("urllib.request.urlopen") as mock_urlopen:
        mock_resp = MagicMock()
        mock_resp.read.return_value = b'{"success": true, "clicked": "ok"}'
        mock_urlopen.return_value.__enter__.return_value = mock_resp

        res = muse_daemon.click_button("ok")
        assert res["success"] is True
        assert res["clicked"] == "ok"


def test_post_message_dispatches_to_daemon(monkeypatch):
    dispatched = []

    def mock_dispatch(task_id, mid, text, thread_id):
        dispatched.append({"task_id": task_id, "mid": mid, "text": text, "thread_id": thread_id})

    monkeypatch.setattr("dispatch.server.muse_daemon.dispatch_chat_streaming", mock_dispatch)

    with D._LOCK:
        c = D._db()
        # Ensure a task exists
        c.execute("INSERT OR REPLACE INTO machines(id, display_name, token_hash, created_at, revoked)"
                  " VALUES('agent-alpha', 'agent-alpha', 'fake', 12345, 0)")
        c.execute("INSERT OR REPLACE INTO turns(id, machine_id, title, prompt, status, created_at, thread_id, kind)"
                  " VALUES('tsk_test_daemon', 'agent-alpha', 'Title', 'Prompt', 'done', 12345, 'th_test_daemon', 'task')")
        c.commit()

    res = threads.post_message("tsk_test_daemon", "Hello daemon!")
    assert res["ok"] is True
    assert len(dispatched) == 1
    assert dispatched[0]["text"] == "Hello daemon!"
    assert dispatched[0]["mid"] == "agent-alpha"


def test_daemon_chat_registers_decision_cards_from_buttons():
    with D._LOCK:
        c = D._db()
        c.execute("INSERT OR REPLACE INTO machines(id, display_name, token_hash, created_at, revoked)"
                  " VALUES('agent-alpha', 'agent-alpha', 'fake', 12345, 0)")
        c.commit()
    # 1. 验证普通页面工具按钮（如「打开浏览器」）绝不误判为决策卡
    lines_widget = [
        b'data: {"type": "delta", "text": "Running browser"}\n\n',
        b'data: {"type": "done", "full_text": "Running browser", "buttons": ["\xe6\x89\x93\xe5\xbc\x80\xe6\xb5\x8f\xe8\xa7\x88\xe5\x99\xa8"]}\n\n',
    ]

    with patch("urllib.request.urlopen") as mock_urlopen:
        mock_resp = MagicMock()
        mock_resp.__iter__.return_value = lines_widget
        mock_urlopen.return_value.__enter__.return_value = mock_resp

        with D._LOCK:
            c = D._db()
            c.execute("DELETE FROM decisions WHERE turn_id='tsk_btn_test_widget'")
            c.execute("INSERT OR REPLACE INTO turns(id, machine_id, title, prompt, status, created_at, thread_id, kind)"
                      " VALUES('tsk_btn_test_widget', 'agent-alpha', 'Test Widget', 'Prompt', 'running', 12345, 'th_btn_test', 'task')")
            c.commit()

        muse_daemon.dispatch_chat_streaming("tsk_btn_test_widget", "agent-alpha", "Hi", "th_btn_test")

        import time
        time.sleep(0.5)

        with D._LOCK:
            c = D._db()
            task = c.execute("SELECT * FROM turns WHERE id='tsk_btn_test_widget'").fetchone()
            assert task["status"] == "done"
            dec = c.execute("SELECT * FROM decisions WHERE turn_id='tsk_btn_test_widget'").fetchone()
            assert dec is None, "普通页面控件（如「打开浏览器」）绝不应误触发待拍板决策卡"
            c.execute("DELETE FROM turns WHERE id='tsk_btn_test_widget'")
            c.commit()

    # 1.1 验证单项建议按钮（如「做一个公网静态版给我链接」或「打开预览」）绝不误判为阻塞式决策卡
    lines_suggestion = [
        b'data: {"type": "delta", "text": "Suggestion"}\n\n',
        b'data: {"type": "done", "full_text": "Suggestion", "buttons": ["\xe5\x81\x9a\xe4\xb8\x80\xe4\xb8\xaa\xe5\x85\xac\xe7\xbd\x91\xe9\x9d\x99\xe6\x80\x81\xe7\x89\x88\xe7\xbb\x99\xe6\x88\x91\xe9\x93\xbe\xe6\x8e\xa5"]}\n\n',
    ]
    with patch("urllib.request.urlopen") as mock_urlopen:
        mock_resp = MagicMock()
        mock_resp.__iter__.return_value = lines_suggestion
        mock_urlopen.return_value.__enter__.return_value = mock_resp

        with D._LOCK:
            c = D._db()
            c.execute("DELETE FROM decisions WHERE turn_id='tsk_btn_test_sug'")
            c.execute("INSERT OR REPLACE INTO turns(id, machine_id, title, prompt, status, created_at, thread_id, kind)"
                      " VALUES('tsk_btn_test_sug', 'agent-alpha', 'Test Suggestion', 'Prompt', 'running', 12345, 'th_btn_test', 'task')")
            c.commit()

        muse_daemon.dispatch_chat_streaming("tsk_btn_test_sug", "agent-alpha", "Hi", "th_btn_test")
        import time
        time.sleep(0.5)

        with D._LOCK:
            c = D._db()
            dec = c.execute("SELECT * FROM decisions WHERE turn_id='tsk_btn_test_sug'").fetchone()
            assert dec is None, "单项文本建议按钮绝不应作为弹窗决策卡"
            c.execute("DELETE FROM turns WHERE id='tsk_btn_test_sug'")
            c.commit()

    # 2. 验证真正的安全权限确认（含「允许/拒绝」等对立审批项）正确登记决策卡
    lines_approval = [
        b'data: {"type": "delta", "text": "Need approval"}\n\n',
        b'data: {"type": "done", "full_text": "Need approval", "buttons": ["\xe5\x85\x81\xe8\xae\xb8", "\xe6\x8b\x92\xe7\xbb\x9d"]}\n\n',
    ]

    with patch("urllib.request.urlopen") as mock_urlopen:
        mock_resp = MagicMock()
        mock_resp.__iter__.return_value = lines_approval
        mock_urlopen.return_value.__enter__.return_value = mock_resp

        with D._LOCK:
            c = D._db()
            c.execute("DELETE FROM decisions WHERE turn_id='tsk_btn_test_perm'")
            c.execute("INSERT OR REPLACE INTO turns(id, machine_id, title, prompt, status, created_at, thread_id, kind)"
                      " VALUES('tsk_btn_test_perm', 'agent-alpha', 'Test Perm', 'Prompt', 'running', 12345, 'th_btn_test', 'task')")
            c.commit()

        muse_daemon.dispatch_chat_streaming("tsk_btn_test_perm", "agent-alpha", "Hi", "th_btn_test")

        import time
        time.sleep(0.5)

        with D._LOCK:
            c = D._db()
            task = c.execute("SELECT * FROM turns WHERE id='tsk_btn_test_perm'").fetchone()
            assert task["status"] == "done"
            dec = c.execute("SELECT * FROM decisions WHERE turn_id='tsk_btn_test_perm'").fetchone()
            assert dec is not None
            assert "允许" in dec["options"]
            assert "拒绝" in dec["options"]
            assert dec["status"] == "open"
            c.execute("DELETE FROM decisions WHERE turn_id='tsk_btn_test_perm'")
            c.execute("DELETE FROM turns WHERE id='tsk_btn_test_perm'")
            c.commit()

    # 3. 验证带有自定义 approval_question 的决策卡片正确提取问题文案
    import json as _json
    custom_payload = _json.dumps({
        "type": "done",
        "full_text": "Need approval",
        "buttons": ["允许", "始终允许", "拒绝"],
        "approval_question": "允许Muse加入 Tailscale 网络？"
    }, ensure_ascii=False)
    lines_custom_q = [f"data: {custom_payload}\n\n".encode("utf-8")]

    with patch("urllib.request.urlopen") as mock_urlopen:
        mock_resp = MagicMock()
        mock_resp.__iter__.return_value = lines_custom_q
        mock_urlopen.return_value.__enter__.return_value = mock_resp

        with D._LOCK:
            c = D._db()
            c.execute("INSERT OR REPLACE INTO machines(id, display_name, token_hash, created_at, revoked)"
                      " VALUES('agent-gamma', 'agent-gamma', 'fake', 12345, 0)")
            c.execute("DELETE FROM decisions WHERE turn_id='tsk_btn_test_custom_q'")
            c.execute("INSERT OR REPLACE INTO turns(id, machine_id, title, prompt, status, created_at, thread_id, kind)"
                      " VALUES('tsk_btn_test_custom_q', 'agent-gamma', 'Test Tailscale', 'Prompt', 'running', 12345, 'th_btn_test', 'task')")
            c.commit()

        muse_daemon.dispatch_chat_streaming("tsk_btn_test_custom_q", "agent-gamma", "Hi", "th_btn_test")

        import time
        time.sleep(0.5)

        with D._LOCK:
            c = D._db()
            dec = c.execute("SELECT * FROM decisions WHERE turn_id='tsk_btn_test_custom_q'").fetchone()
            assert dec is not None
            assert "Tailscale" in dec["question"]
            assert dec["question"].endswith("？")
            assert "始终允许" in dec["options"]
            c.execute("DELETE FROM decisions WHERE turn_id='tsk_btn_test_custom_q'")
            c.execute("DELETE FROM turns WHERE id='tsk_btn_test_custom_q'")
            c.commit()

    # 4. 验证英文变体（Allow once / Always allow for this site / Deny）正确登记决策卡并生成英文问题
    en_payload = _json.dumps({
        "type": "done",
        "full_text": "Need approval",
        "buttons": ["Allow once", "Always allow for this site", "Deny"],
    })
    lines_en = [f"data: {en_payload}\n\n".encode("utf-8")]

    with patch("urllib.request.urlopen") as mock_urlopen:
        mock_resp = MagicMock()
        mock_resp.__iter__.return_value = lines_en
        mock_urlopen.return_value.__enter__.return_value = mock_resp

        with D._LOCK:
            c = D._db()
            c.execute("DELETE FROM decisions WHERE turn_id='tsk_btn_test_en'")
            c.execute("INSERT OR REPLACE INTO turns(id, machine_id, title, prompt, status, created_at, thread_id, kind)"
                      " VALUES('tsk_btn_test_en', 'agent-gamma', 'Test EN Perm', 'Prompt', 'running', 12345, 'th_btn_test', 'task')")
            c.commit()

        muse_daemon.dispatch_chat_streaming("tsk_btn_test_en", "agent-gamma", "Hi", "th_btn_test")

        import time
        time.sleep(0.5)

        with D._LOCK:
            c = D._db()
            dec = c.execute("SELECT * FROM decisions WHERE turn_id='tsk_btn_test_en'").fetchone()
            assert dec is not None
            assert "Allow once" in dec["options"]
            assert "Always allow for this site" in dec["options"]
            assert "Deny" in dec["options"]
            assert "permission" in dec["question"].lower()
            c.execute("DELETE FROM decisions WHERE turn_id='tsk_btn_test_en'")
            c.execute("DELETE FROM turns WHERE id='tsk_btn_test_en'")
            c.commit()

    # 5. 验证中文复杂变体（允许一次 / 总是允许此站点 / 拒绝）
    cn_site_payload = _json.dumps({
        "type": "done",
        "full_text": "Need approval",
        "buttons": ["允许一次", "总是允许此站点", "拒绝"],
    }, ensure_ascii=False)
    lines_cn_site = [f"data: {cn_site_payload}\n\n".encode("utf-8")]

    with patch("urllib.request.urlopen") as mock_urlopen:
        mock_resp = MagicMock()
        mock_resp.__iter__.return_value = lines_cn_site
        mock_urlopen.return_value.__enter__.return_value = mock_resp

        with D._LOCK:
            c = D._db()
            c.execute("DELETE FROM decisions WHERE turn_id='tsk_btn_test_cn_site'")
            c.execute("INSERT OR REPLACE INTO turns(id, machine_id, title, prompt, status, created_at, thread_id, kind)"
                      " VALUES('tsk_btn_test_cn_site', 'agent-gamma', 'Test CN Site Perm', 'Prompt', 'running', 12345, 'th_btn_test', 'task')")
            c.commit()

        muse_daemon.dispatch_chat_streaming("tsk_btn_test_cn_site", "agent-gamma", "Hi", "th_btn_test")

        import time
        time.sleep(0.5)

        with D._LOCK:
            c = D._db()
            dec = c.execute("SELECT * FROM decisions WHERE turn_id='tsk_btn_test_cn_site'").fetchone()
            assert dec is not None
            assert "允许一次" in dec["options"]
            assert "总是允许此站点" in dec["options"]
            assert "拒绝" in dec["options"]
            c.execute("DELETE FROM decisions WHERE turn_id='tsk_btn_test_cn_site'")
            c.execute("DELETE FROM turns WHERE id='tsk_btn_test_cn_site'")
            c.commit()


def test_reconcile_orphaned_turn(monkeypatch):
    """测试当推流中断导致孤儿 running 状态时，自动从真实浏览器视口消息恢复并同步。"""
    fake_messages = [
        {"role": "user", "text": "你：check-controller👍", "buttons": []},
        {"role": "assistant", "text": "连 controller 的请求已经发出去了，卡在批准上", "buttons": ["始终允许", "拒绝"]},
    ]
    monkeypatch.setattr(muse_daemon, "get_messages", lambda mid, limit=10: fake_messages)

    with D._LOCK:
        c = D._db()
        c.execute("INSERT OR REPLACE INTO machines(id, display_name, token_hash, created_at, revoked)"
                  " VALUES('agent-alpha', 'agent-alpha', 'fake', 12345, 0)")
        c.execute("DELETE FROM events WHERE turn_id='tsk_orphan_test'")
        c.execute("DELETE FROM decisions WHERE turn_id='tsk_orphan_test'")
        c.execute("DELETE FROM turns WHERE id='tsk_orphan_test'")
        c.execute("INSERT INTO turns(id, machine_id, title, prompt, status, created_at, thread_id, kind)"
                  " VALUES('tsk_orphan_test', 'agent-alpha', 'check-controller', 'check-controller', 'running', 12345, 'th_orphan_test', 'turn')")
        c.commit()

        # 执行孤儿自愈
        ok = muse_daemon.reconcile_orphaned_turn(c, "tsk_orphan_test")
        c.commit()
        assert ok is True

        # 验证轮次已标记完成，且生成了 output 事件与决策卡
        t = c.execute("SELECT * FROM turns WHERE id='tsk_orphan_test'").fetchone()
        assert t["status"] == "done"
        assert "连 controller 的请求已经发出去了" in (t["result_summary"] or "")

        ev = c.execute("SELECT * FROM events WHERE turn_id='tsk_orphan_test' AND kind='output'").fetchone()
        assert ev is not None
        assert "连 controller 的请求已经发出去了" in ev["text"]

        dec = c.execute("SELECT * FROM decisions WHERE turn_id='tsk_orphan_test'").fetchone()
        assert dec is not None
        assert "始终允许" in dec["options"]

        # 清理
        c.execute("DELETE FROM events WHERE turn_id='tsk_orphan_test'")
        c.execute("DELETE FROM decisions WHERE turn_id='tsk_orphan_test'")
        c.execute("DELETE FROM turns WHERE id='tsk_orphan_test'")
        c.commit()


def test_daemon_url_routing():
    assert web_daemon.daemon_url("agent-alpha") == "http://127.0.0.1:8920"
    assert web_daemon.daemon_url(None) == "http://127.0.0.1:8920"
    assert web_daemon.daemon_url("agent-gamma") == "http://198.51.100.11:8920"
    assert web_daemon.daemon_url("agent-delta") == "http://198.51.100.11:8920"
    assert web_daemon.daemon_url("hark") == "http://198.51.100.12:8920"
    assert web_daemon.daemon_url("HARK") == "http://198.51.100.12:8920"
    assert web_daemon.daemon_url("agent-zeta") == "http://198.51.100.13:8920"
    assert web_daemon.daemon_url("agent-epsilon") == "http://198.51.100.13:8920"
    assert web_daemon.daemon_url("nope") == "http://127.0.0.1:8920"


def test_prompt_matches_contract():
    from dispatch.server.web_daemon import _prompt_matches

    # 1. 完全相同
    assert _prompt_matches("hello world", "hello world") is True
    assert _prompt_matches("你：测试消息", "测试消息") is True

    # 2. 短消息子串陷阱：绝不能让短消息（<= 19 字符）因子串包含错配到长指令
    long_instruction = "你是 controller-server 上的一个 agent，现在完成 onboarding，跑 agent-hello。"
    assert _prompt_matches(long_instruction, "好") is False
    assert _prompt_matches(long_instruction, "确认") is False
    assert _prompt_matches(long_instruction, "onboarding") is False
    assert _prompt_matches(long_instruction, "agent") is False

    # 3. 长前缀（>= 20 字符）有效匹配
    assert _prompt_matches(long_instruction, long_instruction[:30]) is True
    assert _prompt_matches(long_instruction, long_instruction + "\n\n【补充消息 12:00】\n请尽快") is True


def test_reconcile_turn_content_frozen_historical(monkeypatch):
    fake_messages = [
        {"role": "user", "text": "这是长指令测试：完成 onboarding 入职打卡并提交注册表", "buttons": []},
        {"role": "assistant", "text": "这是完全不相关的最新浏览器回复 cf78cab", "buttons": []},
    ]
    monkeypatch.setattr(web_daemon, "get_messages", lambda mid, limit=25: fake_messages)

    turn_id = "trn_frozen_test"
    with D._LOCK:
        c = D._db()
        c.execute("INSERT OR REPLACE INTO machines(id, display_name, token_hash, created_at, revoked)"
                  " VALUES('agent-alpha', 'agent-alpha', 'fake', 12345, 0)")
        c.execute("DELETE FROM events WHERE turn_id=?", (turn_id,))
        c.execute("DELETE FROM turns WHERE id=?", (turn_id,))
        now = D._now()
        # 1. 模拟已完成超过 10 分钟的历史轮次（700 秒前完成）
        c.execute(
            "INSERT INTO turns(id, machine_id, title, prompt, status, created_at, finished_at, result_summary, thread_id, kind)"
            " VALUES(?, 'agent-alpha', 'Onboarding', '这是长指令测试：完成 onboarding 入职打卡并提交注册表', 'done', ?, ?, '原始历史摘要', 'thr_frozen', 'turn')",
            (turn_id, now - 800, now - 700)
        )
        c.execute(
            "INSERT INTO events(turn_id, seq, kind, text, created_at) VALUES(?, 1, 'output', '原始历史输出', ?)",
            (turn_id, now - 700)
        )
        c.commit()

        # 执行 reconcile_turn_content，必须被硬防线拦截（返回 False，数据库不被篡改）
        ok = web_daemon.reconcile_turn_content(c, turn_id)
        assert ok is False

        t = c.execute("SELECT result_summary FROM turns WHERE id=?", (turn_id,)).fetchone()
        assert t["result_summary"] == "原始历史摘要"
        ev = c.execute("SELECT text FROM events WHERE turn_id=? AND kind='output'", (turn_id,)).fetchone()
        assert ev["text"] == "原始历史输出"

        # 2. 模拟 10 分钟内完成的轮次，但浏览器回复不是续写（db_text != browser_text 且不是 continuation）
        c.execute("UPDATE turns SET finished_at=? WHERE id=?", (now - 60, turn_id))
        c.commit()
        ok2 = web_daemon.reconcile_turn_content(c, turn_id)
        assert ok2 is False
        t = c.execute("SELECT result_summary FROM turns WHERE id=?", (turn_id,)).fetchone()
        assert t["result_summary"] == "原始历史摘要"

        # 清理
        c.execute("DELETE FROM events WHERE turn_id=?", (turn_id,))
        c.execute("DELETE FROM turns WHERE id=?", (turn_id,))
        c.commit()


def test_reconcile_turn_content_handles_assistant_kind(monkeypatch):
    """验证包含 kind='assistant' 的现有回复能被识别为现有输出，绝不重复追加 output 事件"""
    fake_messages = [
        {"role": "user", "text": "规则要求测试", "buttons": []},
        {"role": "assistant", "text": "两件事都办完了，已记死已落地", "buttons": []},
    ]
    monkeypatch.setattr(web_daemon, "get_messages", lambda mid, limit=25: fake_messages)

    turn_id = "trn_asst_kind_test"
    with D._LOCK:
        c = D._db()
        c.execute("INSERT OR REPLACE INTO machines(id, display_name, token_hash, created_at, revoked)"
                  " VALUES('agent-alpha', 'agent-alpha', 'fake', 12345, 0)")
        c.execute("DELETE FROM events WHERE turn_id=?", (turn_id,))
        c.execute("DELETE FROM turns WHERE id=?", (turn_id,))
        now = D._now()
        c.execute(
            "INSERT INTO turns(id, machine_id, title, prompt, status, created_at, finished_at, result_summary, thread_id, kind)"
            " VALUES(?, 'agent-alpha', '规则测试', '规则要求测试', 'done', ?, ?, '初始摘要', 'thr_asst', 'turn')",
            (turn_id, now - 50, now - 40)
        )
        c.execute(
            "INSERT INTO events(turn_id, seq, kind, text, created_at) VALUES(?, 1, 'user', '规则要求测试', ?)",
            (turn_id, now - 50)
        )
        c.execute(
            "INSERT INTO events(turn_id, seq, kind, text, created_at) VALUES(?, 2, 'assistant', '两件事都办完了，已记死已落地', ?)",
            (turn_id, now - 40)
        )
        c.commit()

        # 执行对齐：因为已有相同文本的 assistant 回复且无更新，不应追加新 output 事件
        ok = web_daemon.reconcile_turn_content(c, turn_id)
        assert ok is False

        # 验证 events 依然只有 2 条，绝未追加第三条
        evs = c.execute("SELECT kind, text FROM events WHERE turn_id=? ORDER BY seq ASC", (turn_id,)).fetchall()
        assert len(evs) == 2
        assert evs[0]["kind"] == "user"
        assert evs[1]["kind"] == "assistant"

        # 清理
        c.execute("DELETE FROM events WHERE turn_id=?", (turn_id,))
        c.execute("DELETE FROM turns WHERE id=?", (turn_id,))
        c.commit()
