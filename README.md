<h1 align="center">Muse Fleet Dispatch</h1>

<p align="center">
  <b>一个 Web 页面，同时指挥多个 Muse / Hark 账号——发消息、看实时屏幕、点确认按钮。</b>
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-yellow.svg?style=flat-square" alt="License: MIT"></a>
  <a href="https://www.python.org/"><img src="https://img.shields.io/badge/Python-3.11%2B-blue?style=flat-square&logo=python" alt="Python 3.11+"></a>
  <a href="https://nodejs.org/"><img src="https://img.shields.io/badge/Node.js-20%2B-green?style=flat-square&logo=node.js" alt="Node.js 20+"></a>
</p>

![派发台总览](docs/images/dispatch-console.png)

![一对一对话](docs/images/hark-chat.png)

<p align="center">
  十分钟上手 → <a href="#快速开始手动部署">快速开始</a>；不想自己配 → <a href="#部署前你需要准备什么只需准备-cookie">只需准备 Cookie，交给 AI Agent 部署</a>
</p>

**Muse Fleet Dispatch** 把 Web 派发台和底层浏览器自动化做成一套可直接部署的开源方案，分两部分：

1. **`web-auto/`** — 浏览器自动化：SDK、CLI 与 FastAPI Daemon（默认端口 `8920`）。基于 Patchright（无 CDP 自动化指纹）+ 拟人操作（鼠标轨迹、打字节奏模拟真人）+ 风控熔断（WebRTC 泄漏封堵、429 与验证挑战熔断）。
2. **`dispatch/` + `frontend/dispatch-web/`** — 多 Agent **Web 派发台**（默认端口 `8080/dispatch/`）：任务总线、实时流式输出、主备路由切换、**MCP（`/mcp/dispatch`）** 接口。

## 目录

- [系统架构](#系统架构)
- [部署前你需要准备什么（只需准备 Cookie）](#部署前你需要准备什么只需准备-cookie)
- [快速开始（手动部署）](#快速开始手动部署)
- [搭建多 Agent 舰队](#搭建多-agent-舰队)
- [目录结构](#目录结构)
- [运行测试](#运行测试)
- [常见问题与排障](#常见问题与排障)
- [安全须知](#安全须知)
- [免责声明](#免责声明)
- [License](#license)

---

## 系统架构

```mermaid
flowchart TD
    Console["Web 派发控制台<br/>React + Vite + TS<br/>http://127.0.0.1:8080/dispatch/"]
    Gateway["Dispatch 调度网关<br/>任务队列 · 主备路由<br/>SSE 对话流 · WebP / MJPEG 视口 · MCP"]
    DaemonLocal["web-auto Daemon（本地）<br/>Patchright + 拟人电机<br/>http://127.0.0.1:8920"]
    DaemonEdge["web-auto Daemon（边缘节点）<br/>Tailscale / SSH 隧道直连<br/>http://EDGE_NODE_IP:8920"]
    AgentA["目标 Agent A"]
    AgentB["目标 Agent B"]
    Console -->|"REST + SSE + MJPEG"| Gateway
    Gateway -->|"HTTP + Bearer Token"| DaemonLocal
    Gateway -->|"HTTP + Bearer Token"| DaemonEdge
    DaemonLocal --> AgentA
    DaemonEdge --> AgentB
```

---

## 部署前你需要准备什么（只需准备 Cookie）

使用本方案**不需要你手动改代码或折腾配置**（AI Agent 会自动帮你初始化 `.env`、`config/machines.json` 等全部配置）。**人类只需要准备 Cookie 文件**：

1. **导出 Muse 账号 Cookie（`Netscape` 格式 `.txt`）**
   - 在电脑浏览器登录你的 Muse 网页端后，使用浏览器扩展（如 **Get cookies.txt LOCALLY**）导出 **Netscape 格式** 的 Cookie 文本。
   - 有几个 Muse 账号就导出几份，分别命名为 `agent-alpha.txt`、`agent-beta.txt`……（有桌面环境也可跳过导出，部署后用 `python3 web-auto/web_auto.py --login` 手动登录一次）。
2. **可选：同时控制 Hark**
   - 本项目**原生支持同时接入并控制 Hark（`https://hark.com`）**。只需用同样的方法导出并复制一份 Hark 的 Cookie 文件（`hark.txt`），即可在同一个 Web 派发台里与多个 Muse 账号一起并发聊天、派发任务。
3. **把下面这段 Prompt 发给 AI Agent**
   - 复制下方提示词发给任意 AI Agent（Claude Code / Cursor / Codex / Antigravity 等），它会自动完成克隆、依赖安装、配置生成与服务启动，并在最后提示你把 Cookie 放进 `web-auto/cookies/`：

```markdown
请先阅读 https://github.com/sunflow-ai/muse-fleet-dispatch/blob/main/README.md ：
1. 帮我理解这个项目是怎么实现「多个 Muse（及 Hark）账号在一个 Web 页面同时聊天与派发任务」的；
2. 按文档步骤帮我克隆并自动完成全部配置、构建与部署，我只需要提供 Cookie 文件，请告诉我把 Cookie 放哪里并完成启动。
```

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

编辑 `.env`，填入强随机密钥（**务必生成随机密钥，切勿留空或使用弱口令**）。目标站点地址不用配：`MESEE_URL` 默认就是 Muse（`https://muse.ai`），`HANK_URL` 默认就是 Hark（`https://hark.com`），有需要才覆盖：

```bash
WEB_AUTO_TOKEN="$(openssl rand -hex 24)"
DISPATCH_ADMIN_KEY="$(openssl rand -hex 24)"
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

1. 在本地电脑浏览器登录 Muse（`https://muse.ai`）。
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

浏览器打开 **`http://127.0.0.1:8080/dispatch/`**，即可在 Web 界面向舰队中的各个 Agent 派发任务、查看实时流式回复、查看实时视口画面及点击交互确认按钮。

---

## 搭建多 Agent 舰队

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
├── config/                  # 舰队拓扑、浏览器配置模板
├── dispatch/                # 派发台后端：网关、任务总线、路由、MCP
├── docs/
│   └── architecture.md      # 架构与接口说明
├── frontend/dispatch-web/   # 派发台前端源码
├── web-auto/                # 浏览器自动化：Daemon、CLI、驱动
├── .env.example             # 环境变量模板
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

## 常见问题与排障

**首次启动要等多久？**
首次启动最多等 60 秒，期间会推送启动进度。超过 60 秒还没就绪，就是浏览器没起来，检查 Chromium 是否装好、机器资源是否够用。

**发了新消息，上一条还在生成怎么办？**
默认会打断：新消息立即打断上一条，旧的那条正常结束。只有明确设置了不打断，才会排队等，最多等 60 秒。

**刷新页面会打断生成吗？**
不会。客户端断开后，后台会继续生成；刷新后从 DOM 历史续读。

**登录态失效了怎么办？**
先跑 `--check` 验证登录状态；失效就重新导出 Netscape 格式 Cookie，或用 `--login` 有头登录一次。查登录态用 `/api/status`，不要调 `/api/accounts`——它会让 daemon 崩掉，而且结果一直是未登录。

**历史拉不到，返回 502？**
两条路由都失败时会返回 502，也不返回旧缓存。检查 daemon 是否在线、路由是否已切到备用链路。

**端口被占用？**
网关默认 `8080`（`DISPATCH_PORT`），daemon 默认 `8920`。改环境变量或启动参数即可。

**看到 423？**
这是安全挑战锁定。等锁定解除后再试，不要反复重试。

## 安全须知

- **默认适用范围**：本套件默认面向 **本机（`127.0.0.1:8080`）或受信任局域网** 使用（`/api/dispatch/direct-config` 会向页面下发 `WEB_AUTO_TOKEN` 供直连）；若暴露至公网，请先在反向代理层加装统一认证。
- **切勿提交密钥与会话文件**：`.gitignore` 已默认忽略 `.env`、`config/machines.json`、`web-auto/config.yaml`、`web-auto/cookies/`、`web-auto/profile*/`、`data/` 与 `*.db`。
- **强密钥与受限 CORS**：启动前务必通过 `openssl rand -hex 24` 设置 `WEB_AUTO_TOKEN` 与 `DISPATCH_ADMIN_KEY`，并将 `DISPATCH_CORS_ORIGINS` 限制为实际控制台来源。

## 免责声明

本项目仅供学习与技术交流。请遵守 Muse、Hark 等目标平台的服务条款；模拟浏览器操作账号可能违反平台规则，存在账号受限的风险，风险由使用者自行承担。作者不对因使用本项目造成的任何损失负责。

## License

[MIT](LICENSE)
