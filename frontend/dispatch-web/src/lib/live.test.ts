import { Live } from "./live";
import type { ConnMode, DEvent } from "./types";
import { FakeES } from "@/test/server";

const E = (id: number): DEvent => ({ id, seq: id, turn_id: "t", kind: "output", text: "x" + id, created_at: "" });
const flush = () => new Promise((r) => setTimeout(r, 0));

function mk(over: Partial<ConstructorParameters<typeof Live>[0]> = {}) {
  const got: number[] = [];
  const st: [ConnMode, string | undefined][] = [];
  let resets = 0;
  const l = new Live({ base: "/b", onEvent: (e) => got.push(e.id), onStatus: (m, d) => st.push([m, d]), onReset: () => { resets++; },
    ES: FakeES as unknown as typeof EventSource, helloMs: 50, retrySseMs: 60, sleep: () => Promise.resolve(), ...over });
  return { l, got, st, resets: () => resets };
}

beforeEach(() => { FakeES.all = []; vi.useRealTimers(); });

describe("Live：SSE / 降级 / 补齐", () => {
  it("SSE：hello → sse；事件按 id 去重，游标只进不退；坏包忽略；reset → onReset", () => {
    const { l, got, st, resets } = mk();
    l.start(5);
    const es = FakeES.last();
    expect(es.url).toBe("/b/stream?after=5");
    es.emit("hello", {});
    expect(l.mode).toBe("sse");
    es.emit("ev", E(7)); es.emit("ev", E(7)); es.emit("ev", E(6)); es.emit("ev", "{坏");
    expect(got).toEqual([7, 6]);
    expect(l.cursor).toBe(7);
    l.deliver({ id: "x" } as unknown as DEvent);
    es.emit("reset", {});
    expect(resets()).toBe(1);
    expect(es.closed).toBe(true);
    expect(st[0]![0]).toBe("connecting");
  });

  it("seen 集合超过 4000 时裁剪", () => {
    const { l } = mk();
    for (let i = 1; i <= 4002; i++) l.deliver(E(i));
    expect(l.cursor).toBe(4002);
  });

  it("6 秒（这里 50ms）没有 hello → 降级长轮询；之后回到 SSE", async () => {
    let calls = 0;
    const fetchFn = vi.fn(async () => {
      calls++;
      if (calls === 1) return new Response(JSON.stringify({ events: [E(3)] }), { status: 200 });
      return new Promise<Response>(() => undefined);
    });
    const { l, got } = mk({ fetchFn: fetchFn as unknown as typeof fetch });
    l.start(0);
    await new Promise((r) => setTimeout(r, 80));
    expect(l.mode).toBe("poll");
    expect(got).toEqual([3]);
    await new Promise((r) => setTimeout(r, 80));
    expect(FakeES.all.length).toBeGreaterThan(1);
    l.stop();
  });

  it("没有 EventSource → 直接长轮询；401 → 离线 + reset；HTTP 错误 → 离线退避后继续；reset 字段 → onReset", async () => {
    const seq = [new Response("{}", { status: 401 })];
    const f1 = vi.fn(async () => seq.shift() ?? new Promise<Response>(() => undefined));
    const a = mk({ ES: null, fetchFn: f1 as unknown as typeof fetch });
    a.l.start(0);
    await flush(); await flush();
    expect(a.l.mode).toBe("offline");
    expect(a.resets()).toBe(1);
    a.l.stop();

    const seq2 = [new Response("{}", { status: 500 }), new Response(JSON.stringify({ events: [], reset: true }), { status: 200 })];
    const f2 = vi.fn(async () => seq2.shift() ?? new Promise<Response>(() => undefined));
    const b = mk({ ES: null, fetchFn: f2 as unknown as typeof fetch });
    b.l.start(0);
    await vi.waitFor(() => expect(b.resets()).toBe(1));
    expect(b.st.some(([m]) => m === "offline")).toBe(true);
    b.l.stop();
  });

  it("onerror：连接还在重连中 → reconnecting；已关闭且有过 hello → 退避重连；连续 3 次 → 降级", async () => {
    const { l } = mk({ helloMs: 1e6, fetchFn: (() => new Promise<Response>(() => undefined)) as unknown as typeof fetch });
    l.start(0);
    let es = FakeES.last();
    es.emit("hello", {});
    es.readyState = 0; es.onerror?.(new Event("error"));
    expect(l.mode).toBe("reconnecting");
    es.readyState = 2; es.onerror?.(new Event("error"));
    expect(l.mode).toBe("reconnecting");
    await new Promise((r) => setTimeout(r, 2100));
    es = FakeES.last();
    es.emit("hello", {});
    l.fails = 2;
    es.readyState = 2; es.onerror?.(new Event("error"));
    expect(l.mode).toBe("poll");
    // 旧连接的错误不再处理
    es.onerror?.(new Event("error"));
    l.stop();
  }, 10000);

  it("没 hello 就断 → 降级", () => {
    const { l } = mk({ fetchFn: (() => new Promise<Response>(() => undefined)) as unknown as typeof fetch });
    l.start(0);
    const es = FakeES.last();
    es.readyState = 2; es.onerror?.(new Event("error"));
    expect(l.mode).toBe("poll");
    l.stop();
  });

  it("offline() 断开并显示离线；kick() 立即重连；停止后都无效", async () => {
    let wakeCalled = 0;
    const { l } = mk({ fetchFn: (() => Promise.reject(new Error("断网"))) as unknown as typeof fetch, sleep: undefined });
    l.start(0);
    FakeES.last().emit("hello", {});
    l.offline();
    expect(l.mode).toBe("offline");
    l.kick();
    expect(FakeES.all.length).toBe(2);
    // 退避中（长轮询失败在 sleep 里）kick → wake
    l.toPoll("测");
    await flush(); await flush();
    expect(l.mode).toBe("offline");
    (l as unknown as { wake: () => void }).wake = () => { wakeCalled++; };
    l.kick();
    expect(wakeCalled).toBe(1);
    l.stop();
    l.offline(); l.kick(); l.sse();
    expect(l.stopped).toBe(true);
  });

  it("长轮询 AbortError 静默退出；代际变化后退出", async () => {
    const abort = Object.assign(new Error("a"), { name: "AbortError" });
    const { l } = mk({ ES: null, fetchFn: (() => Promise.reject(abort)) as unknown as typeof fetch });
    l.start(0);
    await flush();
    expect(l.mode).toBe("poll");
    l.stop();
    // 请求返回时代际已变（offline() 期间）
    let res!: (r: Response) => void;
    const m = mk({ ES: null, fetchFn: (() => new Promise<Response>((r) => { res = r; })) as unknown as typeof fetch });
    m.l.start(0);
    await flush();
    m.l.offline();
    res(new Response(JSON.stringify({ events: [E(9)] }), { status: 200 }));
    await flush(); await flush();
    expect(m.got).toEqual([9]);
    m.l.stop();
    // 失败后代际已变
    let rej!: (e: Error) => void;
    const n = mk({ ES: null, fetchFn: (() => new Promise<Response>((_, j) => { rej = j; })) as unknown as typeof fetch });
    n.l.start(0);
    await flush();
    n.l.offline();
    rej(new Error("x"));
    await flush();
    n.l.stop();
    // sleep 期间代际变化
    let wake!: () => void;
    const k = mk({ ES: null, fetchFn: (() => Promise.reject(new Error("y"))) as unknown as typeof fetch, sleep: () => new Promise<void>((r) => { wake = r; }) });
    k.l.start(0);
    await flush(); await flush();
    (k.l as unknown as { gen: number }).gen++;
    wake();
    await flush();
    k.l.stop();
  });

  it("默认参数：全局 EventSource、默认 hello 超时 / 重试间隔、默认 fetch 与 sleep；kick 在 sse / 已有连接时无操作", async () => {
    (globalThis as unknown as { EventSource: unknown }).EventSource = FakeES;
    const st: ConnMode[] = [];
    const l = new Live({ base: "/b", onEvent: () => undefined, onStatus: (m) => st.push(m), onReset: () => undefined });
    l.start(1);
    const es = FakeES.last();
    es.emit("hello", {});
    l.kick();
    expect(FakeES.all).toHaveLength(1);
    es.readyState = 0; es.onerror?.(new Event("error"));
    l.kick();
    expect(FakeES.all).toHaveLength(1);
    l.offline();
    expect(st[st.length - 1]).toBe("offline");
    const f = vi.spyOn(globalThis, "fetch").mockImplementation(() => new Promise<Response>(() => undefined));
    l.toPoll("测默认 fetch");
    expect(f).toHaveBeenCalled();
    l.stop();
    f.mockRestore();
  });

  it("降级计时到点时已回到 SSE / 已停止 → 不再切；轮询响应没有 events 字段也行", async () => {
    const fetchFn = vi.fn(async () => new Response(JSON.stringify({}), { status: 200 }));
    let n = 0;
    const { l } = mk({ fetchFn: (async () => (n++ ? new Promise<Response>(() => undefined) : fetchFn())) as unknown as typeof fetch, helloMs: 1e6 });
    l.toPoll("测");
    await flush(); await flush();
    expect(l.mode).toBe("poll");
    l.sse();
    FakeES.last().emit("hello", {});
    const before = FakeES.all.length;
    await new Promise((r) => setTimeout(r, 90));
    expect(FakeES.all.length).toBe(before);
    l.toPoll("再测");
    l.stop();
    await new Promise((r) => setTimeout(r, 90));
    expect(FakeES.all.length).toBe(before);
  });
});

describe("Live：机器列表变化信号（Hark 账号上报等）", () => {
  it("SSE `machines` 事件 → onMachines；长轮询 machines_rev 变化才触发（首个值只记录）", async () => {
    const { Live } = await import("./live");
    const listeners: Record<string, (m: MessageEvent) => void> = {};
    class ES { constructor(public url: string) { inst = this; } addEventListener(k: string, f: (m: MessageEvent) => void) { listeners[k] = f; } close() {} onerror: unknown = null }
    let inst: ES | null = null;
    const onM = vi.fn();
    const l = new Live({ base: "/x", onEvent: () => {}, onStatus: () => {}, onReset: () => {}, onMachines: onM, ES: ES as unknown as typeof EventSource });
    l.start(0);
    expect(inst).not.toBeNull();
    listeners.hello!({ data: "{}" } as MessageEvent);
    listeners.machines!({ data: '{"rev":1}' } as MessageEvent);
    expect(onM).toHaveBeenCalledTimes(1);
    l.stop();
    // 长轮询
    const revs = [3, 3, 4];
    let n = 0;
    const onM2 = vi.fn();
    const l2 = new Live({ base: "/x", onEvent: () => {}, onStatus: () => {}, onReset: () => {}, onMachines: onM2, ES: null,
      fetchFn: (async () => { const r = revs[n++]; if (r === undefined) { l2.stop(); return new Response(JSON.stringify({ events: [] }), { status: 200 }); } return new Response(JSON.stringify({ events: [], cursor: 0, machines_rev: r }), { status: 200 }); }) as unknown as typeof fetch });
    l2.start(0);
    await vi.waitFor(() => expect(n).toBeGreaterThanOrEqual(4));
    expect(onM2).toHaveBeenCalledTimes(1);
  });
});
