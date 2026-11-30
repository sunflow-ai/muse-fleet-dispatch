#!/usr/bin/env python3
"""web-auto 登录态 + 存活监控（跑在主控机上，供 cron/hook 每 5 分钟调用）。

设计要点（见 hardening/02-daemon-reliability.md §5）：
  - 只调 /api/status（逐账号），绝不调 /api/accounts：
    /api/accounts 在修复落地前每次调用都会崩掉盒子 daemon（patchright 1.64.4
    的 _set_running_loop 污染主循环），且其 logged_in 字段恒为 false、毫无
    信号价值。/api/status 经执行线程探测，logged_in 准确，且是 bridge 已在
    用的生产接口。
  - 两次连续异常才告警（防页面重载/重启窗口的瞬时 false 误报）。
  - daemon 不可达（连接失败/超时）与 logged_in=false 分开计分开报：
    前者是进程/隧道问题，后者是登录态问题，处置不同。
  - 状态文件只记「连续异常次数」，不记敏感信息；路径可配。
  - fix-02：daemon 强制 bearer 鉴权后，本脚本随请求发 Authorization 头
    （令牌读 controller 令牌文件 ~/.config/web-auto/token；文件不存在时不发头，
    daemon 未强制时仍可工作）。401 单列 kind=unauthorized，与其他 HTTP
    错误区分，便于定位令牌漏配。

用法（controller 上）：
  python3 login-monitor.py --once            # 跑一轮，打印 JSON 结果
  python3 login-monitor.py --once --alert    # 有告警时以 exit 1 退出（供 cron 判定）
  python3 login-monitor.py --once --state-dir /tmp/web-auto-monitor

退出码：0 全部正常；1 有告警（两次连续异常）；2 运行错误（参数/状态文件写失败）。
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

# 示例舰队端口映射，实际部署请按 config/machines.json 或本机映射端口调整
DAEMONS = [
    {"port": 8920, "label": "local", "accounts": ["agent-alpha", "agent-beta"]},
    {"port": 8921, "label": "edge-box-1", "accounts": ["agent-gamma", "agent-delta"]},
    {"port": 8922, "label": "edge-box-2", "accounts": ["hark"]},
    {"port": 8923, "label": "edge-box-3", "accounts": ["agent-epsilon"]},
]

ALERT_AFTER = 2          # 连续异常几次才告警
HTTP_TIMEOUT = 10.0      # /api/status 单次超时（执行线程忙时最长 1.5s + 排队）
STATE_FILE = "login-monitor-state.json"


def daemon_headers():
    """fix-02 bearer 头：读 controller 令牌文件；不存在/读失败时返回空字典。
    路径每次调用时展开（与 bridge 内嵌脚本同款），便于测试时改 HOME。"""
    try:
        with open(os.path.expanduser("~/.config/web-auto/token"),
                  encoding="utf-8") as f:
            tok = f.read().strip()
    except Exception:
        tok = ""
    return {"Authorization": "Bearer " + tok} if tok else {}


def check_account(port, account):
    """调一次 /api/status，返回 (ok, detail)。ok=False 时 detail 说明异常种类。"""
    url = f"http://127.0.0.1:{port}/api/status?machine_id={account}"
    try:
        req = urllib.request.Request(url, headers=daemon_headers())
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return False, {"kind": "unauthorized", "status": 401,
                           "error": "daemon 要求 bearer 鉴权（令牌文件缺失/错误）"}
        return False, {"kind": "http_error", "status": e.code}
    except Exception as e:  # 连接失败/超时/DNS：daemon 或隧道不可达
        return False, {"kind": "unreachable", "error": type(e).__name__}
    if not data.get("success", False):
        return False, {"kind": "daemon_error", "error": data.get("error", "")[:120]}
    if data.get("logged_in") is False:
        return False, {"kind": "logged_out", "url": data.get("url", "")[:120],
                       "title": data.get("title", "")[:80]}
    return True, {"kind": "ok", "busy": data.get("busy"),
                  "uptime_sec": data.get("uptime_sec")}


def load_state(state_dir):
    path = os.path.join(state_dir, STATE_FILE)
    try:
        with open(path, "r", encoding="utf-8") as f:
            st = json.load(f)
        return st if isinstance(st, dict) else {}
    except Exception:
        return {}


def save_state(state_dir, state):
    os.makedirs(state_dir, exist_ok=True)
    path = os.path.join(state_dir, STATE_FILE)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f)
    os.replace(tmp, path)


def run_once(state_dir):
    """跑一轮全部账号检查，返回 (results, alerts)。
    results: 每账号一行；alerts: 达到连续异常阈值的告警列表。"""
    state = load_state(state_dir)
    now = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
    results = []
    alerts = []
    for d in DAEMONS:
        for acc in d["accounts"]:
            key = f"{d['label']}:{acc}"
            ok, detail = check_account(d["port"], acc)
            fails = 0 if ok else int(state.get(key, {}).get("fails", 0)) + 1
            state[key] = {"fails": fails, "last": now, "detail": detail}
            row = {"daemon": d["label"], "port": d["port"], "account": acc,
                   "ok": ok, "fails": fails, "detail": detail}
            results.append(row)
            if fails >= ALERT_AFTER:
                alerts.append({
                    "daemon": d["label"], "account": acc,
                    "kind": detail.get("kind"), "fails": fails,
                    "since": state[key].get("first_fail", now),
                    "detail": detail,
                })
                if "first_fail" not in state[key]:
                    state[key]["first_fail"] = now
            elif ok:
                state[key].pop("first_fail", None)
    save_state(state_dir, state)
    return results, alerts


def main(argv=None):
    ap = argparse.ArgumentParser(description="web-auto 登录态 + 存活监控")
    ap.add_argument("--once", action="store_true", help="跑一轮后退出")
    ap.add_argument("--alert", action="store_true",
                    help="有告警时 exit 1（否则恒 exit 0，只打印 JSON）")
    ap.add_argument("--state-dir", default="/tmp/web-auto-monitor",
                    help="状态文件目录（默认 /tmp/web-auto-monitor）")
    args = ap.parse_args(argv)
    if not args.once:
        ap.error("--once 是必选参数（本脚本只做单轮检查，调度由 cron/hook 负责）")
    try:
        results, alerts = run_once(args.state_dir)
    except Exception as e:
        print(json.dumps({"success": False, "error": str(e)},
                         ensure_ascii=False), file=sys.stderr)
        return 2
    out = {
        "success": True,
        "ts": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime()),
        "results": results,
        "alerts": alerts,
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    if args.alert and alerts:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
