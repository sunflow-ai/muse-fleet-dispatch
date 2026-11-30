#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""03_interactive_permissions.py - 右侧设备看板与人工确认决策卡片交互范例

本范例演示：
1. 如何读取右侧“机器状态 / 设备看板”的机器名称、连接在线状态、定时任务清单与最近活动日志
2. 如何扫描页面中需要人工介入的决策卡片（PermissionCard）与交互选项
3. 如何使用生物力学物理电机（BiometricMotor）以拟人非线性轨迹模拟点击确认
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    from web_client import WebClient as MeseeClient
except ImportError:
    from mesee_client import MeseeClient


def main():
    print("=== [1] 初始化设备与权限交互控制 ===")
    with MeseeClient(headless=True) as client:
        if not client.is_logged_in():
            print("错误：未登录")
            return

        # 1. 获取右侧设备看板状态
        print("\n=== [2] 读取右侧设备与看板状态 ===")
        sidebar = client.get_sidebar_status()
        if sidebar:
            print(f"机器名称: {sidebar.machine_name}")
            print(f"在线状态: {'[在线 Connected]' if sidebar.connected else '[离线/未连接]'}")
            print(f"预定任务 ({len(sidebar.scheduled_tasks)} 项):")
            for t in sidebar.scheduled_tasks:
                print(f"  * {t}")
            print(f"最近活动记录 ({len(sidebar.recent_activities)} 条):")
            for act in sidebar.recent_activities:
                print(f"  - {act.get('item')}")
        else:
            print("未在当前页面右侧检测到设备状态栏（可能处于全屏聊天或折叠状态）")

        # 2. 扫描待处理的交互决策与权限卡片
        print("\n=== [3] 扫描待确认的权限与决策卡片 ===")
        cards = client.get_pending_permissions()
        if not cards:
            print("当前没有需要人工确认的决策卡片")
        else:
            print(f"检测到 {len(cards)} 个待处理卡片:")
            for idx, card in enumerate(cards):
                print(f"\n卡片 #{idx + 1}:")
                print(f"  ID: {card.id}")
                print(f"  标题: {card.title}")
                print(f"  描述: {card.description}")
                print(f"  可选操作: {card.options}")

            # 3. 模拟点击卡片中的某个选项（例如 '确认' / '允许' / '执行'）
            target_action = cards[0].options[0]
            print(f"\n=== [4] 模拟拟人点击选项: '{target_action}' ===")
            # click_action 底层特性：
            # - 贝塞尔曲线平滑寻路
            # - 二维截断高斯落点（远离死角和中心坐标点）
            # - 动作执行后脱靶回弹至空白区，避免长时间悬停暴露机器人特征
            ok = client.click_action(target_action)
            print(f"点击结果: {'成功' if ok else '未找到指定按钮'}")


if __name__ == "__main__":
    main()
