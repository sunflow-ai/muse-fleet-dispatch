# Architecture & Fleet Operations Guide

## 1. Two-Tier Separation of Concerns

| Layer | Port | Responsibility |
| :--- | :--- | :--- |
| **Dispatch Gateway** (`dispatch/`) | `8899` | Web Console UI, SQLite WAL task/turn store, primary/fallback routing, MCP gateway (`/mcp/dispatch`), admin & auth |
| **Web-Auto Daemon** (`web-auto/daemon.py`) | `8920` | Headless Patchright browser pool, biometric input motor, stealth hardening, SSE chat streaming, WebP/MJPEG viewport capture |

Keeping `dispatch` stateless wrt browser processes allows you to run `N` `web-auto` daemons across different hosts or network exits while controlling all of them from a single Web Console.

---

## 2. Primary / Fallback Daemon Routing

Each machine entry in `config/machines.json` can declare `daemon_routes`:

- `primary`: Direct LAN or overlay-network URL (e.g., Tailscale IP `http://198.51.100.11:8920`).
- `fallback`: Local SSH-tunneled port (e.g., `http://127.0.0.1:8921`).

`dispatch/server/routing.py` tracks route health and automatically fails over when `primary` times out or returns connection errors, persisting active route state in `dispatch/routes.json`.

---

## 3. Core Endpoints

### Dispatch Gateway (`:8899`)

- `GET /dispatch/` — Web Dispatch Console SPA
- `GET /api/v1/dispatch/machines` — List configured fleet agents
- `GET /api/v1/dispatch/live/<machine_id>` — Agent status (`logged_in`, `busy`, `locked`)
- `GET /api/v1/dispatch/live/<machine_id>/history` — Recent messages & attachments
- `POST /api/v1/dispatch/live/<machine_id>/input` — Send prompt or click decision button
- `GET /api/v1/dispatch/live/<machine_id>/screenshot` — WebP viewport snapshot (with ETag)
- `GET /api/v1/dispatch/live/<machine_id>/stream` — Live MJPEG viewport stream
- `POST /mcp/dispatch` — MCP JSON-RPC endpoint for external agents

### Web-Auto Daemon (`:8920`)

All requests require `X-Web-Auto-Token: <WEB_AUTO_TOKEN>` when `WEB_AUTO_TOKEN` is set.

- `GET /api/status?machine_id=<id>`
- `POST /api/chat` (SSE stream)
- `GET /api/messages?machine_id=<id>&limit=10`
- `GET /api/screenshot?machine_id=<id>&scale=0.6&quality=40&fmt=webp`
- `GET /api/stream?machine_id=<id>&fps=4`
- `POST /api/click`
- `POST /api/cancel`
- `POST /api/recycle`

---

## 4. Security Checklist Before Publishing Forks

1. **Bearer Token**: Always set a strong random `WEB_AUTO_TOKEN` in `.env` across the Dispatch server and all `web-auto` daemons.
2. **Admin Key**: Set `DISPATCH_ADMIN_KEY` before exposing `:8899` beyond `127.0.0.1`.
3. **CORS Origins**: Keep `DISPATCH_CORS_ORIGINS` restricted to your actual console origins (never `*` with credentials).
4. **Cookies & Profiles**: Keep `web-auto/cookies/` and `web-auto/profile*/` local only; never push session cookies to GitHub.
