// 组件测试用的假服务端：路由表 + 真实接口响应（fixtures），写请求记日志并按需改状态；外加假 EventSource。
// 只替换网络层（lib/api 的 env.fetchFn 和全局 fetch），组件、查询、实时层都是真代码。
import { env } from "@/lib/api";
import { fx } from "./data";
import type { MachinesRes, Thread, ThreadRow } from "@/lib/types";

export interface Call { method: string; path: string; body: Record<string, unknown> | null }
type Handler = (m: RegExpMatchArray, body: Record<string, unknown> | null, url: URL) => unknown | Response | Promise<unknown | Response>;

export class FakeServer {
  calls: Call[] = [];
  machines: MachinesRes = fx.machines();
  threads: ThreadRow[] = fx.threads().threads;
  threadsAll: ThreadRow[] = fx.threadsAll().threads;
  thread: Record<string, Thread> = {};
  routes: [string, RegExp, Handler][] = [];
  /** 下一次匹配到的请求直接返回这个（status, body）。 */
  fail: Record<string, { status: number; body?: unknown; times?: number }> = {};
  constructor() {
    // 抓取的 fixtures 带真实过期时间（会随时间变成「已过期」）：测试里统一去掉，过期另有专门用例
    for (const t of [fx.rich(), fx.approval(), fx.done(), fx.failed(), fx.queued()]) {
      for (const k of t.turns) {
        for (const d of Object.values(k.decisions ?? {})) d.expires_at = null;
        for (const e of k.events) if (e.kind === "decision") { const j = JSON.parse(e.text) as Record<string, unknown>; delete j.expires_at; delete j.expires_ts; e.text = JSON.stringify(j); }
      }
      this.thread[t.thread_id] = t;
    }
    const R = (m: string, re: RegExp, h: Handler) => this.routes.push([m, re, h]);
    R("GET", /^\/api\/session$/, () => ({ authed: true, csrf: "csrf-1", entry: "内网" }));
    R("GET", /^\/api\/v1\/dispatch\/machines$/, () => this.machines);
    R("GET", /^\/api\/v1\/dispatch\/threads$/, (_m, _b, u) => ({ threads: u.searchParams.get("include") ? this.threadsAll : this.threads }));
    R("GET", /^\/api\/v1\/dispatch\/threads\/([^/]+)$/, (m) => {
      const t = this.thread[decodeURIComponent(m[1] as string)];
      return t ? structuredClone(t) : new Response(JSON.stringify({ error: "会话不存在" }), { status: 404, headers: { "Content-Type": "application/json" } });
    });
    R("GET", /^\/api\/v1\/dispatch\/threads\/([^/]+)\/export\.md$/, () => new Response("# 导出\n\n内容", { status: 200, headers: { "Content-Type": "text/markdown" } }));
    R("GET", /^\/api\/v1\/dispatch\/overview$/, () => fx.overview());
    R("GET", /^\/api\/v1\/dispatch\/instabox$/, () => fx.instabox());
    R("GET", /^\/api\/v1\/dispatch\/search$/, () => fx.search());
    R("GET", /^\/api\/v1\/dispatch\/protocol$/, () => fx.protocol());
    R("GET", /^\/api\/v1\/dispatch\/metrics$/, () => ({ health: { score: 98 }, deliver_ms: { p50: 6, p95: 20 }, claim_ms: { p50: 50, p95: 300 } }));
    R("GET", /^\/api\/v1\/dispatch\/poll$/, () => new Promise<never>(() => undefined)); // 长轮询：挂起（测试里走 SSE）
    R("GET", /^\/api\/v1\/dispatch\/files\/([^/]+)$/, () => new Response("print('hi')\n", { status: 200, headers: { "Content-Type": "text/plain" } }));
    R("POST", /^\/api\/v1\/dispatch\/threads\/([^/]+)\/messages$/, (m) => ({ ok: true, mode: "in_session", turn_id: m[1], thread_id: m[1], note: "ok" }));
    R("POST", /^\/api\/v1\/dispatch\/threads$/, () => ({ thread_id: "thr_new000000001", turn_id: "tsk_new000000001", id: "tsk_new000000001", machine_id: "studio", title: "", status: "queued" }));
    R("POST", /^\/api\/v1\/dispatch\/machines\/([^/]+)\/prefs$/, (m, b) => {
      const x = this.machines.machines.find((y) => y.id === decodeURIComponent(m[1] as string));
      if (x && b) Object.assign(x, b);
      return { ok: true };
    });
    R("POST", /^\/api\/v1\/dispatch\/machines\/([^/]+)\/hark_account$/, (m, b) => {
      const x = this.machines.machines.find((y) => y.id === decodeURIComponent(m[1] as string));
      const v = ((b as { hark_account?: string } | undefined)?.hark_account ?? "").trim();
      if (!x) return new Response(JSON.stringify({ error: "机器不存在" }), { status: 400, headers: { "Content-Type": "application/json" } });
      x.hark_account = v || null; x.hark_account_src = v ? "user" : null;
      return { ok: true, changed: true, hark_account: v || null };
    });
    R("POST", /^\/api\/v1\/dispatch\/machines$/, () => ({ token: "tok-xyz-123" }));
    R("POST", /^\/api\/v1\/dispatch\/.*$/, () => ({ ok: true, cancelled: [], kept: [], note: "" }));
  }
  url = (p: string) => new URL(p.replace(/^\.\.\//, "/"), "http://t.local/dispatch/");
  fetch = async (input: RequestInfo | URL, init: RequestInit = {}): Promise<Response> => {
    const u = this.url(String(input));
    const method = (init.method ?? "GET").toUpperCase();
    const body = init.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : null;
    this.calls.push({ method, path: u.pathname + u.search, body });
    if (init.signal?.aborted) throw Object.assign(new Error("aborted"), { name: "AbortError" });
    for (const [k, f] of Object.entries(this.fail)) {
      if (!(u.pathname + u.search).includes(k) || (f.times !== undefined && f.times <= 0)) continue;
      if (f.times !== undefined) f.times--;
      if (f.status === 0) throw new TypeError("Failed to fetch");
      return new Response(JSON.stringify(f.body ?? { error: "炸了" }), { status: f.status, headers: { "Content-Type": "application/json" } });
    }
    for (const [m, re, h] of this.routes) {
      if (m !== method) continue;
      const mm = u.pathname.match(re);
      if (!mm) continue;
      const r = await h(mm, body, u);
      if (r instanceof Response) return r;
      return new Response(JSON.stringify(r), { status: 200, headers: { "Content-Type": "application/json" } });
    }
    return new Response(JSON.stringify({ error: "no route " + u.pathname }), { status: 404, headers: { "Content-Type": "application/json" } });
  };
  posts = (re: RegExp) => this.calls.filter((c) => c.method === "POST" && re.test(c.path));
}

export class FakeES {
  static all: FakeES[] = [];
  onmessage: ((e: MessageEvent) => void) | null = null;
  onerror: ((e: Event) => void) | null = null;
  onopen: ((e: Event) => void) | null = null;
  readyState = 0;
  closed = false;
  private ls: Record<string, ((e: MessageEvent) => void)[]> = {};
  constructor(readonly url: string) { FakeES.all.push(this); }
  addEventListener(t: string, f: (e: MessageEvent) => void) { (this.ls[t] ??= []).push(f); }
  removeEventListener(t: string, f: (e: MessageEvent) => void) { this.ls[t] = (this.ls[t] ?? []).filter((x) => x !== f); }
  close() { this.closed = true; this.readyState = 2; }
  emit(type: string, data: unknown, id?: number) {
    const e = new MessageEvent(type, { data: typeof data === "string" ? data : JSON.stringify(data), lastEventId: id != null ? String(id) : "" });
    if (type === "message") this.onmessage?.(e);
    for (const f of this.ls[type] ?? []) f(e);
  }
  static last() { return FakeES.all[FakeES.all.length - 1] as FakeES; }
}

export function install(): FakeServer {
  const s = new FakeServer();
  env.fetchFn = s.fetch as typeof fetch;
  env.sleep = () => Promise.resolve();
  globalThis.fetch = s.fetch as typeof fetch;
  FakeES.all = [];
  (globalThis as unknown as { EventSource: unknown }).EventSource = FakeES;
  return s;
}
