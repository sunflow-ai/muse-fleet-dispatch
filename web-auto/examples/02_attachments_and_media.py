#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""02_attachments_and_media.py - 图片与文件附件处理范例

本范例演示：
1. 如何向 Mesee 上传发送本地图片或文件附件（如系统日志、配置文件、数据表格）
2. 如何从 Assistant 的回复中提取图片（images）与文件下载项（files）
3. 如何利用浏览器页面运行时上下文（download_message_attachments）将受限资源与 Blob 自动安全下载落盘
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    from web_client import WebClient as MeseeClient
except ImportError:
    from mesee_client import MeseeClient


def main():
    print("=== [1] 初始化多媒体与附件自动化演示 ===")

    # 准备一个临时的测试附件文件
    with tempfile.NamedTemporaryFile("w+", suffix=".txt", delete=False) as tmp:
        tmp.write("2026-11-11 17:00:00 [INFO] Cluster worker node controller heartbeat OK\n")
        tmp.write("2026-11-11 17:01:00 [WARN] Memory consumption at 72%\n")
        tmp_file_path = tmp.name

    print(f"创建临时上传附件: {tmp_file_path}")

    try:
        with MeseeClient(headless=True) as client:
            if not client.is_logged_in():
                print("错误：未登录")
                return

            # 1. 发送携带附件的 Prompt
            # attachments 参数支持传入一个或多个绝对/相对文件路径
            # 底层走 Patchright 原生 input[type='file'] 事件分发，杜绝系统文件选择弹窗，免被风控特征捕获
            prompt = "请读取附件日志，并用一句话总结日志里的关键状态。"
            print(f"\n=== [2] 发送消息并携带附件 ===")
            reply = client.send_message(
                text=prompt,
                attachments=[tmp_file_path],
                wait=True,
                timeout_sec=60,
            )

            if not reply:
                print("等待回复超时")
                return

            print(f"\nAssistant 回复:\n{reply.text}")

            # 2. 检查回复中是否包含生成的图片或文件
            print(f"\n回复中提取到的图片数量: {len(reply.images)}")
            for idx, img in enumerate(reply.images):
                print(f"  [{idx + 1}] 图片地址: {img.get('src')}")
                print(f"      描述(alt): {img.get('alt')}")

            print(f"\n回复中提取到的文件数量: {len(reply.files)}")
            for idx, f in enumerate(reply.files):
                print(f"  [{idx + 1}] 文件名: {f.get('name')}")
                print(f"      下载链接: {f.get('url')}")
                print(f"      显示大小: {f.get('size')}")

            # 3. 在页面安全上下文内下载附件
            # 说明：
            # - Mesee 的许多生成文件/图片往往是 blob:<站点>/... 或者需要会话 Cookie 认证
            # - 直接用 requests.get() 会出现 401/403 或无法解析 Blob
            # - client.download_message_attachments 会在浏览器沙箱内 fetch 并自动转存至指定目录
            if reply.images or reply.files:
                output_folder = "downloads/demo_output"
                print(f"\n=== [3] 正在通过浏览器上下文下载媒体至 {output_folder} ===")
                client.download_message_attachments(reply, output_dir=output_folder)

                for img in reply.images:
                    if img.get("local_path"):
                        print(f"  [ok] 图片已落盘: {img['local_path']}")

                for f in reply.files:
                    if f.get("local_path"):
                        print(f"  [ok] 文件已落盘: {f['local_path']}")
            else:
                print("\n提示：当前回复未包含多媒体或文件附件")

    finally:
        # 清理临时测试文件
        if os.path.exists(tmp_file_path):
            os.remove(tmp_file_path)


if __name__ == "__main__":
    main()
