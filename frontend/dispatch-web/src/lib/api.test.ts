import { api, ApiError, env, fileUrl, getCsrf, loadSession, loginRedirect, req, setCsrf, streamBase } from "./api";
import { copyText, execCopy, setManualCopy } from "./copy";
import { askPermission, canNotify, notifyText, setTitleCount, show } from "./notify";
import { highlight, langOf } from "./highlight";
import type { DEvent } from "./types";

const J = (d: unknown, status = 200) => new Response(JSON.stringify(d), { status, headers: { "Content-Type": "application/json" } });
const orig = { ...env };
afterEach(() => { Object.assign(env, orig); setCsrf(""); });

describe("api.req", () => {
  it("GET：成功 / 502 重试后成功 / 网络错误重试耗尽 / 断网提示 / AbortError 不重试", async () => {
    const seq: (Response | Error)[] = [J({}, 502), J({ ok: 1 })];
    env.sleep = async () => undefined;
    env.fetchFn = (async () => { const x = seq.shift()!; if (x instanceof Error) throw x; return x; }) as typeof fetch;
    expect(await req("/x")).toEqual({ ok: 1 });
    env.fetchFn = (async () => { throw new Error("boom"); }) as typeof fetch;
    await expect(req("/x", { retries: 1 })).rejects.toMatchObject({ status: 0, message: "网络错误：boom" });
    const on = vi.spyOn(navigator, "onLine", "get").mockReturnValue(false);
    await expect(req("/x", { retries: 0 })).rejects.toMatchObject({ message: "网络已断开" });
    on.mockRestore();
    env.fetchFn = (async () => { throw Object.assign(new Error("a"), { name: "AbortError" }); }) as typeof fetch;
    await expect(req("/x")).rejects.toBeInstanceOf(ApiError);
  });

  it("POST：带 CSRF、幂等键进 body 和头；无幂等键不重试；403 CSRF 过期刷新 session 再试一次；非 JSON 错误", async () => {
    const calls: RequestInit[] = [];
    setCsrf("c1");
    const seq = [J({ error: "CSRF 校验失败" }, 403), J({ authed: true, csrf: "c2" }), J({ ok: 1 })];
    env.fetchFn = (async (_u: string, i: RequestInit) => { calls.push(i); return seq.shift()!; }) as typeof fetch;
    expect(await req("/p", { body: { a: 1 }, idem: "k1" })).toEqual({ ok: 1 });
    expect(JSON.parse(String(calls[0]!.body))).toEqual({ a: 1, idempotency_key: "k1" });
    expect((calls[2]!.headers as Record<string, string>)["X-WB-CSRF"]).toBe("c2");
    expect(getCsrf()).toBe("c2");
    env.fetchFn = (async () => J({}, 503)) as typeof fetch;
    await expect(req("/p", { body: {} })).rejects.toMatchObject({ status: 503 });
    env.fetchFn = (async () => new Response("<html>", { status: 500 })) as typeof fetch;
    await expect(req("/p", { body: [1], idem: true, retries: 0 })).rejects.toMatchObject({ message: "响应不是 JSON（HTTP 500）" });
    env.fetchFn = (async () => J({ error: "x" }, 400)) as typeof fetch;
    await expect(req("/p", { body: "s", idem: true })).rejects.toMatchObject({ status: 400, data: { error: "x" } });
    env.fetchFn = (async () => J({}, 404)) as typeof fetch;
    await expect(req("/g")).rejects.toMatchObject({ message: "HTTP 404" });
    env.fetchFn = (async () => new Response("纯文本")) as typeof fetch;
    expect(await req("/raw", { raw: true })).toBe("纯文本");
  });

  it("401 → loginfix：重新请求本页（15 秒内第二次不跳，防循环）", async () => {
    let reloads = 0;
    let t = 100000;
    const store = new Map<string, string>();
    env.reload = () => { reloads++; };
    env.now = () => t;
    env.store = { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => { store.set(k, v); } };
    env.fetchFn = (async () => J({}, 401)) as typeof fetch;
    await expect(req("/x")).rejects.toMatchObject({ status: 401 });
    t += 5000;
    await expect(req("/x")).rejects.toMatchObject({ status: 401 });
    expect(reloads).toBe(1);
    t += 20000;
    expect(loginRedirect()).toBe(true);
    env.store = { getItem: () => { throw new Error("隐私模式"); }, setItem: () => undefined };
    expect(loginRedirect()).toBe(true);
    env.store = null;
    expect(loginRedirect()).toBe(true);
  });

  it("loadSession：预取响应 / 预取失败回退 / 没有 csrf", async () => {
    expect((await loadSession(Promise.resolve(J({ authed: true, csrf: "p1" })))).csrf).toBe("p1");
    env.fetchFn = (async () => J({ authed: false })) as typeof fetch;
    expect((await loadSession(Promise.reject(new Error("x")))).authed).toBe(false);
    expect(getCsrf()).toBe("");
    expect((await loadSession(Promise.resolve(null))).authed).toBe(false);
  });

  it("接口路径", async () => {
    const paths: string[] = [];
    env.fetchFn = (async (u: string) => { paths.push(u); return J({ ok: 1 }); }) as typeof fetch;
    await Promise.all([api.machines(), api.threads(), api.threads("archived"), api.thread("a b"), api.overview(), api.search("q"), api.protocol(), api.metrics(),
      api.createThread("m", "p", "k", "t"), api.createThread("m", "p", "k"), api.message("t", "x", "k"), api.decide("t", "q", "o", null, "k"), api.cancel("t"), api.retry("t"),
      api.thread_action("t", "archive"), api.prefs("m", { pinned: true }), api.order(["a"]), api.remove("m", "m", "keep"), api.remove("m", "m"), api.restore("m"),
      api.register("h"), api.revoke("m")]);
    env.fetchFn = (async (u: string) => { paths.push(u); return new Response("t"); }) as typeof fetch;
    await api.exportMd("t"); await api.fileText("f");
    expect(paths).toContain("../api/v1/dispatch/threads/a%20b");
    expect(paths).toContain("../api/v1/dispatch/threads?include=archived");
    expect(fileUrl("f1")).toBe("../api/v1/dispatch/files/f1");
    expect(fileUrl("f1", "as=text")).toBe("../api/v1/dispatch/files/f1?as=text");
    expect(streamBase()).toBe("../api/v1/dispatch");
  });

  it("默认 env：sleep / reload / store", async () => {
    await orig.sleep(1);
    expect(orig.now()).toBeGreaterThan(0);
    expect(orig.store).toBeTruthy();
  });
});

describe("copy：clipboard → execCommand → 手动", () => {
  it("三级降级", async () => {
    const manual: string[] = [];
    setManualCopy((t) => manual.push(t));
    Object.defineProperty(window, "isSecureContext", { value: true, configurable: true });
    const w = vi.fn(async () => undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText: w }, configurable: true });
    expect(await copyText("a")).toBe("clipboard");
    w.mockRejectedValueOnce(new Error("拒绝"));
    (document as unknown as { execCommand: () => boolean }).execCommand = () => true;
    expect(await copyText("b")).toBe("exec");
    Object.defineProperty(window, "isSecureContext", { value: false, configurable: true });
    (document as unknown as { execCommand: () => boolean }).execCommand = () => { throw new Error("不支持"); };
    expect(await copyText("c", "标签")).toBe("manual");
    expect(manual).toEqual(["c"]);
    // 对话框里：挂进对话框
    const dlg = document.createElement("div");
    dlg.setAttribute("role", "dialog");
    document.body.appendChild(dlg);
    (document as unknown as { execCommand: () => boolean }).execCommand = () => false;
    expect(execCopy("d")).toBe(false);
    dlg.remove();
  });
});

describe("notify", () => {
  const e = (kind: string, text: string, turn: Record<string, unknown> = {}) => ({ id: 1, seq: 1, turn_id: "t", kind, text, created_at: "", turn: { status: "running", title: "T", ...turn } }) as unknown as DEvent;
  it("标题：待决策 / 未读 / 99+", () => {
    setTitleCount(0);
    expect(document.title).toBe("调度 · 浏览器自动化");
    setTitleCount(3);
    expect(document.title).toBe("(3) 调度 · 浏览器自动化");
    setTitleCount(0, 2);
    expect(document.title).toBe("(2 待决策) 调度 · 浏览器自动化");
    setTitleCount(120, 150);
    expect(document.title).toBe("(99+ 待决策 · 99+ 未读) 调度 · 浏览器自动化");
  });
  it("哪些事件弹通知", () => {
    expect(notifyText(e("decision", JSON.stringify({ question: "Q" })), "M")).toEqual({ title: "M 需要你决定", body: "Q" });
    expect(notifyText(e("decision", "坏"), "M")?.body).toBe("打开会话作答");
    expect(notifyText(e("error", "炸"), "M")?.title).toBe("M 报错");
    expect(notifyText(e("status", "", { status: "failed" }), "M")?.title).toBe("M 会话异常");
    expect(notifyText(e("status", "", { status: "done", result_summary: "好了" }), "M")?.body).toBe("好了");
    expect(notifyText(e("status", "", { status: "done" }), "M")?.body).toBe("T");
    expect(notifyText(e("status", "", { status: "running" }), "M")).toBeNull();
    expect(notifyText(e("status", "", { status: "done", parent_id: "p" }), "M")).toBeNull();
    expect(notifyText(e("output", "x"), "M")).toBeNull();
  });
  it("权限与弹出", async () => {
    const g = globalThis as unknown as { Notification?: unknown };
    const saved = g.Notification;
    delete g.Notification;
    expect(canNotify()).toBe(false);
    expect(await askPermission()).toBe("unsupported");
    expect(show("a", "b", "t", () => undefined)).toBeNull();
    let clicked = 0;
    class N { static permission = "default"; static requestPermission = async () => "granted"; onclick: (() => void) | null = null; close() {} constructor(readonly t: string) {} }
    g.Notification = N;
    expect(await askPermission()).toBe("granted");
    N.permission = "denied";
    expect(await askPermission()).toBe("denied");
    N.permission = "granted";
    const n = show("a", "b", "t", () => { clicked++; }) as unknown as N;
    n.onclick?.();
    expect(clicked).toBe(1);
    g.Notification = saved;
  });
});

describe("highlight", () => {
  it("语言别名、扩展名推断；不认识 / 太长 / 空 → null", async () => {
    expect(langOf("sh")).toBe("bash");
    expect(langOf("", "a.py")).toBe("python");
    expect(langOf("", "")).toBe("");
    expect(langOf("rust")).toBe("rust");
    expect(await highlight("x=1", "python")).toContain("hljs");
    expect(await highlight("x", "brainfuck")).toBeNull();
    expect(await highlight("x", "")).toBeNull();
    expect(await highlight("x".repeat(60001), "python")).toBeNull();
  });
});
