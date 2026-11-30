#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""example.py - Mesee (MESEE_URL) Python SDK 完整用法说明与实战范例

本文件为 mesee-web-auto SDK 的主演示脚本。
可在终端直接运行：
    python3 example.py

SDK 架构特色：
1. 驱动层采用 Patchright 彻底消除 CDP 自动化痕迹（全 isTrusted: true）
2. 继承 x-operator 工业级防风控电机（三次贝塞尔轨迹、截断高斯落点、QWERTY错字退格纠错、指针回弹）
3. 封堵 WebRTC UDP 宿主机网卡泄漏与 RenderDocument 瞬态特征
4. 支持文本、多媒体、本地文件附件上传，以及受限资源/Blob 浏览器沙箱下载
"""
import os
import sys
import time

# 自动将 SDK 所在根目录加入模块检索路径
CUR_DIR = os.path.dirname(os.path.abspath(__file__))
if CUR_DIR not in sys.path:
    sys.path.insert(0, CUR_DIR)

try:
    from web_client import WebClient as MeseeClient, BiometricMotor, Message, SidebarStatus
except ImportError:
    from mesee_client import MeseeClient, BiometricMotor, Message, SidebarStatus


def banner(title: str):
    print("\n" + "=" * 60)
    print(f"  {title}")
    print("=" * 60)


def demo():
    banner("1. 初始化 MeseeClient SDK 实例")
    print("说明：MeseeClient 支持上下文管理器 (with 语法)，能确保会话异常时浏览器安全退出。")
    print("参数：")
    print("  - headless: True 为无头后台模式，False 会弹出有头浏览器窗口便于观察拟人鼠标轨迹")
    print("  - cookies_file: 默认加载 cookies/agent-alpha.txt 或 cookies/cookies.txt")

    with MeseeClient(headless=True) as client:

        # -------------------------------------------------------------
        # 1. 检查登录状态与页面基本信息
        # -------------------------------------------------------------
        banner("2. 检查会话与登录状态 (get_session_state)")
        state = client.get_session_state()
        print(f"[*] 页面标题: {state.title}")
        print(f"[*] 页面 URL : {state.url}")
        print(f"[*] 聊天输入框就绪: {state.has_input}")
        print(f"[*] 登录态验证: {'已登录 [OK]' if state.logged_in else '未登录 [FAIL]'}")

        if not state.logged_in:
            print("\n[!] 警告: 未处于登录态，请确认 cookies/ 目录下已放置有效的 Netscape Cookie 文件！")
            return

        # -------------------------------------------------------------
        # 2. 读取最近历史消息 (支持文本、按钮、图片、文件附件)
        # -------------------------------------------------------------
        banner("3. 读取历史消息流 (get_messages)")
        messages = client.get_messages(limit=3)
        print(f"成功获取最近 {len(messages)} 条消息:")
        for idx, m in enumerate(messages):
            print(f"\n  [{idx + 1}] 发送者: {m.role.upper()} (ID: {m.id[:24]}...)")
            print(f"      正文: {m.text[:120]}{'...' if len(m.text) > 120 else ''}")
            if m.buttons:
                print(f"      交互建议: {m.buttons}")
            if m.images:
                print(f"      包含图片: {len(m.images)} 张")
            if m.files:
                print(f"      包含附件: {len(m.files)} 个")

        # -------------------------------------------------------------
        # 3. 读取右侧设备状态看板 (机器名、连接状态、定时任务、活动记录)
        # -------------------------------------------------------------
        banner("4. 获取右侧设备看板状态 (get_sidebar_status)")
        sidebar = client.get_sidebar_status()
        if sidebar:
            print(f"[*] 设备名称: {sidebar.machine_name}")
            print(f"[*] 连接状态: {'在线 (Connected)' if sidebar.connected else '离线/未知'}")
            print(f"[*] 预定任务 ({len(sidebar.scheduled_tasks)} 项):")
            for t in sidebar.scheduled_tasks[:3]:
                print(f"    - {t}")
            print(f"[*] 最近活动流 ({len(sidebar.recent_activities)} 条):")
            for a in sidebar.recent_activities[:3]:
                print(f"    * {a.get('item')}")
        else:
            print("当前未展开或无右侧设备看板")

        # -------------------------------------------------------------
        # 4. 扫描待人工确认卡片 (get_pending_permissions)
        # -------------------------------------------------------------
        banner("5. 扫描待处理权限/决策卡片 (get_pending_permissions)")
        cards = client.get_pending_permissions()
        if not cards:
            print("[*] 状态良好，当前无挂起的权限卡片或人工决策项。")
        else:
            print(f"[*] 发现 {len(cards)} 个待处理卡片:")
            for c in cards:
                print(f"    - [{c.title}] 选项: {c.options}")

        # -------------------------------------------------------------
        # 5. 页面视口截图 (screenshot)
        # -------------------------------------------------------------
        banner("6. 保存视口快照 (screenshot)")
        shot = client.screenshot("screenshots/sdk_demo.png")
        print(f"[*] 截图已保存至: {shot}")

        banner("SDK 演示完成！")
        print("进阶用法请参阅:")
        print("  - examples/01_quickstart.py              (基础对话与等待)")
        print("  - examples/02_attachments_and_media.py   (图片与文件附件上下行)")
        print("  - examples/03_interactive_permissions.py (右侧状态栏与人工确认)")
        print("  - examples/04_fastapi_integration.py     (外部 Web 服务集成最佳实践)")


if __name__ == "__main__":
    demo()
