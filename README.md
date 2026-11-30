# Muse Fleet Dispatch

> **面向多 Agent 舰队的 Web 派发台与拟人化浏览器自动化底座（开箱即用 · 支持 Fork 独立部署）。**

**Muse Fleet Dispatch** 将「前端 Web 派发控制面」与「底层 7×24 无头浏览器自动化引擎」解耦为一套可直接部署的开源方案：

1. **`web-auto/`** — 浏览器自动化 SDK、CLI 与 7×24 FastAPI Daemon（默认端口 `8920`）：基于 **Patchright**（消除 CDP 自动化指纹泄漏）+ **生物力学拟人电机**（菲茨定律 + 三次贝塞尔曲线鼠标轨迹、非中心二维高斯落点、QWERTY 邻键错字纠错）+ **网络与风控熔断**（封堵 WebRTC UDP 真实 IP 泄漏、HTTP 429 / challenge 熔断锁）。
2. **`dispatch/` + `frontend/dispatch-web/`** — 多 Agent **Web 派发台**（默认端口 `8080/dispatch/`）、SQLite WAL 任务总线、SSE 实时流式输出网关、主备路由故障切换以及 **MCP（`/mcp/dispatch`）** 接口。

---

## 系统架构

```text
+-------------------------------------------------------------------+
|               Web 派发控制台 (React + Vite + TS)                  |
|                http://127.0.0.1:8080/dispatch/                    |
+---------------------------------+---------------------------------+
                                  | REST + SSE + MJPEG
                                  v
+-------------------------------------------------------------------+
|                 Dispatch 调度网关 (dispatch/app.py)               |
|  - SQLite WAL 任务队列与会话 Turn 存储                            |
|  - 主备路由自动切换 (config/machines.json: primary / fallback)    |
|  - Live 实时网关 (SSE 对话流、WebP ETag 截图、MJPEG 实时视口)     |
|  - MCP 网关 (/mcp/dispatch) 供外部 Agent 认领与回传任务           |
+----------------+---------------------------------+----------------+
                 | HTTP + Bearer Token             | HTTP + Bearer Token
                 v                                 v
+---------------------------------+ +---------------------------------+
|   web-auto Daemon (本地节点)    | |   web-auto Daemon (远程边缘节点)|
|   http://127.0.0.1:8920         | |   http://<EDGE_NODE_IP>:8920    |
|   - Patchright + 拟人电机       | |   - Tailscale / SSH 隧道直连    |
|   - 独立隔离浏览器 Profile      | |   - 独立隔离浏览器 Profile      |
+----------------+----------------+ +----------------+----------------+
                 |                                   |
                 v                                   v
          [ 目标 Agent A ]                    [ 目标 Agent B ]
```

---

## 给 AI Agent 的一键部署指南（可直接复制）

如果你正在使用 AI Coding Agent（如 Claude Code、Cursor、Codex、Antigravity 等）协助部署，直接复制以下 Markdown 指令发给 Agent 即可：

````markdown
请帮我部署并启动 Muse Fleet Dispatch（仓库地址：`https://github.com/sunflow-ai/muse-fleet-dispatch.git`，包含 `web-auto` + `dispatch` Web 派发台），严格按以下步骤执行：

1. 检查前置环境：确认 `git`、`python3`（>= 3.11）、`node`（>= 20）、`npm` 可用。
2. 克隆仓库并初始化配置文件（若已在仓库目录内则跳过 `git clone`，不要覆盖已有配置）：
   - `git clone https://github.com/sunflow-ai/muse-fleet-dispatch.git && cd muse-fleet-dispatch`
   - `cp -n .env.example .env`
   - `cp -n config/machines.example.json config/machines.json`
   - `cp -n config/web-auto.example.yaml web-auto/config.yaml`
   - 在 `.env` 中生成并填入随机的 `WEB_AUTO_TOKEN` 与 `DISPATCH_ADMIN_KEY`，并确认用户提供的目标站点地址 `MESEE_URL`。
3. 创建 Python 虚拟环境并安装依赖：
   - `python3 -m venv .venv && source .venv/bin/activate`
   - `pip install -r web-auto/requirements.txt`
   - `pip install patchright uvicorn fastapi pydantic pyyaml pytest`
   - `patchright install chromium`
4. 构建前端产物：
   - `cd frontend/dispatch-web && npm install && npm run build && cd ../..`
5. 检查 Cookie 是否就绪（`web-auto/cookies/` 下对应 `config/machines.json` 中的 `cookie_file`）：
   - 若尚未准备 Cookie，提示我先导出 Netscape 格式 Cookie 到 `web-auto/cookies/agent-alpha.txt`，或执行 `python3 web-auto/web_auto.py --login` 手动登录一次。
   - 若 Cookie 已存在，运行 `cd web-auto && set -a && source ../.env && set +a && python3 web_auto.py --cookies cookies/agent-alpha.txt --check --json` 验证登录态。
6. 运行测试确认基线正常：
   - `PYTHONPATH=.:web-auto pytest -q web-auto/tests dispatch/tests`
7. 分别在后台启动两个常驻服务（加载 `.env`）：
   - 服务 A（`web-auto` Daemon）：`cd web-auto && uvicorn daemon:app --host 127.0.0.1 --port 8920`
   - 服务 B（Dispatch Web 派发台）：`python3 -m dispatch.app`（默认监听 `127.0.0.1:8080`）
8. 验证两个端口健康状态并返回访问地址 `http://127.0.0.1:8080/dispatch/`。
````

---

## 快速开始（手动部署）

### 1. 环境准备

- **Python** >= 3.11
- **Node.js** >= 20 与 `npm`（用于构建 `frontend/dispatch-web`）
- **Chromium**（由 `patchright install chromium` 自动安装）

### 2. 克隆仓库与初始化配置

```bash
git clone https://github.com/sunflow-ai/muse-fleet-dispatch.git
cd muse-fleet-dispatch

# 复制配置模板
cp .env.example .env
cp config/machines.example.json config/machines.json
cp config/web-auto.example.yaml web-auto/config.yaml
```

编辑 `.env`，填入你的目标站点 URL 与随机密钥：

```bash
MESEE_URL="https://你的目标站点域名"
WEB_AUTO_TOKEN="用 openssl rand -hex 24 生成的随机密钥"
DISPATCH_ADMIN_KEY="你的管理后台密码"
DISPATCH_BIND="127.0.0.1"
DISPATCH_PORT="8080"
```

### 3. 安装依赖与构建前端

```bash
# Python 依赖
python3 -m venv .venv
source .venv/bin/activate
pip install -r web-auto/requirements.txt
pip install patchright uvicorn fastapi pydantic pyyaml pytest
patchright install chromium

# 构建 Web 派发台前端
cd frontend/dispatch-web
npm install
npm run build
cd ../..
```

### 4. 获取并配置 Cookie（核心步骤）

每个 Agent 账号需要独立的认证态，支持以下**任意一种**方式：

#### 方式 A：导出 Netscape 格式 Cookie 文件（推荐，适合无桌面服务器）
1. 在本地电脑浏览器登录目标站点（`MESEE_URL`）。
2. 使用浏览器插件（如 **Get cookies.txt LOCALLY**）导出 **Netscape 格式** 的 Cookie 文本。
3. 将文件上传保存为 `web-auto/cookies/agent-alpha.txt`（文件名需与 `config/machines.json` 中的 `cookie_file` 一致）。
   - 多账号只需分别保存为 `cookies/agent-alpha.txt`、`cookies/agent-beta.txt` 等，互不串号。

#### 方式 B：有头模式手动登录（适合带图形桌面 / X11 / VNC 环境）
```bash
cd web-auto
set -a && source ../.env && set +a
python3 web_auto.py --login
```
执行后会弹出真实浏览器窗口，手动完成一次登录即可将持久化状态写入 `web-auto/profile/`。

#### 验证登录态是否生效
```bash
cd web-auto
set -a && source ../.env && set +a
python3 web_auto.py --cookies cookies/agent-alpha.txt --check --json
```
返回 `"logged_in": true` 即表示认证成功。

### 5. 启动服务并访问 Web 派发台

**终端 1 — 启动 `web-auto` 浏览器守护进程（`:8920`）：**

```bash
cd web-auto
set -a && source ../.env && set +a
uvicorn daemon:app --host 127.0.0.1 --port 8920
```

**终端 2 — 启动 Dispatch Web 派发台（`:8080`）：**

```bash
set -a && source .env && set +a
python3 -m dispatch.app
```

浏览器打开 **`http://127.0.0.1:8080/dispatch/`**，即可在 Web 界面向舰队中的各个 Agent 派发任务、查看实时打字机流式回复、查看实时视口画面及点击交互确认按钮。

---

## 搭建多 Agent 舰队（多机器 / 多账号扩展）

1. **每台边缘节点**：部署本仓库中的 `web-auto/`，配置相同的 `WEB_AUTO_TOKEN` 和各自账号的 `cookies/<agent>.txt`，在边缘节点启动 `daemon.py`（监听 `:8920`）。
2. **网络打通**：推荐使用 Tailscale / WireGuard 组网，或通过 SSH 端口转发将边缘节点的 `8920` 映射到本地端口（如 `ssh -L 8921:127.0.0.1:8920 edge-node`）。
3. **注册舰队拓扑**：在主控端的 `config/machines.json` 中登记所有节点：

```json
{
  "version": 1,
  "default_machine": "agent-alpha",
  "machines": [
    {
      "id": "agent-alpha",
      "display_name": "Agent Alpha (主控本机)",
      "platform": "mesee",
      "url": "$MESEE_URL",
      "cookie_file": "cookies/agent-alpha.txt",
      "is_local_daemon": true,
      "passthrough": true
    },
    {
      "id": "agent-beta",
      "display_name": "Agent Beta (边缘节点 1)",
      "platform": "mesee",
      "url": "$MESEE_URL",
      "cookie_file": "cookies/agent-beta.txt",
      "is_local_daemon": true,
      "passthrough": true,
      "daemon_routes": {
        "primary": "http://198.51.100.11:8920",
        "fallback": "http://127.0.0.1:8921"
      }
    }
  ]
}
```

当 `primary` 路由不可达或超时时，Dispatch 网关会自动熔断并切换至 `fallback` 备用链路，并在恢复后自动回切。更多细节见 [docs/architecture.md](docs/architecture.md)。

---

## 目录结构

```text
muse-fleet-dispatch/
├── config/
│   ├── machines.example.json    # 多 Agent 舰队拓扑模板
│   └── web-auto.example.yaml    # 浏览器指纹与代理配置模板
├── dispatch/
│   ├── app.py                   # Dispatch Web 服务独立启动入口 (:8080)
│   ├── server/                  # SQLite WAL 总线、Live 网关、主备路由、MCP
│   └── tests/                   # Dispatch 后端测试集
├── docs/
│   └── architecture.md          # 架构、路由与 API 接口说明
├── frontend/
│   └── dispatch-web/            # React + Vite + TS 派发台前端源码
├── web-auto/
│   ├── daemon.py                # FastAPI 7x24 浏览器守护进程 (:8920)
│   ├── web_auto.py              # 统一 CLI 入口
│   ├── login-monitor.py         # 会话活性巡检脚本
│   ├── web_client/              # Patchright / Biometrics / Stealth / DOM SDK
│   ├── examples/                # Python SDK 调用示例
│   └── tests/                   # web-auto 单元测试与不变量测试
├── .env.example                 # 环境变量模板
├── .gitignore
└── LICENSE
```

---

## 运行测试

```bash
# Python 测试
PYTHONPATH=.:web-auto pytest -q web-auto/tests dispatch/tests

# 前端测试
cd frontend/dispatch-web && npm test
```

## 安全须知

- **切勿提交密钥与会话文件**：`.gitignore` 已默认忽略 `.env`、`config/machines.json`、`web-auto/config.yaml`、`web-auto/cookies/`、`web-auto/profile*/`、`data/` 与 `*.db`。
- **鉴权与 CORS**：生产或公网暴露前，务必设置高强度 `WEB_AUTO_TOKEN` 与 `DISPATCH_ADMIN_KEY`，并将 `DISPATCH_CORS_ORIGINS` 限制为实际控制台域名。

## License

[MIT](LICENSE)
