# Muse Fleet Dispatch

> **Build, orchestrate, and dispatch a multi-agent Muse fleet from a unified Web Console.**

**Muse Fleet Dispatch** combines two decoupled layers into a fork-and-run open-source stack:

1. **`web-auto/`** — A browser-automation SDK, CLI, and 7×24 FastAPI daemon (`:8920`) powered by **Patchright** (CDP-leak-free Playwright replacement), a **Biometric Motor** (Fitts's Law + cubic Bezier mouse trajectories, truncated 2D Gaussian click offsets, QWERTY adjacent-key typo simulation), and **Stealth** defenses (WebRTC UDP leak blocking, fingerprint alignment, HTTP 429/challenge circuit breaker).
2. **`dispatch/` + `frontend/dispatch-web/`** — A multi-agent **Web Dispatch Console** (`:8080/dispatch/`), SQLite WAL task bus, SSE live streaming gateway, automatic primary/fallback daemon router, and **MCP (`/mcp/dispatch`)** server.

---

## Architecture

```text
+-------------------------------------------------------------------+
|               Web Dispatch Console (React + Vite)                 |
|             http://127.0.0.1:8080/dispatch/                       |
+---------------------------------+---------------------------------+
                                  | REST + SSE + MJPEG
                                  v
+-------------------------------------------------------------------+
|                 Dispatch Gateway (dispatch/app.py)                |
|  - SQLite WAL Task Bus & Thread Turns                             |
|  - Primary / Fallback Daemon Router (config/machines.json)        |
|  - Live Gateway (SSE chat, WebP ETag snapshots, MJPEG stream)     |
|  - MCP Endpoint (/mcp/dispatch) for external AI agents            |
+----------------+---------------------------------+----------------+
                 | HTTP + Bearer Token             | HTTP + Bearer Token
                 v                                 v
+---------------------------------+ +---------------------------------+
|   web-auto Daemon (Local Node)  | |   web-auto Daemon (Edge Node)   |
|   http://127.0.0.1:8920         | |   http://<edge-ip>:8920         |
|   - Patchright + Biometrics     | |   - Tailscale / SSH Tunnel      |
|   - Isolated Browser Profile    | |   - Isolated Browser Profile    |
+----------------+----------------+ +----------------+----------------+
                 |                                   |
                 v                                   v
          [ Target Agent A ]                  [ Target Agent B ]
```

---

## Key Features

- **Web-Based Multi-Agent Dispatch**: Send prompts, upload attachments, watch real-time streaming replies (SSE), inspect live browser viewports (WebP ETag snapshots & MJPEG stream), and click interactive permission/decision buttons directly from the browser.
- **Fleet Topology as SSOT (`config/machines.json`)**: Define any number of local or remote agent nodes in one JSON file. Supports `primary` + `fallback` daemon routes (e.g., direct Tailscale IP + SSH tunnel fallback) with automatic failover and circuit breaking.
- **Zero-CDP-Leak Browser Automation (`web-auto`)**:
  - **Patchright** driver eliminates `Runtime.enable` and `--enable-automation` leaks.
  - **Biometric Motor**: Fitts's Law + cubic Bezier cursor movement, physiological tremor, non-center Gaussian click targets, and realistic typing cadence.
  - **Network & Risk Hardening**: Blocks non-proxied WebRTC UDP leaks and trips a safety lock on HTTP 429 / checkpoint / challenge responses.
- **MCP Integration**: External orchestrators or coding agents can claim tasks, stream output, and reply via `/mcp/dispatch`.

---

## Quick Start

### 1. Prerequisites

- Python **3.11+**
- Node.js **20+** & `npm` (for building `frontend/dispatch-web`)
- Chromium / Patchright browser binaries

### 2. Clone & Configure

```bash
git clone https://github.com/sunflow-ai/muse-fleet-dispatch.git
cd muse-fleet-dispatch

# 1) Environment variables
cp .env.example .env
# Edit .env: set MESEE_URL, WEB_AUTO_TOKEN, DISPATCH_ADMIN_KEY

# 2) Fleet topology & web-auto config
cp config/machines.example.json config/machines.json
cp config/web-auto.example.yaml web-auto/config.yaml
```

> **Security note**: Never commit `.env`, `config/machines.json`, `web-auto/config.yaml`, `web-auto/cookies/`, or `web-auto/profile*/`. They are excluded in `.gitignore`.

### 3. Install Dependencies

```bash
# Python environment
python3 -m venv .venv
source .venv/bin/activate
pip install -r web-auto/requirements.txt
pip install patchright uvicorn fastapi pydantic pyyaml pytest
patchright install chromium

# Frontend build
cd frontend/dispatch-web
npm install
npm run build
cd ../..
```

### 4. Prepare Agent Cookies

Place each agent's Netscape-format cookie file under `web-auto/cookies/` matching the `cookie_file` path in `config/machines.json` (for example, `web-auto/cookies/agent-alpha.txt`).

Verify login status via CLI:

```bash
cd web-auto
set -a && source ../.env && set +a
python3 web_auto.py --cookies cookies/agent-alpha.txt --check --json
```

### 5. Start `web-auto` Daemon & Dispatch Web Console

Open two terminals (with `.env` loaded):

**Terminal 1 — Start `web-auto` Daemon (`:8920`)**

```bash
cd web-auto
set -a && source ../.env && set +a
uvicorn daemon:app --host 127.0.0.1 --port 8920
```

**Terminal 2 — Start Dispatch Web Server (`:8080`)**

```bash
set -a && source .env && set +a
python3 -m dispatch.app
```

Open **`http://127.0.0.1:8080/dispatch/`** in your browser to dispatch tasks to your fleet.

---

## Scaling to a Multi-Agent Fleet

To add remote edge nodes (e.g., separate VMs, cloud boxes, or local containers):

1. Deploy `web-auto/` on each edge node and start `daemon.py` on `:8920` with the **same `WEB_AUTO_TOKEN`**.
2. Connect edge nodes via Tailscale, WireGuard, or SSH port forwarding (`ssh -L 8921:127.0.0.1:8920 edge-node`).
3. Register each agent in `config/machines.json`:

```json
{
  "id": "agent-beta",
  "display_name": "Agent Beta (Edge Node)",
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
```

Dispatch automatically routes requests to `primary` and fails over to `fallback` if the primary route becomes unreachable. See [docs/architecture.md](docs/architecture.md) for full details.

---

## Repository Structure

```text
muse-fleet-dispatch/
├── config/
│   ├── machines.example.json    # Fleet topology template
│   └── web-auto.example.yaml    # Browser automation config template
├── dispatch/
│   ├── app.py                   # Standalone HTTP server (:8080)
│   ├── server/                  # SQLite WAL bus, live gateway, router, MCP
│   └── tests/                   # Dispatch backend test suite
├── docs/
│   └── architecture.md          # Fleet architecture & API reference
├── frontend/
│   └── dispatch-web/            # React + Vite + TypeScript Web Console
├── web-auto/
│   ├── daemon.py                # FastAPI 7x24 browser daemon (:8920)
│   ├── web_auto.py              # Unified CLI
│   ├── login_monitor.py         # Session health monitor
│   ├── web_client/              # Patchright, BiometricMotor, Stealth, DOM SDK
│   ├── examples/                # SDK usage examples
│   └── tests/                   # web-auto unit & invariant tests
├── .env.example
├── .gitignore
└── LICENSE
```

---

## Running Tests

```bash
# Python tests (web-auto & dispatch)
pytest web-auto/tests
PYTHONPATH=. pytest dispatch/tests

# Frontend tests
cd frontend/dispatch-web && npm test
```

---

## License

[MIT](LICENSE)
