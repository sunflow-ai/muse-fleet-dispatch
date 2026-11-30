"""web_client.biometrics: 借鉴自 x-operator 的生物力学物理运动电机。

包含：
1. 菲茨定律（Fitts's Law）+ 三次贝塞尔曲线（Cubic Bezier）鼠标轨迹与生理微颤
2. 截断二维高斯落点点击（2D Gaussian Offset，规避几何中心死点）
3. QWERTY 邻键错字与退格纠错模拟（Typo Simulation）
4. CJK 中文可信 insert_text 与认知停歇分块（Cognitive Chunking）
5. 硬件微动开关按下/抬起时长与微抖模拟
6. 点击后指针脱靶回弹与视线驻留（Pointer Recoil & Reading Dwell）
"""

import math
import random
import time
import logging
from typing import Any, List, Tuple, Dict, Optional

logger = logging.getLogger("web_client.biometrics")


class BiometricMotor:
    """物理动力学生物力学拟人电机"""

    QWERTY_ADJACENT: Dict[str, List[str]] = {
        "q": ["w", "a", "s"], "w": ["q", "e", "a", "s", "d"], "e": ["w", "r", "s", "d", "f"],
        "r": ["e", "t", "d", "f", "g"], "t": ["r", "y", "f", "g", "h"], "y": ["t", "u", "g", "h", "j"],
        "u": ["y", "i", "h", "j", "k"], "i": ["u", "o", "j", "k", "l"], "o": ["i", "p", "k", "l"],
        "p": ["o", "l"], "a": ["q", "w", "s", "z"], "s": ["w", "e", "a", "d", "z", "x"],
        "d": ["e", "r", "s", "f", "x", "c"], "f": ["r", "t", "d", "g", "c", "v"],
        "g": ["t", "y", "f", "h", "v", "b"], "h": ["y", "u", "g", "j", "b", "n"],
        "j": ["u", "i", "h", "k", "n", "m"], "k": ["i", "o", "j", "l", "m"],
        "l": ["o", "p", "k"], "z": ["a", "s", "x"], "x": ["z", "s", "d", "c"],
        "c": ["x", "d", "f", "v"], "v": ["c", "f", "g", "b"], "b": ["v", "g", "h", "n"],
        "n": ["b", "h", "j", "m"], "m": ["n", "j", "k"]
    }

    _TYPE_PUNCT = frozenset(",.!?;:，。！？；：、\n")

    @staticmethod
    def _gap(low: float, high: float) -> float:
        """右偏间隔：多数样本靠近下界，少数拉到上界"""
        span = max(0.0, high - low)
        return low + span * (random.random() ** 1.6)

    @staticmethod
    def _sample_log_normal_delay(mean_ms: float = 65.0, sigma: float = 0.35) -> float:
        """根据人类反应动力学采样对数正态长尾时延（单位秒）"""
        mu = math.log(max(1.0, mean_ms)) - 0.5 * (sigma ** 2)
        val_ms = random.lognormvariate(mu, sigma)
        clamped_ms = max(mean_ms * 0.25, min(mean_ms * 4.0, val_ms))
        return clamped_ms / 1000.0

    @staticmethod
    def smooth_wheel(page: Any, delta_y: float, step_size: float = 100.0) -> None:
        """物理惯性阻尼滚轮：将长距离滚动分解为若干物理 Notch 刻度逐帧分发"""
        if not hasattr(page, "mouse"):
            return
        direction = 1.0 if delta_y > 0 else -1.0
        remaining = abs(delta_y)
        steps = max(3, int(remaining / step_size))
        actual_step = (remaining / steps) * direction

        for i in range(steps):
            jitter_x = random.uniform(-1.0, 1.0)
            page.mouse.wheel(jitter_x, actual_step)
            progress = i / float(steps)
            delay = BiometricMotor._sample_log_normal_delay(mean_ms=18.0 + progress * 15.0, sigma=0.25)
            time.sleep(delay)

    @staticmethod
    def _pointer_origin(page: Any) -> Tuple[float, float]:
        """获取当前或拟真的鼠标起点（首触从浏览器顶部标签/工具栏自然滑入）"""
        last = getattr(page, "_last_mouse_pos", None)
        if isinstance(last, (tuple, list)) and len(last) >= 2 and isinstance(last[0], (int, float)):
            return float(last[0]), float(last[1])
        # 初始点位于浏览器顶部区域（X: 10~80, Y: 10~30）
        return random.uniform(10.0, 80.0), random.uniform(10.0, 30.0)

    @staticmethod
    def _viewport(page: Any) -> Tuple[float, float]:
        vp = getattr(page, "viewport_size", None) or {}
        return float(vp.get("width") or 1920), float(vp.get("height") or 1080)

    # -------------------------------------------------------------------------
    # 轨迹数学与贝塞尔曲线
    # -------------------------------------------------------------------------
    @staticmethod
    def calculate_fitts_steps(dist: float) -> int:
        """根据位移距离计算拟合采样步数（带微小方差散布）"""
        if dist <= 1.0:
            return 6
        base = max(8, min(32, int(8 + math.sqrt(dist) * 0.6)))
        return max(6, min(36, base + random.randint(-2, 2)))

    @staticmethod
    def _move_duration(dist: float) -> float:
        """根据距离拟合耗时：800px 约 0.45~0.65s"""
        base = 0.12 + 0.52 * (1.0 - math.exp(-max(dist, 0.0) / 480.0))
        return base * random.uniform(0.9, 1.15)

    @staticmethod
    def generate_bezier_points(
        x0: float,
        y0: float,
        target_x: float,
        target_y: float,
        steps: int = 15,
    ) -> List[Tuple[float, float]]:
        """计算三次贝塞尔轨迹点，包含物理微颤"""
        dx = target_x - x0
        dy = target_y - y0
        dist = (dx**2 + dy**2) ** 0.5

        if dist < 1.0:
            points: List[Tuple[float, float]] = []
            for _ in range(steps + 1):
                jx = max(-1.2, min(1.2, random.gauss(0, 0.45)))
                jy = max(-1.2, min(1.2, random.gauss(0, 0.45)))
                points.append((target_x + jx, target_y + jy))
            return points

        mid_x = (x0 + target_x) / 2 + random.randint(-30, 30)
        mid_y = (y0 + target_y) / 2 + random.randint(-30, 30)
        ctrl_x = (mid_x + target_x) / 2 + random.randint(-15, 15)
        ctrl_y = (mid_y + target_y) / 2 + random.randint(-15, 15)

        points = []
        for i in range(steps + 1):
            t = i / float(steps)
            inv = 1.0 - t
            px = (inv**3)*x0 + 3*(inv**2)*t*mid_x + 3*inv*(t**2)*ctrl_x + (t**3)*target_x
            py = (inv**3)*y0 + 3*(inv**2)*t*mid_y + 3*inv*(t**2)*ctrl_y + (t**3)*target_y
            # 拟真人手生理微颤 (Physiological Tremor)：高斯正态微动替代机械固定 uniform
            jitter_x = max(-1.2, min(1.2, random.gauss(0, 0.45))) if 0 < i < steps else 0
            jitter_y = max(-1.2, min(1.2, random.gauss(0, 0.45))) if 0 < i < steps else 0
            points.append((px + jitter_x, py + jitter_y))
        return points

    @staticmethod
    def _move_bezier(
        page: Any,
        x0: float,
        y0: float,
        target_x: float,
        target_y: float,
    ) -> None:
        """沿贝塞尔曲线平滑移动鼠标并同步量化到设备整数坐标"""
        dx = target_x - x0
        dy = target_y - y0
        dist = (dx**2 + dy**2) ** 0.5
        steps = BiometricMotor.calculate_fitts_steps(dist)
        points = BiometricMotor.generate_bezier_points(x0, y0, target_x, target_y, steps=steps)
        duration = BiometricMotor._move_duration(dist)

        weights = []
        denom = float(max(steps, 1))
        for i in range(len(points)):
            progress = i / denom
            speed = max(0.12, math.sin(math.pi * progress) ** 0.85)
            weights.append(1.0 / speed)
        total_w = sum(weights) or 1.0

        known = getattr(page, "_last_mouse_pos", None)
        for i, (px, py) in enumerate(points):
            device_xy = (round(px), round(py))
            if device_xy != known and hasattr(page, "mouse"):
                page.mouse.move(*device_xy)
                page._last_mouse_pos = device_xy
                known = device_xy
            delay = duration * weights[i] / total_w
            time.sleep(max(0.003, delay * random.uniform(0.85, 1.15)))

    @staticmethod
    def smooth_move(page: Any, target_x: float, target_y: float) -> None:
        """平滑移动鼠标到目标坐标"""
        try:
            x0, y0 = BiometricMotor._pointer_origin(page)
            BiometricMotor._move_bezier(page, x0, y0, target_x, target_y)
        except Exception as e:
            logger.debug(f"smooth_move fallback: {e}")

    # -------------------------------------------------------------------------
    # 截断高斯落点与拟人点击
    # -------------------------------------------------------------------------
    @staticmethod
    def sample_gaussian_box_point(
        box: Dict[str, float],
        min_ratio: float = 0.12,
        max_ratio: float = 0.88,
        sigma: float = 0.15,
    ) -> Tuple[float, float]:
        """截断二维高斯采样落点：偏向几何中心偏左上，杜绝死点中心 (0.5, 0.5)"""
        rx = min(max_ratio, max(min_ratio, random.gauss(0.48, sigma)))
        ry = min(max_ratio, max(min_ratio, random.gauss(0.48, sigma)))
        return (box["x"] + box["width"] * rx, box["y"] + box["height"] * ry)

    @staticmethod
    def human_click_box(
        page: Any,
        box: Dict[str, float],
        pre_delay_ms: int = 80,
    ) -> None:
        """使用贝塞尔寻路、截断高斯落点和硬件微动生命周期模拟点击"""
        if not isinstance(box, dict) or box.get("width", 0) <= 0 or box.get("height", 0) <= 0:
            raise ValueError("Invalid bounding box")

        target_x, target_y = BiometricMotor.sample_gaussian_box_point(box)
        x0, y0 = BiometricMotor._pointer_origin(page)
        dist = math.hypot(target_x - x0, target_y - y0)

        # 长距离偶尔模拟轻微 overshoot（过冲脱靶后回正）
        if dist > 320 and random.random() < 0.22:
            ux = (target_x - x0) / dist
            uy = (target_y - y0) / dist
            over_mag = random.uniform(6.0, 12.0)
            over_x = target_x + ux * over_mag
            over_y = target_y + uy * over_mag
            BiometricMotor._move_bezier(page, x0, y0, over_x, over_y)
            time.sleep(BiometricMotor._gap(0.02, 0.06))
            BiometricMotor._move_bezier(page, over_x, over_y, target_x, target_y)
        else:
            BiometricMotor._move_bezier(page, x0, y0, target_x, target_y)

        # 悬停微停顿
        time.sleep(BiometricMotor._gap(pre_delay_ms / 1000.0, (pre_delay_ms * 1.5) / 1000.0))

        # 硬件微动开关按下 (55~120ms) -> 抬起（确保合成可信 click 事件，避免误触发拖拽选区）
        if hasattr(page, "mouse"):
            dwell_ms = int(BiometricMotor._gap(55.0, 120.0))
            page.mouse.click(target_x, target_y, delay=dwell_ms)
            page._last_mouse_pos = (target_x, target_y)

    @staticmethod
    def human_click(locator: Any, pre_delay_ms: int = 80) -> None:
        """对 Locator 执行拟真高斯落点点击"""
        page = getattr(locator, "page", None)
        box = locator.bounding_box()
        if not box and hasattr(locator, "scroll_into_view_if_needed"):
            try:
                locator.scroll_into_view_if_needed(timeout=2000)
                box = locator.bounding_box()
            except Exception:
                pass
        if not box:
            locator.click()
            return
        BiometricMotor.human_click_box(page, box, pre_delay_ms=pre_delay_ms)

    @staticmethod
    def post_action_relax_and_dwell(page: Any, min_sec: float = 0.5, max_sec: float = 1.2) -> None:
        """动作完成后鼠标脱靶回弹漂移，避免指针死锁悬停"""
        try:
            vw, vh = BiometricMotor._viewport(page)
            rest_x = random.uniform(vw * 0.35, vw * 0.65)
            rest_y = random.uniform(vh * 0.35, vh * 0.65)
            BiometricMotor.smooth_move(page, rest_x, rest_y)
            time.sleep(BiometricMotor._gap(min_sec, max_sec))
        except Exception:
            pass

    # -------------------------------------------------------------------------
    # 拟人按键输入与退格纠错
    # -------------------------------------------------------------------------
    @staticmethod
    def _is_cjk(ch: str) -> bool:
        return "\u4e00" <= ch <= "\u9fff" or "\u3400" <= ch <= "\u4dbf"

    @staticmethod
    def press_key(page: Any, key: str) -> None:
        """带真实触点时长的按键（如 Enter，按住 30~65ms）"""
        dwell_ms = BiometricMotor._gap(30.0, 65.0)
        name = "Enter" if key == "\n" else key
        if hasattr(page, "keyboard"):
            page.keyboard.press(name, delay=dwell_ms)

    @staticmethod
    def human_paste(
        page: Any,
        text: str,
        dwell_before_submit_ms: Tuple[int, int] = (250, 450),
    ) -> None:
        """真人体感原子化粘贴输入（针对多行/长文本）：
        1. 采用 CDP 原生 insert_text 保证换行与特殊字符完好保留且一次性上屏
        2. 绝不在段落换行处误触发 Enter 提前发信，彻底根治多行文本被腰斩拆开发送的缺陷
        3. 模拟真人肉眼核对屏幕文本的生理视线驻留 (250~450ms)
        """
        if not hasattr(page, "keyboard"):
            return
        page.keyboard.insert_text(text)
        dwell = BiometricMotor._gap(float(dwell_before_submit_ms[0]), float(dwell_before_submit_ms[1])) / 1000.0
        time.sleep(dwell)

    @staticmethod
    def human_type(
        page: Any,
        text: str,
        min_delay_ms: int = 12,
        max_delay_ms: int = 28,
        typo_rate: float = 0.01,
        natural_pauses: bool = False,
    ) -> None:
        """拟人化自然按键输入：
        - 换行符隔离：遇到 \n 严禁使用 type 敲击（防误发消息），强制走 Shift+Enter
        - 中文/非 ASCII：走 CDP insert_text 伴随自然微延迟（10~20ms）
        - 英文：QWERTY 邻键微错字退格（微概率 1%）与连续击键
        - 自然节奏：natural_pauses=True 时开启标点停顿与沉思；对话发信默认 False 保持极速响应
        """
        if not hasattr(page, "keyboard"):
            return

        i = 0
        n = len(text)
        while i < n:
            ch = text[i]
            # 1. 换行符隔离：绝不在段落中间触发孤立 Enter，强制使用 Shift+Enter 软换行
            if ch == "\n" or ch == "\r":
                page.keyboard.press("Shift+Enter")
                time.sleep(BiometricMotor._gap(0.04, 0.08))
            # 2. 中文或非 ASCII：走 CDP insert_text
            elif BiometricMotor._is_cjk(ch) or not ch.isascii():
                page.keyboard.insert_text(ch)
            else:
                # 3. 英文：偶尔触发邻键错字
                lower_ch = ch.lower()
                if typo_rate > 0 and random.random() < typo_rate and lower_ch in BiometricMotor.QWERTY_ADJACENT:
                    wrong_ch = random.choice(BiometricMotor.QWERTY_ADJACENT[lower_ch])
                    if ch.isupper():
                        wrong_ch = wrong_ch.upper()
                    # 敲入错字
                    page.keyboard.type(wrong_ch, delay=BiometricMotor._gap(min_delay_ms, max_delay_ms))
                    time.sleep(BiometricMotor._gap(0.06, 0.12))
                    # 发现打错，敲退格
                    BiometricMotor.press_key(page, "Backspace")
                    time.sleep(BiometricMotor._gap(0.04, 0.08))

                # 正常键入正确字符
                page.keyboard.type(ch, delay=BiometricMotor._gap(min_delay_ms, max_delay_ms))

            i += 1

            # 3. 字符后间隔（采用长尾对数正态分布采样，消除机械均匀间隔特征）
            mean_gap = (float(min_delay_ms) + float(max_delay_ms)) / 2.0
            keystroke_sleep = BiometricMotor._sample_log_normal_delay(mean_ms=mean_gap, sigma=0.28)
            time.sleep(keystroke_sleep)

            if natural_pauses:
                # 标点符号停顿
                if ch in BiometricMotor._TYPE_PUNCT:
                    time.sleep(random.uniform(0.15, 0.30))
                # 词块思考停顿
                elif random.random() < 0.05:
                    time.sleep(random.uniform(0.20, 0.45))
