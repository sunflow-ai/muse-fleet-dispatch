import http.server
import threading
import pytest
from web_client.browser import BrowserSession


@pytest.fixture
def session():
    sess = BrowserSession(headless=True)
    yield sess
    sess.close()


def test_inv_01_timing_race(session):
    """INV-01: 首屏 0 竞态验证。
    在真实 HTTP 页面 <head> 最顶部的同步脚本中，必须检测到已被伪装的平台与硬件特征，
    杜绝页面就绪后延迟补丁导致的裸露时间窗口。
    """
    html = b"""<!DOCTYPE html>
    <html>
    <head>
      <script>
        document.documentElement.dataset.probePlatform = navigator.platform;
        document.documentElement.dataset.probeDeviceMemory = String(navigator.deviceMemory);
      </script>
    </head>
    <body><h1>Probe</h1></body>
    </html>"""

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()

    try:
        page = session.start()
        page.goto(f"http://127.0.0.1:{port}", wait_until="domcontentloaded")
        probe_platform = page.evaluate("() => document.documentElement.dataset.probePlatform")
        probe_memory = page.evaluate("() => document.documentElement.dataset.probeDeviceMemory")
        assert probe_platform == "Win32"
        assert probe_memory == "8"
    finally:
        server.shutdown()


def test_inv_02_native_to_string(session):
    """INV-02: 原生代码字符串验证。
    所有被覆写的属性 Getter，其 Function.prototype.toString 必须表现为
    function get [name]() { [native code] }，且 name 与 length 符合原生属性规范。
    """
    page = session.start()
    probe_js = """
    () => {
        const desc = Object.getOwnPropertyDescriptor(Navigator.prototype, 'platform');
        if (!desc || !desc.get) return null;
        return {
            str: Function.prototype.toString.call(desc.get),
            name: desc.get.name,
            length: desc.get.length
        };
    }
    """
    res = page.evaluate(probe_js)
    assert res is not None
    assert res["str"] == "function get platform() { [native code] }"
    assert res["name"] == "get platform"
    assert res["length"] == 0


def test_inv_03_worker_isolation(session):
    """INV-03: Worker 穿透一致性验证。
    通过 Blob URL 创建的 Web Worker 运行在独立线程与上下文，
    其读取到的 navigator.platform 必须与主线程严格一致 (Win32)。
    """
    page = session.start()
    probe_js = """
    () => new Promise((resolve) => {
        const code = `postMessage(navigator.platform);`;
        const blob = new Blob([code], { type: 'application/javascript' });
        const worker = new Worker(URL.createObjectURL(blob));
        worker.onmessage = (e) => resolve(e.data);
    })
    """
    worker_platform = page.evaluate(probe_js)
    assert worker_platform == "Win32"


def test_inv_04_geometry_coherence(session):
    """INV-04: 窗口几何物理自洽性验证。
    无头模式下必须补偿桌面端窗口物理外边框与标题栏差值，
    杜绝 outerHeight === innerHeight 的机械死穴。
    """
    page = session.start()
    geo = page.evaluate("""
    () => ({
        diffH: window.outerHeight - window.innerHeight,
        diffW: window.outerWidth - window.innerWidth,
        screenH: screen.height,
        availH: screen.availHeight
    })
    """)
    assert geo["diffH"] >= 60
    assert geo["availH"] <= geo["screenH"]


def test_inv_05_cdp_brands_version_alignment(session):
    """INV-05: CDP userAgentMetadata 与 User-Agent 版本严格对齐验证。
    杜绝 UA 是 Chrome/157 但 userAgentData.brands 报告 153 的致命破绽。
    """
    page = session.start()
    probe = page.evaluate("""
    () => {
        const brands = navigator.userAgentData ? navigator.userAgentData.brands : null;
        return {
            ua: navigator.userAgent,
            brands: brands
        };
    }
    """)
    ua = probe["ua"]
    # 提取 UA 中的主版本号
    import re
    m = re.search(r"Chrome/(\d+)", ua)
    assert m is not None, "Chrome version not found in UA"
    expected_major = m.group(1)

    if probe["brands"]:
        chrome_brand = next((b for b in probe["brands"] if b["brand"] == "Google Chrome"), None)
        assert chrome_brand is not None, "Google Chrome brand missing from userAgentData"
        assert chrome_brand["version"] == expected_major, f"Brand version {chrome_brand['version']} != UA {expected_major}"


def test_inv_06_no_stealth_marker_leak(session):
    """INV-06: 严禁在 window 全局暴露自动化注入标记。
    杜绝反爬脚本通过 window.__stealth_installed__ 直接秒抓自动化特征。
    """
    page = session.start()
    has_marker = page.evaluate("() => '__stealth_installed__' in window")
    assert not has_marker, "window.__stealth_installed__ must not exist"


def test_inv_07_hardware_concurrency(session):
    """INV-07: 硬件核心数伪装自洽性验证。
    杜绝 Linux 服务器 32/64 核硬件特征直接暴露给指纹收集库。
    """
    page = session.start()
    hw = page.evaluate("() => navigator.hardwareConcurrency")
    assert hw == 8
