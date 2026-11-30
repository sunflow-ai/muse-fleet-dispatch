// Playwright 夹具：每个 worker 起一个与 controller 同构的 harness（线上同 md5 的 dispatch.py + rt 三模块），灌好全类型数据；
// agent(...) 用机器令牌直接调机器侧接口，模拟 v2/v1 runner 发回复、进度、决策、委托、Hark 中继。
import { test as base, expect, type APIRequestContext, type Page, type BrowserContext } from "@playwright/test";
import { spawn, type ChildProcess } from "node:child_process";
import { readFileSync, mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createServer } from "node:net";
import { request as httpReq } from "node:http";

/** 一次一连接（Connection: close）的 HTTP：Python http.server 在 keep-alive 上提前返回错误而没读完请求体时，残留字节会污染下一条请求。 */
export function http(method: string, url: string, body?: unknown, headers: Record<string, string> = {}): Promise<{ status: number; json: Record<string, unknown>; text: string }> {
  return new Promise((res, rej) => {
    const data = body === undefined ? undefined : Buffer.from(JSON.stringify(body));
    const r = httpReq(url, { method, agent: false, headers: { Connection: "close", ...(data ? { "Content-Type": "application/json", "Content-Length": String(data.length) } : {}), ...headers } }, (resp) => {
      const chunks: Buffer[] = [];
      resp.on("data", (c) => chunks.push(c));
      resp.on("end", () => { const text = Buffer.concat(chunks).toString("utf8"); let json = {}; try { json = JSON.parse(text); } catch { /* 非 JSON */ } res({ status: resp.statusCode ?? 0, json, text }); });
    });
    r.on("error", rej);
    if (data) r.write(data);
    r.end();
  });
}

export const GATE = "gate-test-token";
const SEED = "/workspace/work/workbench/dispatch/fe2/e2e/seed.py";

export interface Ids { rich: string; approval: string; done: string; failed: string; queued: string; archived: string; deleted: string; relay: string; child: string;
  files: Record<string, string>; machines: Record<string, string> }
export interface Srv { base: string; port: number; data: string; ids: Ids; proc: ChildProcess; restart: () => Promise<void>; stop: () => void }

function freePort(): Promise<number> {
  return new Promise((r) => { const s = createServer(); s.listen(0, () => { const p = (s.address() as { port: number }).port; s.close(() => r(p)); }); });
}
function startProc(port: number, data: string, fresh: boolean): Promise<ChildProcess> {
  return new Promise((res, rej) => {
    // 独立进程组：结束时连 harness 子进程一起杀，不留孤儿
    const p = spawn("python3", [SEED, "serve", String(port), data, ...(fresh ? ["--fresh", "--seed"] : [])], { stdio: ["ignore", "pipe", "pipe"], detached: true });
    let buf = "";
    const t = setTimeout(() => rej(new Error("harness 启动超时：" + buf)), 60000);
    p.stdout!.on("data", (d) => { buf += d; if (buf.includes("READY")) { clearTimeout(t); res(p); } });
    p.stderr!.on("data", (d) => { buf += d; });
    p.on("exit", (c) => { if (!buf.includes("READY")) { clearTimeout(t); rej(new Error("harness 退出 " + c + "：" + buf)); } });
  });
}

function killGroup(p: ChildProcess) { try { process.kill(-(p.pid as number), "SIGKILL"); } catch { p.kill("SIGKILL"); } }

export async function startSrv(): Promise<Srv> {
  const port = await freePort();
  const data = mkdtempSync(join(tmpdir(), "fe2e-"));
  let proc = await startProc(port, data, true);
  const ids = JSON.parse(readFileSync(join(data, "ids.json"), "utf8")) as Ids;
  const srv: Srv = {
    base: `http://127.0.0.1:${port}`, port, data, ids, proc,
    restart: async () => { killGroup(srv.proc); await new Promise((r) => setTimeout(r, 500)); srv.proc = await startProc(port, data, false); },
    stop: () => { killGroup(srv.proc); },
  };
  return srv;
}

/** 新注册一台机器（admin key），每个用例用自己的机器，互不占用（一台机器同一时间只执行一个任务）。 */
export async function mkMachine(req: APIRequestContext, srv: Srv, name: string, v2 = true) {
  void req;
  const j = (await http("POST", srv.base + "/api/v1/dispatch/machines", { hostname: name }, { "X-WB-Key": "ADMINKEY-test" })).json as { token: string };
  srv.ids.machines[name] = j.token;
  const a = agent(req, srv, name, v2);
  await a.heartbeat();
  return a;
}

/** 机器侧调用（X-Dispatch-Key）。v2=true 带 X-Dispatch-Protocol: 2。 */
export function agent(req: APIRequestContext, srv: Srv, mid: string, v2 = true) {
  const tok = srv.ids.machines[mid] as string;
  const post = async (path: string, body: Record<string, unknown>) => {
    // 用 Node fetch（Content-Length 明确）：APIRequestContext 在 Python http.server 上偶发把请求体当下一条请求解析（501）
    void req;
    const r = await http("POST", srv.base + "/api/v1/dispatch" + path, body, { "X-Dispatch-Key": tok, ...(v2 ? { "X-Dispatch-Protocol": "2" } : {}) });
    if (r.status >= 400) throw new Error(`${path} ${r.status} ${r.text.slice(0, 200)}`);
    return r.json;
  };
  return {
    post,
    claim: (wait = 0) => post("/claim", wait ? { wait } : {}),
    reply: (task_id: string, text: string, blocks?: unknown[]) => post("/reply", { task_id, text, ...(blocks ? { blocks } : {}) }),
    progress: (task_id: string, text: string) => post("/progress", { task_id, text }),
    wait: (task_id: string, after?: number) => post("/wait", { task_id, after, timeout: 0 }),
    ask: (task_id: string, question: string, options: { id: string; label: string }[], extra: Record<string, unknown> = {}) => post("/ask", { task_id, question, options, ...extra }),
    append: (task_id: string, text: string, kind = "output") => post("/append", { task_id, text, kind }),
    complete: (task_id: string, status = "done", summary?: string, error?: string) => post("/complete", { task_id, status, summary, error }),
    delegate: (task_id: string, machine_id: string, prompt: string, title?: string) => post("/delegate", { task_id, machine_id, prompt, title }),
    hark: (task_id: string, prompt: string, timeout_s = 900) => post("/delegate", { task_id, relay: "hark", prompt, timeout_s, session: "https://hark.com/chat/e2e" }),
    relay: (task_id: string, kind: string, text: string, extra: Record<string, unknown> = {}) => post("/relay", { task_id, kind, text, ...extra }),
    heartbeat: () => post("/heartbeat", {}),
  };
}

/** 浏览器侧 API（cookie + CSRF + Origin），用于造数据 / 校验服务端状态。 */
export async function browserApi(req: APIRequestContext, srv: Srv) {
  void req;
  const s = (await http("GET", srv.base + "/api/session", undefined, { Cookie: "wb_gate=" + GATE })).json;
  const h = { Cookie: "wb_gate=" + GATE, Origin: srv.base, "X-WB-CSRF": s.csrf as string };
  return {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    get: async (p: string): Promise<any> => (await http("GET", srv.base + "/api/v1/dispatch" + p, undefined, h)).json,
    post: async (p: string, body: unknown) => { const r = await http("POST", srv.base + "/api/v1/dispatch" + p, body, h); return { status: r.status, body: r.json }; },
  };
}

export async function login(ctx: BrowserContext, srv: Srv) {
  await ctx.addCookies([{ name: "wb_gate", value: GATE, url: srv.base }]);
}

export async function open(page: Page, srv: Srv, hash = "") {
  await page.goto(srv.base + "/dispatch/" + hash);
  await expect(page.locator("#boot")).toHaveCount(0);
}

/** 页面错误收集：每个用例结束断言没有未处理异常 / console.error。 */
export function watch(page: Page) {
  const errs: string[] = [];
  page.on("pageerror", (e) => errs.push("pageerror: " + e.message));
  page.on("console", (m) => { if (m.type() === "error" && !/Failed to load resource|ERR_|net::|401|409|404/.test(m.text())) errs.push("console: " + m.text()); });
  return errs;
}

export const test = base.extend<{ errs: string[] }, { srv: Srv }>({
  srv: [async ({}, use) => { const s = await startSrv(); await use(s); s.stop(); }, { scope: "worker", timeout: 90000 }],
  errs: async ({ page, context, srv }, use) => {
    await login(context, srv);
    const e = watch(page);
    await use(e);
    expect(e, "页面无未处理错误").toEqual([]);
  },
});
export { expect };

/** 新起一个干净会话（避免用例间互相影响）：建任务 + 指定机器认领。 */
export async function freshThread(req: APIRequestContext, srv: Srv, mid: string, prompt: string) {
  const b = await browserApi(req, srv);
  const r = await b.post("/tasks", { machine_id: mid, prompt, idempotency_key: "e2e-" + Date.now() + "-" + Math.random().toString(36).slice(2, 10) });
  const id = (r.body as { id: string }).id;
  return id;
}
