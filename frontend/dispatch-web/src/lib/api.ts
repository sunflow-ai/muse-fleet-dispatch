// API 客户端：同源 cookie + X-WB-CSRF（与 ui3 同一请求头），幂等键重试，401 走 loginfix（08:29）规则。
import type { InstaboxFleet, MachinesRes, Overview, SearchRes, Thread, ThreadRow } from "./types";
import { sha256Hex } from "./sha256";
import { idemKey } from "./util";

export class ApiError extends Error {
  constructor(message: string, readonly status: number, readonly data: Record<string, unknown> = {}) {
    super(message);
    this.name = "ApiError";
  }
}

type Fetch = typeof fetch;
export interface ApiEnv {
  root: string; // 相对页面：../api（内网 /dispatch/ 与公网 /workbench/dispatch/ 都对）
  fetchFn: Fetch;
  reload: () => void;
  store: Pick<Storage, "getItem" | "setItem"> | null;
  sleep: (ms: number) => Promise<void>;
  now: () => number;
}
export function detectApiRoot(): string {
  if (typeof location !== "undefined" && location.pathname.startsWith("/workbench")) {
    return "/workbench/api";
  }
  return "../api";
}

export const env: ApiEnv = {
  root: detectApiRoot(),
  fetchFn: (...a) => fetch(...a),
  reload: () => location.reload(),
  store: (() => { try { return sessionStorage; } catch { return null; } })(),
  sleep: (ms) => new Promise((r) => setTimeout(r, ms)),
  now: () => Date.now(),
};

let csrf = "";
export const getCsrf = () => csrf;
export const setCsrf = (v: string) => { csrf = v; };

/**
 * loginfix 2026-11-06：登录地址由服务端按入口拼（内网 /workbench/login、公网 /review-login，都带 next=safe_next）。
 * 401 时重新请求本页即可拿到正确的 302；15 秒内重复 401 不再跳（防循环），改为报错。
 */
export function loginRedirect(): boolean {
  let last = 0;
  try {
    last = Number(env.store?.getItem("dsp-401-at")) || 0;
    env.store?.setItem("dsp-401-at", String(env.now()));
  } catch { /* 隐私模式 */ }
  if (env.now() - last < 15000) return false;
  env.reload();
  return true;
}

export async function loadSession(pre?: Promise<Response | null> | null): Promise<{ authed: boolean; csrf: string | null; entry?: string }> {
  let r: Response | null = null;
  try { r = pre ? await pre : null; } catch { r = null; }
  if (!r) r = await env.fetchFn(env.root + "/session", { credentials: "same-origin" });
  const d = (await r.json()) as { authed: boolean; csrf: string | null; entry?: string };
  setCsrf(d.csrf ?? "");
  return d;
}

interface ReqOpts { body?: unknown; signal?: AbortSignal; idem?: string | boolean; retries?: number; raw?: boolean }

const RETRYABLE = new Set([502, 503, 504]);

export async function req<T = Record<string, unknown>>(path: string, o: ReqOpts = {}): Promise<T> {
  const post = o.body !== undefined;
  const key = o.idem === true ? idemKey() : typeof o.idem === "string" ? o.idem : "";
  const headers: Record<string, string> = {};
  let body: string | undefined;
  if (post) {
    headers["Content-Type"] = "application/json";
    const b = key && o.body && typeof o.body === "object" ? { ...(o.body as object), idempotency_key: key } : o.body;
    body = JSON.stringify(b);
    if (key) headers["Idempotency-Key"] = key;
  }
  // GET 与带幂等键的写请求才自动重试（网络层失败 / 502–504），否则写请求可能重复
  const canRetry = !post || !!key;
  const tries = canRetry ? (o.retries ?? 3) : 0;
  let csrfRetried = false;
  for (let i = 0; ; i++) {
    if (post) headers["X-WB-CSRF"] = csrf;
    let r: Response;
    try {
      r = await env.fetchFn(env.root + path, { method: post ? "POST" : "GET", credentials: "same-origin", headers, body, signal: o.signal });
    } catch (e) {
      if ((e as Error).name === "AbortError" || i >= tries) throw new ApiError(navigator.onLine === false ? "网络已断开" : "网络错误：" + (e as Error).message, 0);
      await env.sleep(400 * 2 ** i);
      continue;
    }
    if (r.status === 401) {
      loginRedirect();
      throw new ApiError("需要登录（登录已失效，请刷新页面重新登录）", 401);
    }
    if (RETRYABLE.has(r.status) && i < tries) { await env.sleep(400 * 2 ** i); continue; }
    if (o.raw && r.ok) return (await r.text()) as unknown as T;
    let d: Record<string, unknown>;
    try { d = (await r.json()) as Record<string, unknown>; } catch { d = { error: "响应不是 JSON（HTTP " + r.status + "）" }; }
    if (r.status === 403 && post && !csrfRetried && /CSRF/.test(String(d.error))) {
      // CSRF 过期（例如换了登录）：重新拿一次 session 再试一次
      csrfRetried = true;
      await loadSession().catch(() => null);
      i--;
      continue;
    }
    if (!r.ok) throw new ApiError(String(d.error ?? "HTTP " + r.status), r.status, d);
    return d as T;
  }
}

const D = "/v1/dispatch";
const enc = encodeURIComponent;

/** 浏览器分块上传附件（不只图片：类型以服务端 sniff 为准——图片、PDF、文本/代码、zip/office；32KB 块 + sha256，上限 25MB）。返回的 file.id 可作直通 attachments。 */
const UP_CHUNK = 32 * 1024;
const b64 = (bytes: Uint8Array): string => {
  let s = "";
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(s);
};
export async function uploadImage(turnId: string, file: File): Promise<Record<string, unknown>> {
  let buf: ArrayBuffer;
  try { buf = await file.arrayBuffer(); } catch (e) { throw new Error("读取文件失败：" + (e instanceof Error ? e.message : String(e))); }
  // 纯 JS 实现：内网 http 打开时 crypto.subtle 是 undefined（只在 https/localhost 可用），不能依赖它
  const sha = sha256Hex(buf);
  const init = await req<{ ok: boolean; complete?: boolean; upload_id?: string; chunks?: number; received?: number[]; file?: Record<string, unknown> }>(
    D + "/files/init", { body: { turn_id: turnId, name: file.name, size: file.size, sha256: sha, source: "browser" } });
  if (init.complete) return init.file ?? {};
  const up = init.upload_id as string;
  const n = init.chunks ?? Math.ceil(file.size / UP_CHUNK);
  const received = new Set(init.received ?? []);
  const bytes = new Uint8Array(buf);
  for (let i = 0; i < n; i++) {
    if (received.has(i)) continue;
    await req(D + "/files/chunk", { body: { upload_id: up, index: i, data: b64(bytes.slice(i * UP_CHUNK, Math.min(file.size, (i + 1) * UP_CHUNK))) } });
  }
  const done = await req<{ ok: boolean; file?: Record<string, unknown> }>(D + "/files/complete", { body: { upload_id: up } });
  return done.file ?? {};
}
export const api = {
  machines: (s?: AbortSignal) => req<MachinesRes>(D + "/machines", { signal: s }),
  threads: (include = "", s?: AbortSignal) => req<{ threads: ThreadRow[] }>(D + "/threads" + (include ? "?include=" + enc(include) : ""), { signal: s }),
  thread: (id: string, opts?: { tail?: number; before?: string; since?: number; afterTurn?: string }, s?: AbortSignal) => {
    const q = new URLSearchParams();
    if (opts?.tail) q.set("tail", String(opts.tail));
    if (opts?.before) q.set("before", opts.before);
    if (opts?.since != null) q.set("since", String(opts.since));
    if (opts?.afterTurn) q.set("after_turn", opts.afterTurn);
    const qs = q.toString();
    return req<Thread>(D + "/threads/" + enc(id) + (qs ? "?" + qs : ""), { signal: s });
  },
  overview: (s?: AbortSignal) => req<Overview>(D + "/overview", { signal: s }),
  instabox: (s?: AbortSignal) => req<InstaboxFleet>(D + "/instabox", { signal: s }),
  search: (q: string, s?: AbortSignal) => req<SearchRes>(D + "/search?q=" + enc(q), { signal: s }),
  protocol: () => req<Record<string, unknown>>(D + "/protocol"),
  metrics: () => req<Record<string, unknown>>(D + "/metrics"),
  exportMd: (id: string) => req<string>(D + "/threads/" + enc(id) + "/export.md", { raw: true }),
  fileText: (id: string, s?: AbortSignal) => req<string>(D + "/files/" + enc(id) + "?as=text", { raw: true, signal: s }),
  createThread: (machine_id: string, prompt: string, key: string, title?: string) =>
    req<{ thread_id: string; turn_id: string; id: string; machine_id: string; title: string; status: string }>(D + "/threads", { body: { machine_id, prompt, ...(title ? { title } : {}) }, idem: key }),
  message: (tid: string, text: string, key: string) =>
    req<{ ok: boolean; mode: "in_session" | "appended" | "new_turn"; turn_id: string; thread_id: string; note: string }>(D + "/threads/" + enc(tid) + "/messages", { body: { text }, idem: key }),
  uploadImage: (turnId: string, file: File) => uploadImage(turnId, file),
  decide: (tid: string, qid: string, option_id: string | null, text: string | null, key: string) =>
    req<Record<string, unknown>>(D + "/threads/" + enc(tid) + "/decide", { body: { qid, option_id, text }, idem: key }),
  cancel: (tid: string) => req(D + "/threads/" + enc(tid) + "/cancel", { body: {} }),
  retry: (tid: string) => req(D + "/threads/" + enc(tid) + "/retry", { body: {} }),
  thread_action: (tid: string, action: "meta" | "archive" | "reopen" | "delete" | "restore", body: Record<string, unknown> = {}) =>
    req<{ ok: boolean; thread_id: string; cancelled?: string[] }>(D + "/threads/" + enc(tid) + "/" + action, { body }),
  harkAccount: (mid: string, hark_account: string) => req(D + "/machines/" + enc(mid) + "/hark_account", { body: { hark_account } }),
  prefs: (mid: string, body: { alias?: string | null; pinned?: boolean; muted?: boolean; sort_order?: number | null }) =>
    req(D + "/machines/" + enc(mid) + "/prefs", { body }),
  order: (ids: string[]) => req(D + "/machines/order", { body: { ids } }),
  remove: (mid: string, confirm: string, running?: "cancel" | "keep") =>
    req<{ ok: boolean; cancelled: string[]; kept: string[]; note: string }>(D + "/machines/" + enc(mid) + "/remove", { body: { confirm, ...(running ? { running } : {}) } }),
  restore: (mid: string) => req(D + "/machines/" + enc(mid) + "/restore", { body: {} }),
  register: (hostname: string) => req<{ token: string; machine?: unknown }>(D + "/machines", { body: { hostname } }),
  revoke: (mid: string) => req(D + "/machines/" + enc(mid) + "/revoke", { body: {} }),
  click: (text: string, mid?: string) => req(D + "/click", { body: { text, ...(mid ? { machine_id: mid } : {}) } }),
  daemonStatus: (mid?: string) => req<{ success: boolean; logged_in: boolean; url?: string }>(D + "/daemon/status" + (mid ? `?machine_id=${encodeURIComponent(mid)}` : "")),
};

export const viewportUrl = (mid?: string) =>
  `${env.root}${D}/viewport?${mid ? `machine_id=${encodeURIComponent(mid)}&` : ""}_t=${Date.now()}`;
export const viewportStreamUrl = (mid?: string) =>
  `${env.root}${D}/live/${encodeURIComponent(mid || "agent-alpha")}/stream`;
export const fileUrl = (id: string, q = "") => `${env.root}${D}/files/${enc(id)}${q ? "?" + q : ""}`;
export const streamBase = () => env.root + D;
