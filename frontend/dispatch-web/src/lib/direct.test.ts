// 盒子直连（2026-11-17）：direct 配置模块 + livePipe 直连分支（历史/发送/轮次状态/重连）。
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { getDirectConfig, directFor, resetDirectConfig, setDirectConfigForTest, reportDirectFailure, reportDirectSuccess, isDirectCircuitBroken, fetchDirectViewport, type DirectConfig } from "./direct";
import { fetchLiveHistory, sendLiveInput, getTurnState, resumeLiveInput } from "./livePipe";

const CFG: DirectConfig = {
  token: "tok-test",
  bases: { "agent-gamma": "https://8920-box1.test.instabox.tech", hark: "https://8920-edge-box-2.test.instabox.tech" },
  accounts: ["agent-gamma", "hark"],
};

function sseBody(parts: string[]) {
  const enc = new TextEncoder();
  let i = 0;
  return { getReader: () => ({ read: async () => (i < parts.length ? { done: false, value: enc.encode(parts[i++]!) } : { done: true, value: undefined }) }) };
}
const sse = (events: unknown[]) => events.map((e) => `data: ${JSON.stringify(e)}\n\n`);

describe("getDirectConfig", () => {
  beforeEach(() => resetDirectConfig());

  it("拉取后端配置并缓存（两次调用只发一次请求）", async () => {
    const mockFetch = vi.fn().mockResolvedValue({ ok: true, json: async () => CFG });
    const c1 = await getDirectConfig(mockFetch as unknown as typeof fetch);
    const c2 = await getDirectConfig(mockFetch as unknown as typeof fetch);
    expect(c1).toEqual(CFG);
    expect(c2).toEqual(CFG);
    expect(mockFetch).toHaveBeenCalledTimes(1);
    expect(mockFetch).toHaveBeenCalledWith("../api/dispatch/direct-config",
      expect.objectContaining({ credentials: "same-origin" }));
  });

  it("未登录（401）/ 无效结构 / 网络异常都返回 null", async () => {
    const f401 = vi.fn().mockResolvedValue({ ok: false, status: 401 });
    expect(await getDirectConfig(f401 as unknown as typeof fetch)).toBeNull();
    resetDirectConfig();
    const fBad = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ bases: {} }) });
    expect(await getDirectConfig(fBad as unknown as typeof fetch)).toBeNull();
    resetDirectConfig();
    const fThrow = vi.fn().mockRejectedValue(new Error("net down"));
    expect(await getDirectConfig(fThrow as unknown as typeof fetch)).toBeNull();
  });

  it("resetDirectConfig 后重新拉取", async () => {
    const mockFetch = vi.fn().mockResolvedValue({ ok: true, json: async () => CFG });
    await getDirectConfig(mockFetch as unknown as typeof fetch);
    resetDirectConfig();
    await getDirectConfig(mockFetch as unknown as typeof fetch);
    expect(mockFetch).toHaveBeenCalledTimes(2);
  });
});

describe("directFor", () => {
  beforeEach(() => resetDirectConfig());

  it("bases 里有的账号返回 base+token，没有的返回 null", async () => {
    setDirectConfigForTest(CFG);
    expect(await directFor("agent-gamma")).toEqual({ base: "https://8920-box1.test.instabox.tech", token: "tok-test" });
    expect(await directFor("agent-alpha")).toBeNull();
    expect(await directFor("agent-beta")).toBeNull();
  });

  it("配置为 null 时一律返回 null", async () => {
    setDirectConfigForTest(null);
    expect(await directFor("agent-gamma")).toBeNull();
  });

  it("连续失败 2 次触发熔断，冷却期内 directFor 返回 null 自动回退网关", async () => {
    setDirectConfigForTest(CFG);
    const now = 1_000_000;
    expect(await directFor("agent-gamma", undefined, now)).toBeTruthy();
    expect(isDirectCircuitBroken("agent-gamma", now)).toBe(false);

    // 第 1 次失败，尚未达到阈值
    reportDirectFailure("agent-gamma", now);
    expect(isDirectCircuitBroken("agent-gamma", now)).toBe(false);
    expect(await directFor("agent-gamma", undefined, now)).toBeTruthy();

    // 第 2 次失败，触发熔断 60s
    reportDirectFailure("agent-gamma", now + 100);
    expect(isDirectCircuitBroken("agent-gamma", now + 100)).toBe(true);
    expect(await directFor("agent-gamma", undefined, now + 100)).toBeNull();

    // 冷却期内（30s）依然熔断
    expect(isDirectCircuitBroken("agent-gamma", now + 30_000)).toBe(true);
    expect(await directFor("agent-gamma", undefined, now + 30_000)).toBeNull();

    // 冷却期（60s）后允许半开探测
    expect(isDirectCircuitBroken("agent-gamma", now + 60_101)).toBe(false);
    expect(await directFor("agent-gamma", undefined, now + 60_101)).toBeTruthy();

    // 探测成功后彻底恢复
    reportDirectSuccess("agent-gamma");
    expect(isDirectCircuitBroken("agent-gamma", now + 65_000)).toBe(false);
    expect(await directFor("agent-gamma", undefined, now + 65_000)).toBeTruthy();
  });
});

describe("livePipe 直连分支（全局 fetch stub，不注入 fetchFn）", () => {
  beforeEach(() => {
    resetDirectConfig();
    setDirectConfigForTest(CFG);
    vi.spyOn(console, "warn").mockImplementation(() => {});
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    resetDirectConfig();
  });

  it("fetchLiveHistory 直连成功：调 daemon /api/messages，带 Bearer 头，不走网关", async () => {
    const mockFetch = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        success: true, changed: true, version: "v1", generating: false, machine_id: "agent-gamma",
        messages: [{ id: "m1", role: "user", text: "hi" }],
      }),
    });
    vi.stubGlobal("fetch", mockFetch);
    const r = await fetchLiveHistory("agent-gamma");
    expect(r.ok).toBe(true);
    expect(r).toHaveLength(1);
    expect(mockFetch).toHaveBeenCalledTimes(1);
    const [url, init] = mockFetch.mock.calls[0] as [string, Record<string, unknown>];
    expect(url).toBe("https://8920-box1.test.instabox.tech/api/messages?limit=50&machine_id=agent-gamma");
    expect((init.headers as Record<string, string>).Authorization).toBe("Bearer tok-test");
  });

  it("fetchLiveHistory 带 force=true 直连追加 &force=true", async () => {
    const mockFetch = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        success: true, changed: true, version: "v1", generating: false, machine_id: "agent-gamma",
        messages: [{ id: "m1", role: "user", text: "hi" }],
      }),
    });
    vi.stubGlobal("fetch", mockFetch);
    const r = await fetchLiveHistory("agent-gamma", undefined, { force: true });
    expect(r.ok).toBe(true);
    expect(mockFetch).toHaveBeenCalledTimes(1);
    const [url] = mockFetch.mock.calls[0] as [string, Record<string, unknown>];
    expect(url).toBe("https://8920-box1.test.instabox.tech/api/messages?limit=50&machine_id=agent-gamma&force=true");
  });

  it("fetchLiveHistory 直连 404（端口未发布）时回退后端网关", async () => {
    const mockFetch = vi.fn().mockImplementation(async (url: string) => {
      if (url.startsWith("https://8920-box1")) return { ok: false, status: 404 };
      return {
        ok: true,
        json: async () => ({ ok: true, messages: [{ id: "g1", role: "user", text: "gw" }], version: "v2", changed: true }),
      };
    });
    vi.stubGlobal("fetch", mockFetch);
    const r = await fetchLiveHistory("agent-gamma");
    expect(r.ok).toBe(true);
    expect(r).toHaveLength(1);
    expect((r as unknown as { id: string }[])[0]?.id).toBe("g1");
    expect(mockFetch).toHaveBeenCalledTimes(2);
    expect(String(mockFetch.mock.calls[1]?.[0])).toContain("/v1/dispatch/live/agent-gamma/history");
  });

  it("fetchLiveHistory：bases 里没有的账号直接走后端，不碰直连", async () => {
    const mockFetch = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ ok: true, messages: [{ id: "b1", role: "user", text: "local" }], version: "v3", changed: true }),
    });
    vi.stubGlobal("fetch", mockFetch);
    const r = await fetchLiveHistory("agent-alpha");
    expect(r.ok).toBe(true);
    expect(mockFetch).toHaveBeenCalledTimes(1);
    expect(String(mockFetch.mock.calls[0]?.[0])).toContain("/v1/dispatch/live/agent-alpha/history");
  });

  it("sendLiveInput 直连成功：POST daemon /api/chat，SSE 流式回调正常", async () => {
    const mockFetch = vi.fn().mockResolvedValue({
      ok: true,
      body: sseBody(sse([
        { type: "status", status: "sent", dom_msg_id: "d1", seq: 7, client_msg_id: "c1" },
        { type: "delta", text: "你好" },
        { type: "done", full_text: "你好" },
      ])),
    });
    vi.stubGlobal("fetch", mockFetch);
    const seen: string[] = [];
    let final = "";
    await sendLiveInput("agent-gamma", "hi", {
      client_msg_id: "c1",
      onSent: (rc) => seen.push("sent:" + (rc.dom_msg_id ?? "")),
      onDelta: (d) => seen.push("delta:" + d),
      onDone: (t) => { final = t; },
    });
    expect(seen).toEqual(["sent:d1", "delta:你好"]);
    expect(final).toBe("你好");
    expect(mockFetch).toHaveBeenCalledTimes(1);
    const [url, init] = mockFetch.mock.calls[0] as [string, Record<string, unknown>];
    expect(url).toBe("https://8920-box1.test.instabox.tech/api/chat");
    expect((init.headers as Record<string, string>).Authorization).toBe("Bearer tok-test");
    const body = JSON.parse(String(init.body));
    expect(body.machine_id).toBe("agent-gamma");
    expect(body.text).toBe("hi");
    expect(body.client_msg_id).toBe("c1");
  });

  it("sendLiveInput 直连 404 时回退后端网关（同一 cid）", async () => {
    const mockFetch = vi.fn().mockImplementation(async (url: string) => {
      if (url.startsWith("https://8920-box1")) return { ok: false, status: 404 };
      return { ok: true, body: sseBody(sse([{ type: "done", full_text: "gw-ok" }])) };
    });
    vi.stubGlobal("fetch", mockFetch);
    let final = "";
    await sendLiveInput("agent-gamma", "hi", { client_msg_id: "c9", onDone: (t) => { final = t; } });
    expect(final).toBe("gw-ok");
    expect(mockFetch).toHaveBeenCalledTimes(2);
    expect(String(mockFetch.mock.calls[1]?.[0])).toContain("/v1/dispatch/live/agent-gamma/input");
    expect(JSON.parse(String((mockFetch.mock.calls[1]?.[1] as Record<string, unknown>).body)).client_msg_id).toBe("c9");
  });

  it("sendLiveInput 直连 409 去重：交付 onAlreadySent，不回退后端", async () => {
    const mockFetch = vi.fn().mockResolvedValue({
      ok: false, status: 409,
      json: async () => ({ detail: "duplicate client_msg_id", outcome: { dom_msg_id: "d9", seq: 3 } }),
    });
    vi.stubGlobal("fetch", mockFetch);
    let receipt: unknown = null;
    await sendLiveInput("agent-gamma", "hi", { client_msg_id: "c9", onAlreadySent: (r) => { receipt = r; } });
    expect(receipt).toEqual({ dom_msg_id: "d9", seq: 3, client_msg_id: "c9" });
    expect(mockFetch).toHaveBeenCalledTimes(1);
  });

  it("sendLiveInput 带附件时不直连，直接走后端网关", async () => {
    const mockFetch = vi.fn().mockResolvedValue({ ok: true, body: sseBody(sse([{ type: "done", full_text: "att-ok" }])) });
    vi.stubGlobal("fetch", mockFetch);
    let final = "";
    await sendLiveInput("agent-gamma", "hi", { attachments: ["file-1"], onDone: (t) => { final = t; } });
    expect(final).toBe("att-ok");
    expect(mockFetch).toHaveBeenCalledTimes(1);
    expect(String(mockFetch.mock.calls[0]?.[0])).toContain("/v1/dispatch/live/agent-gamma/input");
  });

  it("getTurnState 直连成功与回退", async () => {
    const mockFetch = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ client_msg_id: "c1", machine_id: "agent-gamma", state: "done", text: "ok" }),
    });
    vi.stubGlobal("fetch", mockFetch);
    const r1 = await getTurnState("agent-gamma", "c1");
    expect(r1).toEqual({ ok: true, turn: { client_msg_id: "c1", machine_id: "agent-gamma", state: "done", text: "ok" } });
    expect(String(mockFetch.mock.calls[0]?.[0])).toBe("https://8920-box1.test.instabox.tech/api/chat/c1?machine_id=agent-gamma");

    const mockFetch2 = vi.fn().mockImplementation(async (url: string) => {
      if (url.startsWith("https://8920-box1")) return { ok: false, status: 404 };
      return { ok: true, json: async () => ({ client_msg_id: "c1", machine_id: "agent-gamma", state: "streaming", text: "half" }) };
    });
    vi.stubGlobal("fetch", mockFetch2);
    const r2 = await getTurnState("agent-gamma", "c1");
    expect(r2.ok).toBe(true);
    if (r2.ok) expect(r2.turn.state).toBe("streaming");
    expect(mockFetch2).toHaveBeenCalledTimes(2);
  });

  it("resumeLiveInput 直连成功：GET daemon /api/chat/stream/{cid}，resumed 替换正文", async () => {
    const mockFetch = vi.fn().mockResolvedValue({
      ok: true,
      body: sseBody(sse([
        { type: "status", status: "resumed", text_so_far: "半句" },
        { type: "delta", text: "后半" },
        { type: "done", full_text: "半句后半" },
      ])),
    });
    vi.stubGlobal("fetch", mockFetch);
    let resumed = "";
    let final = "";
    await resumeLiveInput("agent-gamma", "c5", {
      onResumed: (t) => { resumed = t; },
      onDone: (t) => { final = t; },
    });
    expect(resumed).toBe("半句");
    expect(final).toBe("半句后半");
    expect(mockFetch).toHaveBeenCalledTimes(1);
    expect(String(mockFetch.mock.calls[0]?.[0])).toBe("https://8920-box1.test.instabox.tech/api/chat/stream/c5?machine_id=agent-gamma");
  });
});

describe("fetchDirectViewport", () => {
  beforeEach(() => {
    resetDirectConfig();
    vi.restoreAllMocks();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("直连账号拉取视口成功：返回 200 与 blob/etag，携带 Bearer Token 与 If-None-Match", async () => {
    setDirectConfigForTest(CFG);
    const mockBlob = new Blob(["fake-img"]);
    const mockFetch = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      headers: new Headers({ ETag: '"test-etag-1"' }),
      blob: async () => mockBlob,
    });

    const res = await fetchDirectViewport("agent-gamma", '"prev-etag"', mockFetch as unknown as typeof fetch);
    expect(res).not.toBeNull();
    expect(res?.status).toBe(200);
    expect(res?.etag).toBe('"test-etag-1"');
    expect(res?.blob).toBe(mockBlob);

    expect(mockFetch).toHaveBeenCalledTimes(1);
    const [callUrl, callOpts] = mockFetch.mock.calls[0] as [string, RequestInit];
    expect(callUrl).toContain("https://8920-box1.test.instabox.tech/api/screenshot");
    expect(callUrl).toContain("machine_id=agent-gamma");
    expect(callUrl).toContain("scale=0.5");
    expect(callUrl).toContain("quality=35");
    expect(callUrl).toContain("fmt=webp");
    expect((callOpts.headers as Record<string, string>)["Authorization"]).toBe("Bearer tok-test");
    expect((callOpts.headers as Record<string, string>)["If-None-Match"]).toBe('"prev-etag"');
  });

  it("直连账号返回 304 Not Modified：状态为 304，不下载 blob，返回既有 etag", async () => {
    setDirectConfigForTest(CFG);
    const mockFetch = vi.fn().mockResolvedValue({
      ok: true,
      status: 304,
      headers: new Headers({ ETag: '"prev-etag"' }),
    });

    const res = await fetchDirectViewport("agent-gamma", '"prev-etag"', mockFetch as unknown as typeof fetch);
    expect(res).not.toBeNull();
    expect(res?.status).toBe(304);
    expect(res?.etag).toBe('"prev-etag"');
    expect(res?.blob).toBeUndefined();
  });

  it("直连失败或非 200/304：上报失败并返回 null，以便调用方回退网关", async () => {
    setDirectConfigForTest(CFG);
    const mockFetch = vi.fn().mockRejectedValue(new Error("Network connection lost"));

    const res = await fetchDirectViewport("agent-gamma", undefined, mockFetch as unknown as typeof fetch);
    expect(res).toBeNull();
    // 失败 1 次
    expect(isDirectCircuitBroken("agent-gamma")).toBe(false);

    // 再失败 1 次，触发熔断
    await fetchDirectViewport("agent-gamma", undefined, mockFetch as unknown as typeof fetch);
    expect(isDirectCircuitBroken("agent-gamma")).toBe(true);

    // 熔断后直接返回 null，不触发 fetch
    mockFetch.mockClear();
    const resBroken = await fetchDirectViewport("agent-gamma", undefined, mockFetch as unknown as typeof fetch);
    expect(resBroken).toBeNull();
    expect(mockFetch).not.toHaveBeenCalled();
  });

  it("非直连账号（agent-alpha）：直接返回 null", async () => {
    setDirectConfigForTest(CFG);
    const mockFetch = vi.fn();
    const res = await fetchDirectViewport("agent-alpha", undefined, mockFetch as unknown as typeof fetch);
    expect(res).toBeNull();
    expect(mockFetch).not.toHaveBeenCalled();
  });
});
