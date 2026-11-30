# -*- coding: utf-8 -*-
"""Dispatch 附件：机器/浏览器分块上传（可续传）、sha256 去重、类型嗅探白名单、按会话鉴权下载。"""
import base64
import hashlib
import json
import os
import re
import secrets
import shutil
import time
import unicodedata
from urllib.parse import quote

from . import db as D

MAX_FILE = 25 * 1024 * 1024
CHUNK = 32 * 1024
MAX_PER_TURN = 50
TEXT_EXT = {".txt", ".md", ".markdown", ".json", ".csv", ".log", ".py", ".js", ".ts", ".sh", ".yaml", ".yml",
            ".toml", ".ini", ".sql", ".xml", ".html", ".htm", ".svg", ".css", ".diff", ".patch"}


def migrate(c):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS files(
      id TEXT PRIMARY KEY, upload_id TEXT UNIQUE, turn_id TEXT NOT NULL, sha256 TEXT NOT NULL,
      size INTEGER NOT NULL, name TEXT NOT NULL, mime TEXT, kind TEXT, meta TEXT, source TEXT,
      status TEXT NOT NULL, received TEXT, uploader TEXT, created_at REAL NOT NULL, ready_at REAL);
    CREATE INDEX IF NOT EXISTS idx_files_task ON files(turn_id);
    CREATE INDEX IF NOT EXISTS idx_files_sha ON files(sha256, status);
    """)


def _root():
    return os.path.join(D.DATA_DIR, "dispatch", "files")


def _blob(sha):
    if not re.fullmatch(r"[0-9a-f]{64}", sha or ""):
        raise ValueError("bad sha")
    return os.path.join(_root(), sha[:2], sha)


def _part(upload_id):
    if not re.fullmatch(r"up_[0-9a-f]{16}", upload_id or ""):
        raise ValueError("upload_id 不对")
    return os.path.join(_root(), "tmp", upload_id + ".part")


def clean_name(name):
    name = unicodedata.normalize("NFC", str(name or "file"))
    name = name.replace("\\", "/").split("/")[-1]
    name = re.sub(r"[\x00-\x1f\x7f<>:\"|?*]", "_", name).strip(" .")
    return (name or "file")[:120]


def sniff(head, name):
    """按魔数判断类型；返回 (mime, kind)。kind ∈ image/pdf/text/archive/None(不支持)。"""
    ext = os.path.splitext(name.lower())[1]
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", "image"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", "image"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif", "image"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp", "image"
    if head.startswith(b"%PDF-"):
        return "application/pdf", "pdf"
    if head.startswith(b"PK\x03\x04"):
        return {".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation"}.get(
            ext, "application/zip"), "archive"
    if head.startswith(b"\x1f\x8b"):
        return "application/gzip", "archive"
    if b"\x00" not in head[:4096]:
        # 文本判定：按编码逐个试。只认 UTF-8 会把 GBK/Big5 文本（Windows 记事本中文默认编码）误判为不支持。
        ok = False
        for enc in ("utf-8", "gbk", "big5"):
            try:
                head[:4096].decode(enc)
                ok = True
                break
            except UnicodeDecodeError as e:
                if e.start > 4000:
                    ok = True
                    break
                continue
        if ok:
            if ext in (".svg",) or head.lstrip()[:5].lower() in (b"<svg ", b"<?xml") and b"<svg" in head[:2048].lower():
                return "image/svg+xml", "text"
            if ext in (".html", ".htm") or head.lstrip()[:15].lower().startswith((b"<!doctype html", b"<html")):
                return "text/html", "text"
            if ext == ".json":
                return "application/json", "text"
            if ext in (".md", ".markdown"):
                return "text/markdown", "text"
            return "text/plain", "text"
    return None, None


def _meta(path, mime):
    m = {}
    try:
        with open(path, "rb") as f:
            head = f.read(65536)
        if mime == "image/png" and len(head) >= 24:
            m["w"], m["h"] = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
        elif mime == "image/gif" and len(head) >= 10:
            m["w"], m["h"] = int.from_bytes(head[6:8], "little"), int.from_bytes(head[8:10], "little")
        elif mime == "image/jpeg":
            i = 2
            while i + 9 < len(head):
                if head[i] != 0xFF:
                    break
                mk = head[i + 1]
                ln = int.from_bytes(head[i + 2:i + 4], "big")
                if mk in (0xC0, 0xC1, 0xC2):
                    m["h"], m["w"] = int.from_bytes(head[i + 5:i + 7], "big"), int.from_bytes(head[i + 7:i + 9], "big")
                    break
                i += 2 + ln
        elif mime == "image/webp" and head[12:16] == b"VP8X" and len(head) >= 30:
            m["w"] = 1 + int.from_bytes(head[24:27], "little")
            m["h"] = 1 + int.from_bytes(head[27:30], "little")
        elif mime == "application/pdf":
            with open(path, "rb") as f:
                data = f.read(MAX_FILE)
            n = len(re.findall(rb"/Type\s*/Page[^s]", data))
            if n:
                m["pages"] = n
            if b"%%EOF" not in data[-2048:]:
                m["warning"] = "PDF 结尾缺 %%EOF，可能不完整"
    except Exception:
        pass
    return m


def _pub(r, wire="panel"):
    meta = json.loads(r["meta"] or "{}") if r["meta"] else {}
    id_key = "turn_id" if wire == "panel" else "task_id"
    return {"id": r["id"], id_key: r["turn_id"], "name": r["name"], "size": r["size"], "mime": r["mime"],
            "kind": r["kind"], "meta": meta, "source": r["source"], "sha256": r["sha256"],
            "url": "/api/v1/dispatch/files/" + r["id"], "status": r["status"]}


def _emit(c, r, caption=None):
    # file 事件体供机器 wait 消费，保持 task_id 线缆键。
    d = _pub(r, wire="machine")
    if caption:
        d["caption"] = str(caption)[:500]
    return D._event(c, r["turn_id"], "file", json.dumps(d, ensure_ascii=False))


def _own_turn(c, turn_id, mid, role):
    t = D._row(c, turn_id)
    if not t:
        raise LookupError("轮次不存在")
    if role == "machine" and t["machine_id"] != mid:
        raise PermissionError("只能给自己的轮次传附件")
    return t


def save_file_direct(c, turn_id, name, data_bytes, source="hark", caption=None, mid=None):
    """服务端直接落地文件（无需分块），用于 Hark 附件自动闭环或服务端直存。"""
    name = clean_name(name)
    size = len(data_bytes)
    sha256 = hashlib.sha256(data_bytes).hexdigest()
    same = c.execute("SELECT * FROM files WHERE turn_id=? AND (sha256=? OR name=?) AND status='ready'",
                     (turn_id, sha256, name)).fetchone()
    if same:
        return _pub(same, wire="machine")
    mime, kind = sniff(data_bytes[:4096], name)
    blob_path = _blob(sha256)
    os.makedirs(os.path.dirname(blob_path), exist_ok=True)
    if not os.path.exists(blob_path):
        tmp_blob = blob_path + ".tmp." + secrets.token_hex(4)
        with open(tmp_blob, "wb") as f:
            f.write(data_bytes)
        os.replace(tmp_blob, blob_path)
    fid = "f_" + secrets.token_hex(8)
    now = time.time()
    meta = json.dumps({"caption": caption} if caption else {})
    c.execute("INSERT INTO files(id, turn_id, sha256, size, name, mime, kind, meta, source, status,"
              " uploader, created_at, ready_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
              (fid, turn_id, sha256, size, name, mime, kind, meta, source, "ready", mid or "server", now, now))
    r = c.execute("SELECT * FROM files WHERE id=?", (fid,)).fetchone()
    _emit(c, r, caption)
    return _pub(r, wire="machine")


def upload_init(turn_id, mid, role, name, size, sha256, source=None, caption=None):
    wire = "machine" if role == "machine" else "panel"
    name = clean_name(name)
    try:
        size = int(size)
    except (TypeError, ValueError):
        raise ValueError("size 必须是字节数")
    if not 0 < size <= MAX_FILE:
        raise ValueError("文件大小 1 字节 – %d MB" % (MAX_FILE // 1048576))
    sha256 = (sha256 or "").lower()
    if not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise ValueError("sha256 必填（64 位十六进制）")
    source = source if source in ("hark", "agent", "browser") else "agent"
    with D._LOCK:
        c = D._db()
        try:
            _own_turn(c, turn_id, mid, role)
            n = c.execute("SELECT COUNT(*) FROM files WHERE turn_id=? AND status='ready'", (turn_id,)).fetchone()[0]
            if n >= MAX_PER_TURN:
                raise ValueError("每个轮次最多 %d 个附件" % MAX_PER_TURN)
            same = c.execute("SELECT * FROM files WHERE turn_id=? AND sha256=? AND name=? AND status='ready'",
                             (turn_id, sha256, name)).fetchone()
            if same:
                return {"ok": True, "complete": True, "duplicate": True, "file": _pub(same, wire=wire)}
            have = c.execute("SELECT * FROM files WHERE sha256=? AND status='ready' LIMIT 1", (sha256,)).fetchone()
            fid = "f_" + secrets.token_hex(8)
            now = time.time()
            if have and os.path.exists(_blob(sha256)):
                c.execute("INSERT INTO files(id, turn_id, sha256, size, name, mime, kind, meta, source, status,"
                          " uploader, created_at, ready_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                          (fid, turn_id, sha256, have["size"], name, have["mime"], have["kind"], have["meta"],
                           source, "ready", mid or "admin", now, now))
                r = c.execute("SELECT * FROM files WHERE id=?", (fid,)).fetchone()
                _emit(c, r, caption)
                c.commit()
                return {"ok": True, "complete": True, "dedup": True, "file": _pub(r, wire=wire)}
            pend = c.execute("SELECT * FROM files WHERE turn_id=? AND sha256=? AND status='uploading'",
                             (turn_id, sha256)).fetchone()
            if pend:
                return {"ok": True, "complete": False, "upload_id": pend["upload_id"], "chunk_size": CHUNK,
                        "chunks": -(-pend["size"] // CHUNK), "received": json.loads(pend["received"] or "[]")}
            up = "up_" + secrets.token_hex(8)
            c.execute("INSERT INTO files(id, upload_id, turn_id, sha256, size, name, source, status, received, uploader,"
                      " created_at, meta) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                      (fid, up, turn_id, sha256, size, name, source, "uploading", "[]", mid or "admin", now,
                       json.dumps({"caption": caption} if caption else {})))
            c.commit()
        finally:
            c.close()
    os.makedirs(os.path.join(_root(), "tmp"), exist_ok=True)
    with open(_part(up), "wb") as f:
        f.truncate(size)
    return {"ok": True, "complete": False, "upload_id": up, "chunk_size": CHUNK, "chunks": -(-size // CHUNK),
            "received": []}


def upload_chunk(upload_id, mid, role, index, data_b64):
    try:
        raw = base64.b64decode(data_b64 or "", validate=True)
    except Exception:
        raise ValueError("data 必须是 base64")
    with D._LOCK:
        c = D._db()
        try:
            r = c.execute("SELECT * FROM files WHERE upload_id=?", (upload_id,)).fetchone()
            if not r:
                raise LookupError("upload_id 不存在")
            if role == "machine" and r["uploader"] != mid:
                raise PermissionError("不是你的上传")
            if r["status"] != "uploading":
                return {"ok": True, "status": r["status"]}
            n = -(-r["size"] // CHUNK)
            index = int(index)
            if not 0 <= index < n:
                raise ValueError("index 越界（0–%d）" % (n - 1))
            want = CHUNK if index < n - 1 else r["size"] - CHUNK * (n - 1)
            if len(raw) != want:
                raise ValueError("第 %d 块应为 %d 字节，收到 %d" % (index, want, len(raw)))
            with open(_part(upload_id), "r+b") as f:
                f.seek(index * CHUNK)
                f.write(raw)
            got = set(json.loads(r["received"] or "[]"))
            got.add(index)
            c.execute("UPDATE files SET received=? WHERE upload_id=?", (json.dumps(sorted(got)), upload_id))
            c.commit()
        finally:
            c.close()
    return {"ok": True, "index": index, "received": len(got), "chunks": n}


def upload_complete(upload_id, mid, role):
    wire = "machine" if role == "machine" else "panel"
    with D._LOCK:
        c = D._db()
        try:
            r = c.execute("SELECT * FROM files WHERE upload_id=?", (upload_id,)).fetchone()
            if not r:
                raise LookupError("upload_id 不存在")
            if role == "machine" and r["uploader"] != mid:
                raise PermissionError("不是你的上传")
            if r["status"] == "ready":
                return {"ok": True, "file": _pub(r, wire=wire), "already": True}
            n = -(-r["size"] // CHUNK)
            got = set(json.loads(r["received"] or "[]"))
            missing = [i for i in range(n) if i not in got]
            if missing:
                return {"ok": False, "missing": missing[:200], "hint": "补传这些块后再 complete"}
            part = _part(upload_id)
            h = hashlib.sha256()
            with open(part, "rb") as f:
                head = f.read(65536)
                h.update(head)
                for blk in iter(lambda: f.read(1 << 20), b""):
                    h.update(blk)
            if h.hexdigest() != r["sha256"]:
                c.execute("UPDATE files SET status='bad', received='[]' WHERE upload_id=?", (upload_id,))
                c.commit()
                os.remove(part)
                raise ValueError("sha256 不一致：文件损坏或传错，请重新 init 上传")
            mime, kind = sniff(head, r["name"])
            if not mime:
                c.execute("UPDATE files SET status='bad' WHERE upload_id=?", (upload_id,))
                c.commit()
                os.remove(part)
                raise ValueError("不支持的文件类型（只收图片 png/jpeg/gif/webp、PDF、文本/代码、zip/office）")
            dst = _blob(r["sha256"])
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if os.path.exists(dst):
                os.remove(part)
            else:
                os.replace(part, dst)
            meta = json.loads(r["meta"] or "{}")
            meta.update(_meta(dst, mime))
            cap = meta.pop("caption", None)
            c.execute("UPDATE files SET status='ready', mime=?, kind=?, meta=?, ready_at=? WHERE upload_id=?",
                      (mime, kind, json.dumps(meta), time.time(), upload_id))
            r = c.execute("SELECT * FROM files WHERE upload_id=?", (upload_id,)).fetchone()
            _emit(c, r, cap)
            c.commit()
        finally:
            c.close()
    return {"ok": True, "file": _pub(r, wire=wire)}


LIVE_MAX = 10


def live_paths(ids):
    """直通发信：把面板已上传的附件 id 解析成服务器本地路径，交给 daemon 挂到网页上。

    只认 files 表里 status=ready 的 id（f_ + 16 位十六进制），不接受客户端直接给的路径。
    blob 按 sha256 存、没有扩展名，网页侧要靠文件名判断类型，所以在 live/<id>/ 下按原名硬链接（失败退回复制）。
    """
    if not isinstance(ids, list):
        raise ValueError("attachments 必须是附件 id 列表")
    if len(ids) > LIVE_MAX:
        raise ValueError("一次最多 %d 个附件" % LIVE_MAX)
    out = []
    seen = set()
    for it in ids:
        fid = it.get("id") if isinstance(it, dict) else it
        if not isinstance(fid, str) or not re.fullmatch(r"f_[0-9a-f]{16}", fid):
            raise ValueError("附件 id 不合法")
        if fid in seen:
            continue
        seen.add(fid)
        c = D._db()
        try:
            r = c.execute("SELECT * FROM files WHERE id=?", (fid,)).fetchone()
        finally:
            c.close()
        if not r or r["status"] != "ready":
            raise LookupError("附件不存在或未上传完成：" + fid)
        src = _blob(r["sha256"])
        if not os.path.exists(src):
            raise LookupError("附件文件丢失：" + fid)
        d = os.path.join(_root(), "live", fid)
        dst = os.path.join(d, clean_name(r["name"]))
        if not os.path.exists(dst):
            os.makedirs(d, exist_ok=True)
            tmp = dst + ".tmp." + secrets.token_hex(4)
            try:
                os.link(src, tmp)
            except OSError:
                shutil.copyfile(src, tmp)
            os.replace(tmp, dst)
        out.append(dst)
    return out


INLINE = {"image/png", "image/jpeg", "image/gif", "image/webp", "application/pdf", "text/plain",
          "text/markdown", "application/json"}


def serve(h, fid, role, mid, qs):
    c = D._db()
    try:
        r = c.execute("SELECT * FROM files WHERE id=?", (fid,)).fetchone()
        if not r or r["status"] != "ready":
            return D._err(h, "附件不存在", 404)
        t = D._row(c, r["turn_id"])
        if role == "machine" and not D._can_see(c, t, role, mid):
            return D._err(h, "无权下载", 403)
    finally:
        c.close()
    path = _blob(r["sha256"])
    try:
        size = os.path.getsize(path)
    except OSError:
        return D._err(h, "附件文件丢失", 410)
    as_text = qs.get("as", [""])[0] == "text" and r["kind"] == "text"
    dl = qs.get("download", [""])[0] == "1"
    mime = r["mime"] or "application/octet-stream"
    if as_text:
        ctype, disp = "text/plain; charset=utf-8", "inline"
    elif mime in INLINE and not dl:
        ctype = mime + ("; charset=utf-8" if mime.startswith("text/") or mime == "application/json" else "")
        disp = "inline"
    else:
        ctype, disp = "application/octet-stream", "attachment"
    name = r["name"]
    ascii_name = re.sub(r"[^A-Za-z0-9._-]", "_", name) or "file"
    h.send_response(200)
    h.send_header("Content-Type", ctype)
    h.send_header("Content-Length", str(size))
    h.send_header("Content-Disposition", "%s; filename=\"%s\"; filename*=UTF-8''%s" % (disp, ascii_name, quote(name)))
    h.send_header("X-Content-Type-Options", "nosniff")
    h.send_header("Cache-Control", "private, max-age=86400, immutable")
    h.send_header("Referrer-Policy", "same-origin")
    if mime != "application/pdf" or dl:
        h.send_header("Content-Security-Policy", "default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'; sandbox")
    h.send_header("ETag", '"%s"' % r["sha256"][:32])
    h.end_headers()
    if h.command == "HEAD":
        return True
    with open(path, "rb") as f:
        for blk in iter(lambda: f.read(65536), b""):
            h.wfile.write(blk)
    return True


def list_for_turns(turn_ids):
    if not turn_ids:
        return {}
    c = D._db()
    try:
        q = "SELECT * FROM files WHERE status='ready' AND turn_id IN (%s)" % ",".join("?" * len(turn_ids))
        out = {}
        for r in c.execute(q, list(turn_ids)).fetchall():
            out.setdefault(r["turn_id"], []).append(_pub(r))
        return out
    finally:
        c.close()
