import pytest
from web_client.biometrics import BiometricMotor
from web_client.browser import BrowserSession


def test_inv_05_keystroke_events(tmp_path):
    """INV-05: 击键事件链完整性验证。
    在输入框中打字时，必须触发真实的 keydown -> beforeinput -> input -> keyup 事件链，
    杜绝纯 insertText 导致的按键硬件事件完全缺失。
    """
    with BrowserSession(headless=True, profile_dir=str(tmp_path / "p1")) as session:
        page = session.page
        page.set_content("""
        <!DOCTYPE html>
        <html>
        <body>
          <input id="test-input" type="text" />
          <script>
            const el = document.getElementById('test-input');
            ['keydown', 'beforeinput', 'input', 'keyup'].forEach(ev => {
                el.addEventListener(ev, () => {
                    document.documentElement.dataset[ev] = 'true';
                });
            });
          </script>
        </body>
        </html>
        """)
        el = page.locator("#test-input")
        el.focus()
        BiometricMotor.human_type(page, "Test")
        assert page.evaluate("() => document.documentElement.dataset.keydown") == "true"
        assert page.evaluate("() => document.documentElement.dataset.input") == "true"
        assert page.evaluate("() => document.documentElement.dataset.keyup") == "true"


def test_smooth_wheel_momentum(tmp_path):
    """验证物理惯性滚轮分解分发，避免瞬间单次巨大 deltaY。"""
    with BrowserSession(headless=True, profile_dir=str(tmp_path / "p2")) as session:
        page = session.page
        page.set_content("""
        <!DOCTYPE html>
        <html>
        <body style="height: 3000px; width: 100px;">
          <script>
            let count = 0;
            window.addEventListener('wheel', () => {
                count++;
                document.documentElement.dataset.wheelCount = String(count);
            });
          </script>
        </body>
        </html>
        """)
        BiometricMotor.smooth_wheel(page, delta_y=400)
        wheel_count = int(page.evaluate("() => document.documentElement.dataset.wheelCount || '0'"))
        assert wheel_count >= 3


def test_log_normal_distribution():
    """验证击键与动作停顿使用对数正态长尾分布而非均匀随机数。"""
    delays = [BiometricMotor._sample_log_normal_delay(mean_ms=65.0, sigma=0.35) for _ in range(500)]
    assert all(0.015 <= d <= 0.350 for d in delays)
    # 对数正态具有右偏长尾特征：均值大于中位数
    mean_val = sum(delays) / len(delays)
    sorted_delays = sorted(delays)
    median_val = sorted_delays[len(sorted_delays) // 2]
    assert mean_val > median_val
