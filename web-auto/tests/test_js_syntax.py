"""
测试 web_client.client 中的所有内嵌 JavaScript 脚本语法合法性
防止因为 Python 多行字符串转义问题导致运行时 SyntaxError: Invalid or unexpected token
"""
import subprocess
import shutil
import os
import tempfile
import textwrap
import pytest
try:
    from web_client.client import JS_DOM_TO_MARKDOWN
except ImportError:
    from mesee_client.client import JS_DOM_TO_MARKDOWN

_CLIENT_PY = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web_client", "client.py")


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js not installed")
def test_js_dom_to_markdown_syntax():
    res = subprocess.run(["node", "-e", JS_DOM_TO_MARKDOWN], capture_output=True, text=True)
    assert res.returncode == 0, f"JS_DOM_TO_MARKDOWN syntax error: {res.stderr}"


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js not installed")
def test_js_check_latest_syntax():
    with open(_CLIENT_PY, encoding="utf-8") as f:
        text = f.read()

    start_idx = text.find("js_check_latest = (")
    assert start_idx != -1, "js_check_latest not found in client.py"
    end_idx = text.find("eval_fail_streak = 0")
    js_def = text[start_idx:end_idx].strip()

    loc = {"JS_DOM_TO_MARKDOWN": JS_DOM_TO_MARKDOWN}
    exec(js_def, loc)
    js_code = loc["js_check_latest"]

    res = subprocess.run(["node", "-e", f"const fn = {js_code};"], capture_output=True, text=True)
    assert res.returncode == 0, f"js_check_latest syntax error: {res.stderr}"


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js not installed")
def test_js_extract_msgs_syntax():
    with open(_CLIENT_PY, encoding="utf-8") as f:
        text = f.read()

    start_idx = text.find("js_extract_msgs = f\"\"\"")
    assert start_idx != -1, "js_extract_msgs not found in client.py"
    end_idx = text.find("raw_msgs = p.evaluate(js_extract_msgs)")
    assign_str = textwrap.dedent(text[start_idx:end_idx]).strip()
    loc = {"JS_DOM_TO_MARKDOWN": JS_DOM_TO_MARKDOWN}
    exec(assign_str, loc)
    val = loc["js_extract_msgs"]

    res = subprocess.run(["node", "-e", f"const fn = {val};"], capture_output=True, text=True)
    assert res.returncode == 0, f"js_extract_msgs syntax error: {res.stderr}"


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js not installed")
def test_js_hark_tagger_syntax_and_scope():
    """JS_HARK_TAGGER: syntax valid + observer scoped to body (GPU-spin regression).

    2026-11-16: the tagger observed the whole document; the Hark page injects
    ~7 <link rel=modulepreload> nodes/sec into HEAD, each firing a debounced
    full rescan with a forced layout per message -- the GPU process spun at
    ~300% CPU. The observer must stay scoped to document.body (HEAD excluded)
    and tag each message's role at most once.
    """
    try:
        from web_client.dom import JS_HARK_TAGGER
    except ImportError:
        from mesee_client.dom import JS_HARK_TAGGER
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
        f.write(JS_HARK_TAGGER)
        path = f.name
    try:
        res = subprocess.run(["node", "--check", path], capture_output=True, text=True)
    finally:
        os.unlink(path)
    assert res.returncode == 0, f"JS_HARK_TAGGER syntax error: {res.stderr}"
    assert "document.body" in JS_HARK_TAGGER
    assert "document.documentElement" not in JS_HARK_TAGGER
    assert "DEBOUNCE_MS = 1000" in JS_HARK_TAGGER
    assert "window.__harkTagger" in JS_HARK_TAGGER
    assert "new WeakSet()" in JS_HARK_TAGGER
    # Round 2 (2026-11-16): role rule must recognize flow-end/flow-start
    # (current Chrome serializes computed align-self that way; the old
    # flex-end-only rule mis-tagged every user message as assistant),
    # finalize only on recognized values, and retry unresolved ones.
    assert "flow-end" in JS_HARK_TAGGER
    assert "flow-start" in JS_HARK_TAGGER
    assert "USER_AS" in JS_HARK_TAGGER
    assert "MAX_RETRY = 5" in JS_HARK_TAGGER
    assert "hasFlex" in JS_HARK_TAGGER
    assert "final: !!flex" not in JS_HARK_TAGGER
    # Parallel perf block (other lane, 2026-11-16 20:32): hides the
    # sky/WebGL canvas and kills animations; pin its presence so a
    # future tagger rewrite does not silently drop it.
    assert "__hark_perf_style" in JS_HARK_TAGGER


def test_client_tagger_injection_sites():
    """client.py must (re-)inject JS_HARK_TAGGER on every page (re)load.

    2026-11-16: after a daemon restart the tagger was absent from the live
    Hark page -- start() only evaluated it when the URL was not http
    (restored tabs skip it), and navigate_if_needed()'s three reload paths
    never re-injected it (Patchright drops add_init_script). Five sites now
    evaluate it, each in its own try/except with a distinct log label
    (the fifth is the prewarm-mount v2 self-heal reload in
    _verify_prewarm_mount_inner).
    """
    import pathlib

    src = pathlib.Path(__file__).resolve().parent.parent.joinpath(
        "web_client", "client.py"
    ).read_text()
    for label in (
        "标记器注入异常(start)",
        "标记器注入异常(goto)",
        "标记器注入异常(崩溃刷新)",
        "标记器注入异常(重连刷新)",
        "标记器注入异常(预热挂载刷新)",
    ):
        assert src.count(label) == 1, (
            f"injection site {label!r} must appear exactly once"
        )
    assert src.count("page.evaluate(JS_HARK_TAGGER)") == 1
    assert src.count("p.evaluate(JS_HARK_TAGGER)") == 4
    # start()'s evaluate must NOT be nested inside the
    # `if not page.url.startswith("http")` block (the original bug).
    assert "                page.evaluate(JS_HARK_TAGGER)" not in src
