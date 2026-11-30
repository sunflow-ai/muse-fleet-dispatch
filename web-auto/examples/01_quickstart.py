#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""01_quickstart.py - Mesee SDK 极速入门范例

本范例演示：
1. 如何使用上下文管理器安全初始化 MeseeClient
2. 检查会话状态与登录有效性
3. 发送提示词（Prompt）并阻塞等待 Assistant 完成回复
4. 获取最近历史消息
5. 保存当前页面视口快照
"""
import os
import sys

# 确保能直接导入 mesee_client（若已通过 pip install -e . 安装则无需此步骤）
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    from web_client import WebClient as MeseeClient
except ImportError:
    from mesee_client import MeseeClient


def main():
    print("=== [1] 初始化 MeseeClient ===")
    # 提示：
    # - headless=True：无头模式，适合服务器后台/Docker 运行
    # - headless=False：有头模式，适合本地调试直观查看页面交互
    # - cookies_file：可指定 Cookie 路径，默认读取 config.yaml 或 cookies/cookies.txt
    with MeseeClient(headless=True) as client:

        # 1. 检查登录状态
        state = client.get_session_state()
        print(f"当前页面标题: {state.title}")
        print(f"页面 URL: {state.url}")
        print(f"输入框就绪: {state.has_input}")
        print(f"登录状态: {'已登录' if state.logged_in else '未登录，请更新 Cookie'}")

        if not state.logged_in:
            print("错误：Cookie 已失效，请从浏览器导出最新 Netscape Cookie 存入 cookies/ 目录")
            return

        # 2. 发送消息并等待回复
        # send_message 内置生物力学拟人电机：
        # - 贝塞尔曲线平滑移至输入框
        # - 二维截断高斯落点点击
        # - 模拟真人打字打字机延迟与 QWERTY 邻键错字修正
        prompt = "你好，请用一句话告诉我你的名字和主要职责。"
        print(f"\n=== [2] 发送 Prompt: '{prompt}' ===")
        
        reply = client.send_message(
            text=prompt,
            wait=True,         # True: 阻塞轮询直至 Assistant 回复生成完毕
            timeout_sec=60,    # 回复等待超时上限（秒）
        )

        if reply:
            print("\n=== [3] 收到回复 ===")
            print(f"角色: {reply.role}")
            print(f"正文: {reply.text}")
            if reply.buttons:
                print(f"选项/建议动作: {reply.buttons}")
        else:
            print("未能获取到回复或超时")

        # 3. 截取当前界面快照留存
        shot_path = client.screenshot("screenshots/quickstart_result.png")
        print(f"\n=== [4] 界面快照已保存至: {shot_path} ===")


if __name__ == "__main__":
    main()
