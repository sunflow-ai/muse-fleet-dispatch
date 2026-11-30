# 架构与舰队运维指南 (Architecture & Fleet Operations)

## 1. 双层解耦设计

| 层级 | 默认端口 | 职责 |
| :--- | :--- | :--- |
| **Dispatch 调度网关** (`dispatch/app.py`) | `8080` | Web 派发控制台 SPA、SQLite WAL 任务/Turn 存储、主备路由切换、MCP 网关 (`/mcp/dispatch`) 与鉴权 |
| **Web-Auto Daemon** (`web-auto/daemon.py`) | `8920` | 无头 Patchright 浏览器池、生物力学拟人电机、WebRTC/指纹防护、SSE 对话流与 WebP/MJPEG 实时视口采集 |

`dispatch` 本身不直接持有浏览器进程，因此可以在多台主机或不同网络出口运行 `N` 个 `web-auto` Daemon，并统一在同一个 Web 派发台控制。

---

## 2. 主备路由自动切换 (Primary / Fallback)

在 `config/machines.json` 中为远程节点配置 `daemon_routes`：

- `primary`：直连局域网或组网地址（如 Tailscale IP `http://198.51.100.11:8920`）。
- `fallback`：本地 SSH 端口转发通道（如 `http://127.0.0.1:8921`）。

`dispatch/server/routing.py` 会按健康探测与请求结果自动故障切换（`primary` 连续 2 次探测失败，或 1 次探测失败 + 1 次请求失败时切至 `fallback`；恢复后满足 3 次探测成功且距上次切换 ≥ 60s 回切），并将当前路由状态持久化在 `dispatch/routes.json`。

---

## 3. 核心接口说明

### Dispatch 调度网关 (`:8080`)

- `GET /dispatch/` — Web 派发控制台单页应用
- `GET /api/v1/dispatch/machines` — 列出已配置的舰队节点
- `GET /api/v1/dispatch/live/:account`（或 `/api/v1/dispatch/live/:account/status`）— 查询节点状态（`logged_in`, `busy`, `locked`, `route_health`）
- `GET /api/v1/dispatch/live/:account/history` — 拉取实时会话消息（返回 `{ok, messages, version, generating, seq, changed}`；双路由均失败时返回 `HTTP 502` 与 `poll_down: true`，不做陈旧缓存兜底）
- `POST /api/v1/dispatch/live/:account/input` — 向节点发送提示词或触发交互决策
- `POST /api/v1/dispatch/live/:account/click` — 拟人点击页面决策/权限按钮
- `POST /api/v1/dispatch/live/:account/interrupt` — 中断当前正在生成的回复
- `GET /api/v1/dispatch/live/:account/viewport` — 获取 WebP 实时视口截图（支持 ETag）
- `GET /api/v1/dispatch/live/:account/stream` — 获取 MJPEG 实时视口视频流
- `GET /api/dispatch/direct-config` — 返回前端直连配置（含 `bases`, `accounts`, `token`）
- `POST /mcp/dispatch` — 外部 AI Agent 使用的 MCP JSON-RPC 端点

### Web-Auto Daemon (`:8920`)

当设置 `WEB_AUTO_TOKEN` 时，所有请求均需携带 `X-Web-Auto-Token: <WEB_AUTO_TOKEN>`（或 `Authorization: Bearer <WEB_AUTO_TOKEN>`）：

- `GET /api/status?machine_id=<id>`
- `POST /api/chat`（SSE 逐字流式返回）
- `GET /api/messages?machine_id=<id>&limit=10`
- `GET /api/screenshot?machine_id=<id>&scale=0.6&quality=40&fmt=webp`
- `GET /api/stream?machine_id=<id>&fps=4`
- `POST /api/click`
- `POST /api/cancel`
- `POST /api/recycle`

---

## 4. 安全与部署边界清单

1. **仅限本机 / 可信局域网使用（默认设计边界）**：
   - `GET /api/dispatch/direct-config` 会向控制台页面返回 `WEB_AUTO_TOKEN` 以支持前端直连。该设计适用于本机 (`127.0.0.1`) 或受信任局域网/内网穿透环境；**若需公网部署，必须在该接口前加装反向代理鉴权或关闭直连模式**。
2. **强制生成高强度随机密钥**：
   - 启动前务必用 `openssl rand -hex 24` 生成并设置 `.env` 中的 `WEB_AUTO_TOKEN` 与 `DISPATCH_ADMIN_KEY`，严禁使用空值或弱口令。
3. **受限 CORS 策略**：
   - `dispatch/app.py` 与 `web-auto/daemon.py` 均通过 `DISPATCH_CORS_ORIGINS` 白名单控制跨域来源（默认仅放行 `http://127.0.0.1:8080,http://localhost:8080`），不要改为 `*`。
4. **Cookie 与浏览器 Profile 隔离**：
   - `web-auto/cookies/` 与 `web-auto/profile*/` 仅保留在本地，严禁提交到任何 Git 仓库。
