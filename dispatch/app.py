# -*- coding: utf-8 -*-
"""Standalone HTTP Server for the Muse Fleet Dispatch Console & MCP Gateway.

Run from the repository root:
    python -m dispatch.app

Environment variables:
    DISPATCH_BIND            Bind address (default: 127.0.0.1)
    DISPATCH_PORT            Listen port (default: 8080)
    DISPATCH_MACHINES_CONFIG Path to machines.json (default: config/machines.json)
    DISPATCH_ADMIN_KEY       Admin key for Web UI / admin APIs
    WEB_AUTO_TOKEN           Bearer token shared with web-auto daemons
"""
import http.server
import json
import logging
import mimetypes
import os
import signal
import sys
from urllib.parse import urlparse

from dispatch.server import db as D
from dispatch.server import machines as M
from dispatch.server import routes as dispatch_routes

logger = logging.getLogger("dispatch.app")

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC_DISPATCH_DIR = os.path.join(REPO_ROOT, "static", "dispatch")
if os.path.isdir(os.path.join(REPO_ROOT, "frontend", "dispatch-web", "dist")) and not os.path.isdir(STATIC_DISPATCH_DIR):
    STATIC_DISPATCH_DIR = os.path.join(REPO_ROOT, "frontend", "dispatch-web", "dist")
D.STATIC_DIR = STATIC_DISPATCH_DIR


class DispatchHTTPHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:
        logger.info("%s - %s", self.address_string(), fmt % args)

    def _path(self) -> str:
        return urlparse(self.path).path

    def _send(self, body, content_type: str = "application/json; charset=utf-8", status: int = 200, headers=None):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        if headers:
            for k, v in headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _serve_static(self, rel_path: str) -> bool:
        safe_rel = os.path.normpath(rel_path.lstrip("/"))
        if safe_rel.startswith(".."):
            self._send("Forbidden", "text/plain; charset=utf-8", 403)
            return True
        full = os.path.join(D.STATIC_DIR, safe_rel)
        if os.path.isfile(full):
            ctype, _ = mimetypes.guess_type(full)
            cc = "public, max-age=31536000, immutable" if "/assets/" in rel_path else "no-cache"
            with open(full, "rb") as f:
                self._send(f.read(), ctype or "application/octet-stream", 200, {"Cache-Control": cc})
            return True
        return False

    def _handle_direct_config(self) -> bool:
        cfg = M.load_config()
        bases = {}
        accounts = []
        for m in cfg.get("machines", []):
            mid = m.get("id")
            if not mid:
                continue
            accounts.append(mid)
            routes = m.get("daemon_routes") or {}
            if routes.get("primary"):
                bases[mid] = routes["primary"]
        payload = {
            "ok": True,
            "bases": bases,
            "accounts": accounts,
            "token": os.environ.get("WEB_AUTO_TOKEN", ""),
        }
        self._send(json.dumps(payload, ensure_ascii=False), "application/json; charset=utf-8", 200)
        return True

    def do_GET(self) -> None:
        p = self._path()
        if p == "/":
            self._send("", "text/plain", 302, {"Location": "/dispatch/"})
            return
        if p == "/healthz":
            self._send(json.dumps({"ok": True}), "application/json; charset=utf-8", 200)
            return
        if p == "/api/dispatch/direct-config":
            self._handle_direct_config()
            return
        if p.startswith("/static/dispatch/") and self._serve_static(p[len("/static/dispatch/"):]):
            return
        if (p.startswith("/dispatch/app/") or p.startswith("/dispatch/assets/")) and self._serve_static(p[len("/dispatch/"):]):
            return
        if dispatch_routes.route(self, "GET"):
            return
        self._send(json.dumps({"error": "not found"}), "application/json; charset=utf-8", 404)

    def do_POST(self) -> None:
        if dispatch_routes.route(self, "POST"):
            return
        self._send(json.dumps({"error": "not found"}), "application/json; charset=utf-8", 404)

    def do_OPTIONS(self) -> None:
        raw_origins = os.environ.get(
            "DISPATCH_CORS_ORIGINS", "http://127.0.0.1:8080,http://localhost:8080"
        )
        allowed = {o.strip() for o in raw_origins.split(",") if o.strip()}
        origin = (self.headers.get("Origin") or "").strip()
        self.send_response(204)
        if origin and origin in allowed:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Dispatch-Admin-Key, X-CSRF-Token")
        self.send_header("Content-Length", "0")
        self.end_headers()


class ThreadingDispatchServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    os.makedirs(D.DATA_DIR, exist_ok=True)
    D._init_db()

    def _sig_handler(signum, frame):
        try:
            dispatch_routes.drain_sse(timeout=1.5)
        except Exception:
            pass
        sys.exit(0)

    signal.signal(signal.SIGTERM, _sig_handler)
    signal.signal(signal.SIGINT, _sig_handler)

    host = os.environ.get("DISPATCH_BIND", "127.0.0.1")
    port = int(os.environ.get("DISPATCH_PORT", "8080"))
    httpd = ThreadingDispatchServer((host, port), DispatchHTTPHandler)
    logger.info("Muse Fleet Dispatch listening on http://%s:%d/dispatch/", host, port)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
