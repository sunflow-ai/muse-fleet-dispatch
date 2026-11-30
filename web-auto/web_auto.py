#!/usr/bin/env python3
"""web-auto CLI 入口：基于浏览器自动化客户端模块构建的命令行操作工具与接口封装。

可直接供 Shell、定时任务、外部 Web 服务（FastAPI/Flask/Node）或子进程管道调用。
支持 --json 格式化输出。
"""
import argparse
import json
import os
import sys
from typing import Any

try:
    from web_client import WebClient as MeseeClient
except ImportError:
    from mesee_client import MeseeClient


def json_output(data: Any, success: bool = True):
    result = {"success": success, "data": data}
    print(json.dumps(result, ensure_ascii=False, indent=2))


def main():
    ap = argparse.ArgumentParser(description="Web 自动化控制器")
    ap.add_argument("--check", action="store_true", help="检查登录态与当前会话基本信息")
    ap.add_argument("--send", default=None, help="发送一句话到当前聊天并默认等待回复")
    ap.add_argument("--attach", nargs="+", default=None, help="发送消息时附加的一个或多个本地文件路径")
    ap.add_argument("--download", nargs="?", const="downloads", default=None, help="自动下载消息中包含的图片或文件附件（可选指定保存目录，默认 downloads/）")
    ap.add_argument("--no-wait", action="store_true", help="发送消息后不等待回复，立即退出")
    ap.add_argument("--messages", nargs="?", const=10, type=int, help="获取最近 N 条消息（默认 10 条）")
    ap.add_argument("--sidebar", action="store_true", help="获取右侧状态栏（机器在线状态、定时任务、活动记录）")
    ap.add_argument("--permissions", action="store_true", help="扫描页面中待确认的权限卡片与交互决策按钮")
    ap.add_argument("--click", default=None, help="点击页面上特定文本的决策/权限按钮")
    ap.add_argument("--screenshot", nargs="?", const="", help="截取当前界面保存到文件（可选指定保存路径）")
    ap.add_argument("--login", action="store_true", help="以有头模式打开浏览器手动登录一次（保存态至 profile/）")

    # 配置覆盖参数
    ap.add_argument("--cookies", default=None, help="指定 cookies 文件路径（如 cookies/agent-alpha.txt）")
    ap.add_argument("--headless", action="store_true", default=None, help="强制启用无头模式")
    ap.add_argument("--no-headless", action="store_false", dest="headless", help="强制关闭无头模式")
    ap.add_argument("--timeout", type=int, default=60, help="等待 Assistant 回复的超时秒数（默认 60）")
    ap.add_argument("--json", action="store_true", help="以 JSON 结构输出结果，便于上层程序集成")

    args = ap.parse_args()

    # 针对 --login 模式，自动设为有头
    headless = args.headless
    if args.login:
        headless = False

    try:
        client = MeseeClient(
            cookies_file=args.cookies,
            headless=headless,
        )
    except Exception as e:
        if args.json:
            json_output({"error": f"初始化客户端失败: {e}"}, success=False)
        else:
            print(f"[err] 初始化客户端失败: {e}")
        return 1

    with client:
        # 1. 手动登录
        if args.login:
            print("[info] 正在打开登录页面，请在浏览器中完成登录（最多等待 300 秒）…")
            for _ in range(300):
                if client.is_logged_in():
                    print("[ok] 检测到聊天输入框，登录成功，态已持久化至 profile/")
                    return 0
                import time
                time.sleep(1)
            print("[warn] 超时未检测到登录成功")
            return 1

        # 2. 检查登录态
        if args.check:
            state = client.get_session_state()
            if args.json:
                json_output(state.to_dict(), success=state.logged_in)
            else:
                print(f"[info] 页面地址: {state.url}")
                print(f"[info] 页面标题: {state.title}")
                print(f"[info] 聊天输入框: {'有' if state.has_input else '无'}")
                if state.logged_in:
                    print("[ok] 已登录")
                else:
                    print("[warn] 未登录：请检查 cookies 或运行 --login")
            return 0 if state.logged_in else 1

        # 3. 截屏操作
        if args.screenshot is not None:
            shot_path = args.screenshot if args.screenshot else None
            saved = client.screenshot(shot_path)
            if args.json:
                json_output({"screenshot_path": saved})
            else:
                print(f"[ok] 截图已保存至: {saved}")
            return 0

        # 4. 获取消息历史
        if args.messages is not None:
            msgs = client.get_messages(limit=args.messages)
            if args.download is not None:
                out_dir = args.download if args.download != "downloads" else None
                for m in msgs:
                    if m.images or m.files:
                        client.download_message_attachments(m, output_dir=out_dir)

            if args.json:
                json_output([m.to_dict() for m in msgs])
            else:
                print(f"=== 最近 {len(msgs)} 条消息 ===")
                for m in msgs:
                    btns = f" [选项: {', '.join(m.buttons)}]" if m.buttons else ""
                    imgs = f" [图片: {len(m.images)} 张]" if m.images else ""
                    files = f" [文件: {len(m.files)} 个]" if m.files else ""
                    print(f"[{m.role.upper()}]{btns}{imgs}{files}: {m.text}")
                    if m.images:
                        for img in m.images:
                            p_info = f" -> {img['local_path']}" if img.get("local_path") else ""
                            print(f"   🖼 图片: {img['src'][:80]}{p_info}")
                    if m.files:
                        for f in m.files:
                            p_info = f" -> {f['local_path']}" if f.get("local_path") else ""
                            print(f"   📎 文件: {f['name']} ({f.get('size', '')}) {f['url'][:60]}{p_info}")
                    print()
            return 0

        # 5. 右侧状态栏
        if args.sidebar:
            sidebar = client.get_sidebar_status()
            if not sidebar:
                if args.json:
                    json_output({"error": "未检测到右侧状态栏"}, success=False)
                else:
                    print("[warn] 未检测到右侧状态栏")
                return 1
            if args.json:
                json_output(sidebar.to_dict())
            else:
                print("=== 机器与设备状态 ===")
                print(f"机器名称: {sidebar.machine_name}")
                print(f"连接状态: {'在线 Connected' if sidebar.connected else '离线/未知'}")
                print(f"预定任务 ({len(sidebar.scheduled_tasks)} 项):")
                for task in sidebar.scheduled_tasks:
                    print(f"  - {task}")
                print(f"最近活动记录 ({len(sidebar.recent_activities)} 项):")
                for act in sidebar.recent_activities:
                    print(f"  * {act.get('item', '')}")
            return 0

        # 6. 扫描权限卡片
        if args.permissions:
            cards = client.get_pending_permissions()
            if args.json:
                json_output([c.to_dict() for c in cards])
            else:
                if not cards:
                    print("[ok] 当前没有待处理的权限或决策卡片")
                else:
                    print(f"=== 检测到 {len(cards)} 个待处理卡片 ===")
                    for c in cards:
                        print(f"标题: {c.title}")
                        print(f"说明: {c.description}")
                        print(f"可用选项: {', '.join(c.options)}")
                        print("-" * 40)
            return 0

        # 7. 点击特定决策按钮
        if args.click:
            ok = client.click_action(args.click)
            if args.json:
                json_output({"clicked": ok, "button_text": args.click}, success=ok)
            else:
                if ok:
                    print(f"[ok] 成功点击按钮: {args.click}")
                else:
                    print(f"[err] 未找到包含 '{args.click}' 的按钮")
            return 0 if ok else 1

        # 8. 发送消息
        if args.send:
            wait = not args.no_wait
            if not args.json:
                print(f"[info] 正在发送: {args.send}")
                if args.attach:
                    print(f"[info] 携带附件: {args.attach}")
                if wait:
                    print(f"[info] 等待回复中（超时限制 {args.timeout} 秒）…")
            reply = client.send_message(
                args.send,
                attachments=args.attach,
                wait=wait,
                timeout_sec=args.timeout,
            )
            if reply and args.download is not None:
                out_dir = args.download if args.download != "downloads" else None
                client.download_message_attachments(reply, output_dir=out_dir)

            if args.json:
                data = {
                    "sent": args.send,
                    "attachments": args.attach,
                    "reply": reply.to_dict() if reply else None,
                }
                json_output(data)
            else:
                if reply:
                    print("\n=== Assistant 回复 ===")
                    print(reply.text)
                    if reply.buttons:
                        print(f"\n[交互选项]: {', '.join(reply.buttons)}")
                    if reply.images:
                        print(f"\n[图片附件 ({len(reply.images)} 张)]:")
                        for img in reply.images:
                            p_info = f" -> {img['local_path']}" if img.get("local_path") else ""
                            print(f"  🖼 {img['src'][:80]}{p_info}")
                    if reply.files:
                        print(f"\n[文件附件 ({len(reply.files)} 个)]:")
                        for f in reply.files:
                            p_info = f" -> {f['local_path']}" if f.get("local_path") else ""
                            print(f"  📎 {f['name']} {f['url'][:60]}{p_info}")
                else:
                    print("[ok] 消息已发送（未等待回复）")
            return 0

        # 默认无参数，打印帮助
        ap.print_help()
        return 0


if __name__ == "__main__":
    sys.exit(main())
