# -*- coding: utf-8 -*-
"""Bearer-token headers for daemon calls (fix-02).

live_gateway._daemon_headers(): env WEB_AUTO_TOKEN first, then the controller
token file ~/.config/web-auto/token; empty when neither exists.
web_daemon._urlopen(): adds the header from env when missing, never
overrides an existing Authorization header.
"""
import urllib.request

from dispatch.server import live_gateway, web_daemon


def _no_env(monkeypatch):
    monkeypatch.delenv("WEB_AUTO_TOKEN", raising=False)


def test_live_gateway_no_token(monkeypatch, tmp_path):
    _no_env(monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path))
    assert live_gateway._daemon_headers() == {}


def test_live_gateway_env_token(monkeypatch, tmp_path):
    monkeypatch.setenv("WEB_AUTO_TOKEN", "tok-env")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert live_gateway._daemon_headers() == {"Authorization": "Bearer tok-env"}


def test_live_gateway_file_fallback(monkeypatch, tmp_path):
    _no_env(monkeypatch)
    d = tmp_path / ".config" / "web-auto"
    d.mkdir(parents=True)
    (d / "token").write_text("tok-file\n")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert live_gateway._daemon_headers() == {"Authorization": "Bearer tok-file"}


def test_live_gateway_env_beats_file(monkeypatch, tmp_path):
    monkeypatch.setenv("WEB_AUTO_TOKEN", "tok-env")
    d = tmp_path / ".config" / "web-auto"
    d.mkdir(parents=True)
    (d / "token").write_text("tok-file\n")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert live_gateway._daemon_headers() == {"Authorization": "Bearer tok-env"}


class _CaptureOpener:
    def __init__(self):
        self.req = None

    def open(self, req, timeout=None):
        self.req = req
        return "OK"


def test_web_daemon_urlopen_adds_header(monkeypatch):
    monkeypatch.setenv("WEB_AUTO_TOKEN", "tok-env")
    opener = _CaptureOpener()
    monkeypatch.setattr(web_daemon, "_direct_opener", opener)
    req = urllib.request.Request("http://127.0.0.1:8920/api/status")
    assert web_daemon._urlopen(req, timeout=2.0) == "OK"
    assert opener.req.get_header("Authorization") == "Bearer tok-env"


def test_web_daemon_urlopen_keeps_existing_header(monkeypatch):
    monkeypatch.setenv("WEB_AUTO_TOKEN", "tok-env")
    opener = _CaptureOpener()
    monkeypatch.setattr(web_daemon, "_direct_opener", opener)
    req = urllib.request.Request(
        "http://127.0.0.1:8920/api/status",
        headers={"Authorization": "Bearer tok-other"})
    web_daemon._urlopen(req, timeout=2.0)
    assert opener.req.get_header("Authorization") == "Bearer tok-other"


def test_web_daemon_urlopen_no_token_no_header(monkeypatch):
    _no_env(monkeypatch)
    opener = _CaptureOpener()
    monkeypatch.setattr(web_daemon, "_direct_opener", opener)
    req = urllib.request.Request("http://127.0.0.1:8920/api/status")
    web_daemon._urlopen(req, timeout=2.0)
    assert opener.req.get_header("Authorization") is None
