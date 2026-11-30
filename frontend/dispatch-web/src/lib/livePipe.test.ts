import { describe, it, expect, vi } from "vitest";
import {
  LivePipeMessageAccumulator,
  fetchLiveHistory,
  interruptLiveGeneration,
  sendLiveInput,
  getTurnState,
  resolveUnknownTurn,
  mergeLiveMessages,
  pollHealth,
  pollBackoffMs,
  findTurnAssistantIndex,
  findTurnUserIndex,
  applyPendingInterrupted,
  applyPendingUnknown,
  PENDING_INTERRUPTED_TTL_MS,
  PENDING_UNKNOWN_TTL_MS,
  liveMsgsCache,
  LIVE_CACHE_TTL_MS,
  setLiveMsgsCache,
  touchLiveMsgsCache,
  getFreshLiveMsgs,
  sameLiveContent,
  pickScrollAnchor,
  anchorScrollDelta,
  type LiveMessage,
  type PendingInterrupted,
  type PendingUnknown,
} from "./livePipe";

describe("LivePipeMessageAccumulator", () => {
  it("accumulates delta text in order", () => {
    const acc = new LivePipeMessageAccumulator();
    expect(acc.getText()).toBe("");
    expect(acc.isDone()).toBe(false);

    acc.pushDelta("Hello ");
    acc.pushDelta("world!");
    expect(acc.getText()).toBe("Hello world!");
    expect(acc.isDone()).toBe(false);

    acc.finish("Hello world! (final)");
    expect(acc.getText()).toBe("Hello world! (final)");
    expect(acc.isDone()).toBe(true);
  });

  it("handles buttons and attachments", () => {
    const acc = new LivePipeMessageAccumulator();
    acc.setButtons(["确定", "取消"]);
    expect(acc.getButtons()).toEqual(["确定", "取消"]);

    acc.reset();
    expect(acc.getText()).toBe("");
    expect(acc.getButtons()).toEqual([]);
  });
});

describe("LivePipe API calls", () => {
  it("fetchLiveHistory queries live history endpoint", async () => {
    const mockFetch = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        ok: true,
        machine_id: "agent-alpha",
        messages: [{ id: "m1", role: "user", text: "hi" }],
      }),
    });

    const msgs = await fetchLiveHistory("agent-alpha", { fetchFn: mockFetch as any, root: "../api" });
    expect(mockFetch).toHaveBeenCalledWith(
      "../api/v1/dispatch/live/agent-alpha/history",
      expect.objectContaining({ credentials: "same-origin" })
    );
    expect(msgs).toHaveLength(1);
    expect(msgs[0]?.text).toBe("hi");
  });

  it("interruptLiveGeneration calls interrupt endpoint with POST", async () => {
    const mockFetch = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ ok: true, interrupted: true }),
    });

    const res = await interruptLiveGeneration("agent-alpha", { fetchFn: mockFetch as any, root: "../api" });
    expect(mockFetch).toHaveBeenCalledWith(
      "../api/v1/dispatch/live/agent-alpha/interrupt",
      expect.objectContaining({ method: "POST" })
    );
    expect(res).toBe(true);
  });

  it("mergeLiveMessages preserves in-flight pending assistant replies", async () => {
    const { mergeLiveMessages } = await import("./livePipe");
    const prev = [
      { id: "m1", role: "user" as const, text: "你好" },
      { id: "m2", role: "assistant" as const, text: "你好！有什么我可以帮你的？" },
      { id: "live-u-1", role: "user" as const, text: "今天天气如何" },
      { id: "live-a-1", role: "assistant" as const, text: "今天天气晴朗，温度20度。" },
    ];
    // 假设 DOM 刚收录到 user 消息，但尚未输出 assistant 消息（或只收录了前面的历史）
    const incoming1 = [
      { id: "m1", role: "user" as const, text: "你好" },
      { id: "m2", role: "assistant" as const, text: "你好！有什么我可以帮你的？" },
      { id: "dom-u-1", role: "user" as const, text: "今天天气如何" },
    ];
    const merged1 = mergeLiveMessages(prev, incoming1);
    expect(merged1.some((m) => m.id === "live-a-1")).toBe(true);
    expect(merged1[merged1.length - 1]?.text).toBe("今天天气晴朗，温度20度。");

    // 假设 DOM 已经完整输出了 assistant 消息
    const incoming2 = [
      { id: "m1", role: "user" as const, text: "你好" },
      { id: "m2", role: "assistant" as const, text: "你好！有什么我可以帮你的？" },
      { id: "dom-u-1", role: "user" as const, text: "今天天气如何" },
      { id: "dom-a-1", role: "assistant" as const, text: "今天天气晴朗，温度20度。（最终）" },
    ];
    const merged2 = mergeLiveMessages(prev, incoming2);
    expect(merged2.some((m) => m.id === "live-a-1")).toBe(false);
    expect(merged2[merged2.length - 1]?.id).toBe("dom-a-1");
    expect(merged2[merged2.length - 1]?.text).toBe("今天天气晴朗，温度20度。（最终）");
  });
});

describe("mergeLiveMessages identity rules", () => {
  it("old identical text does not confirm a new message; new DOM message does", async () => {
    const { mergeLiveMessages } = await import("./livePipe");
    const prev = [
      { id: "p1", role: "user" as const, text: "你：好" },
      { id: "p2", role: "assistant" as const, text: "收到" },
      { id: "live-u-9", role: "user" as const, text: "好", client_msg_id: "live-u-9", sent_at: 1000 },
    ];
    const stillOld = mergeLiveMessages(prev, [prev[0]!, prev[1]!], 2000);
    expect(stillOld.map((m) => m.id)).toEqual(["p1", "p2", "live-u-9"]);
    const withNew = mergeLiveMessages(prev, [prev[0]!, prev[1]!, { id: "p3", role: "user" as const, text: "你：好" }], 2000);
    expect(withNew.map((m) => m.id)).toEqual(["p1", "p2", "p3"]);
  });

  it("dedupes same id in incoming when daemon has no seq (old daemon, 2026-11-18)", async () => {
    const { mergeLiveMessages } = await import("./livePipe");
    const prev = [
      { id: "p1", role: "user" as const, text: "你：好" },
      { id: "p2", role: "assistant" as const, text: "收到" },
    ];
    // 同一条回复在 incoming 里出现两次（无 seq 时 dedupeBySeq 是空操作），只应保留一条
    const dup = { id: "p3", role: "assistant" as const, text: "报告全文" };
    const out = mergeLiveMessages(prev, [prev[0]!, prev[1]!, dup, dup], 2000);
    expect(out.map((m) => m.id)).toEqual(["p1", "p2", "p3"]);
  });

  it("matches by client_msg_id even when text differs", async () => {
    const { mergeLiveMessages } = await import("./livePipe");
    const prev = [{ id: "live-u-1", role: "user" as const, text: "a  b", client_msg_id: "live-u-1", sent_at: 1 }];
    const out = mergeLiveMessages(prev, [{ id: "x9", role: "user" as const, text: "你：a b（编辑后）", client_msg_id: "live-u-1" }], 2);
    expect(out.map((m) => m.id)).toEqual(["x9"]);
  });

  it("empty-text incoming user message never confirms a pending one", async () => {
    const { mergeLiveMessages } = await import("./livePipe");
    const prev = [
      { id: "p0", role: "assistant" as const, text: "hi" },
      { id: "live-u-1", role: "user" as const, text: "hello", sent_at: 1 },
    ];
    const out = mergeLiveMessages(prev, [prev[0]!, { id: "img", role: "user" as const, text: "" }], 2);
    expect(out.some((m) => m.id === "live-u-1")).toBe(true);
  });

  it("pending user expires to unconfirmed after 30s", async () => {
    const { mergeLiveMessages, PENDING_CONFIRM_MS } = await import("./livePipe");
    const prev = [
      { id: "p0", role: "assistant" as const, text: "hi" },
      { id: "live-u-1", role: "user" as const, text: "hello", sent_at: 0 },
    ];
    const out = mergeLiveMessages(prev, [prev[0]!], PENDING_CONFIRM_MS + 1);
    expect(out.find((m) => m.id === "live-u-1")?.delivery).toBe("unconfirmed");
  });

  it("sendLiveInput reassembles SSE lines split across reads", async () => {
    const { sendLiveInput } = await import("./livePipe");
    const enc = new TextEncoder();
    const parts = ['data: {"type":"status","status":"typing"}\n\ndata: {"type":"del', 'ta","text":"你好"}\n\ndata: {"type":"done","full_', 'text":"你好"}\n\n'];
    let i = 0;
    const body = { getReader: () => ({ read: async () => (i < parts.length ? { done: false, value: enc.encode(parts[i++]!) } : { done: true, value: undefined }) }) };
    const mockFetch = vi.fn().mockResolvedValue({ ok: true, body });
    const seen: string[] = [];
    let final = "";
    await sendLiveInput("agent-alpha", "hi", {
      onStatus: (s) => seen.push("status:" + s),
      onDelta: (d) => seen.push("delta:" + d),
      onDone: (t) => { final = t; },
    }, { fetchFn: mockFetch as any, root: "../api" });
    expect(seen).toEqual(["status:typing", "delta:你好"]);
    expect(final).toBe("你好");
  });
});

describe("v2 fetchLiveHistory（判别式结果 §2.7.2）", () => {
  it("成功返回 ok:true 并透传 seq / last_change_at", async () => {
    const mockFetch = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ ok: true, messages: [{ id: "m1", role: "user", text: "hi", seq: 7 }], version: "v9", changed: true, generating: true, seq: 7, last_change_at: 123 }),
    });
    const r = await fetchLiveHistory("agent-alpha", { fetchFn: mockFetch as any, root: "../api" });
    expect(r.ok).toBe(true);
    if (r.ok) {
      expect(r.seq).toBe(7);
      expect(r.last_change_at).toBe(123);
      expect(r.generating).toBe(true);
      expect(r.changed).toBe(true);
    }
    expect(r).toHaveLength(1);
  });

  it("HTTP 错误返回 ok:false（不再等同于「无变化」）", async () => {
    const mockFetch = vi.fn().mockResolvedValue({
      ok: false, status: 502,
      json: async () => ({ ok: false, error: "daemon 挂了" }),
    });
    const r = await fetchLiveHistory("agent-alpha", { fetchFn: mockFetch as any, root: "../api" });
    expect(r.ok).toBe(false);
    if (!r.ok) expect(r.error).toBe("daemon 挂了");
    expect(r.changed).toBe(false);
    expect(r).toHaveLength(0);
  });

  it("fetch 抛错返回 ok:false", async () => {
    const mockFetch = vi.fn().mockRejectedValue(new TypeError("Failed to fetch"));
    const r = await fetchLiveHistory("agent-alpha", { fetchFn: mockFetch as any, root: "../api" });
    expect(r.ok).toBe(false);
    if (!r.ok) expect(r.error).toContain("Failed to fetch");
  });

  it("sinceSeq 走 ?since_seq=；否则走 ?since_version=", async () => {
    const mockFetch = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ changed: false, version: "v1" }) });
    await fetchLiveHistory("agent-alpha", { fetchFn: mockFetch as any, root: "../api", sinceSeq: 42 });
    expect(mockFetch).toHaveBeenCalledWith(expect.stringContaining("since_seq=42"), expect.anything());
    mockFetch.mockClear();
    await fetchLiveHistory("agent-alpha", "v1", { fetchFn: mockFetch as any, root: "../api" });
    expect(mockFetch).toHaveBeenCalledWith(expect.stringContaining("since_version=v1"), expect.anything());
  });
});

describe("v2 sendLiveInput（终结纪律 §2.3.5）", () => {
  const streamBody = (parts: string[]) => {
    const enc = new TextEncoder();
    let i = 0;
    return { getReader: () => ({ read: async () => (i < parts.length ? { done: false, value: enc.encode(parts[i++]!) } : { done: true, value: undefined }) }) };
  };
  const sse = (events: unknown[]) => events.map((e) => `data: ${JSON.stringify(e)}\n\n`);

  it("裸 EOF → onUnknown，绝不调 onDone（F2 修复）", async () => {
    const mockFetch = vi.fn().mockResolvedValue({ ok: true, body: streamBody(sse([{ type: "status", status: "typing" }, { type: "delta", text: "半句" }])) });
    const onDone = vi.fn();
    const onUnknown = vi.fn();
    const onError = vi.fn();
    await sendLiveInput("agent-alpha", "hi", { onDone, onUnknown, onError }, { fetchFn: mockFetch as any, root: "../api" });
    expect(onDone).not.toHaveBeenCalled();
    expect(onError).not.toHaveBeenCalled();
    expect(onUnknown).toHaveBeenCalledTimes(1);
    expect(onUnknown).toHaveBeenCalledWith("半句");
  });

  it("interrupted → onInterrupted（带部分正文），不调 onDone", async () => {
    const mockFetch = vi.fn().mockResolvedValue({ ok: true, body: streamBody(sse([{ type: "delta", text: "半句" }, { type: "interrupted", message: "stopped" }])) });
    const onDone = vi.fn();
    const onInterrupted = vi.fn();
    await sendLiveInput("agent-alpha", "hi", { onDone, onInterrupted }, { fetchFn: mockFetch as any, root: "../api" });
    expect(onDone).not.toHaveBeenCalled();
    expect(onInterrupted).toHaveBeenCalledWith("半句");
  });

  it("gateway_error → onUnknown（带 code），不调 onDone", async () => {
    const mockFetch = vi.fn().mockResolvedValue({ ok: true, body: streamBody(sse([{ type: "delta", text: "半句" }, { type: "gateway_error", code: "daemon_stream_lost" }])) });
    const onDone = vi.fn();
    const onUnknown = vi.fn();
    await sendLiveInput("agent-alpha", "hi", { onDone, onUnknown }, { fetchFn: mockFetch as any, root: "../api" });
    expect(onDone).not.toHaveBeenCalled();
    expect(onUnknown).toHaveBeenCalledWith("半句", { code: "daemon_stream_lost" });
  });

  it("done + truncated → onDone 带 meta.truncated / reply_seq", async () => {
    const mockFetch = vi.fn().mockResolvedValue({ ok: true, body: streamBody(sse([{ type: "done", full_text: "全文", truncated: true, reply_seq: 12 }])) });
    const onDone = vi.fn();
    await sendLiveInput("agent-alpha", "hi", { onDone }, { fetchFn: mockFetch as any, root: "../api" });
    expect(onDone).toHaveBeenCalledWith("全文", { truncated: true, reply_seq: 12 });
  });

  it("sent 事件 → onSent（dom_msg_id + seq）且 onStatus 也收到 sent", async () => {
    const mockFetch = vi.fn().mockResolvedValue({ ok: true, body: streamBody(sse([{ type: "status", status: "sent", dom_msg_id: "d1", seq: 7, client_msg_id: "c1" }, { type: "done", full_text: "ok" }])) });
    const onSent = vi.fn();
    const onStatus = vi.fn();
    await sendLiveInput("agent-alpha", "hi", { onSent, onStatus }, { fetchFn: mockFetch as any, root: "../api" });
    expect(onSent).toHaveBeenCalledWith({ dom_msg_id: "d1", seq: 7, client_msg_id: "c1" });
    expect(onStatus).toHaveBeenCalledWith("sent");
  });

  it("error 事件 → onError 带 code 且 terminal:true", async () => {
    const mockFetch = vi.fn().mockResolvedValue({ ok: true, body: streamBody(sse([{ type: "error", code: "not_delivered", message: "nope" }])) });
    const onError = vi.fn();
    const onDone = vi.fn();
    await sendLiveInput("agent-alpha", "hi", { onError, onDone }, { fetchFn: mockFetch as any, root: "../api" });
    expect(onDone).not.toHaveBeenCalled();
    expect(onError).toHaveBeenCalledWith("nope", { code: "not_delivered", terminal: true });
  });

  it("approval_required → onApproval（按钮 + 问题）", async () => {
    const mockFetch = vi.fn().mockResolvedValue({ ok: true, body: streamBody(sse([{ type: "approval_required", buttons: ["继续", "停止"], approval_question: "继续吗？" }, { type: "done", full_text: "ok" }])) });
    const onApproval = vi.fn();
    await sendLiveInput("agent-alpha", "hi", { onApproval }, { fetchFn: mockFetch as any, root: "../api" });
    expect(onApproval).toHaveBeenCalledWith(["继续", "停止"], "继续吗？", undefined);
  });

  it("409 去重 → onAlreadySent（带回执），不是错误", async () => {
    const mockFetch = vi.fn().mockResolvedValue({
      ok: false, status: 409,
      json: async () => ({ detail: "duplicate client_msg_id", outcome: { dom_msg_id: "d5", seq: 3 } }),
    });
    const onAlreadySent = vi.fn();
    const onError = vi.fn();
    await sendLiveInput("agent-alpha", "hi", { client_msg_id: "c9", onAlreadySent, onError }, { fetchFn: mockFetch as any, root: "../api" });
    expect(onError).not.toHaveBeenCalled();
    expect(onAlreadySent).toHaveBeenCalledWith({ dom_msg_id: "d5", seq: 3, client_msg_id: "c9" });
  });

  it("HTTP 500 → onError terminal:true", async () => {
    const mockFetch = vi.fn().mockResolvedValue({ ok: false, status: 500, json: async () => ({}) });
    const onError = vi.fn();
    await sendLiveInput("agent-alpha", "hi", { onError }, { fetchFn: mockFetch as any, root: "../api" });
    expect(onError).toHaveBeenCalledWith("Server responded with 500", { code: "http_500", terminal: true });
  });

  it("流静默超看门狗 → onError stream stalled（terminal:false）", async () => {
    const body = { getReader: () => ({ read: () => new Promise(() => {}) }) };
    const mockFetch = vi.fn().mockResolvedValue({ ok: true, body });
    const onError = vi.fn();
    const onUnknown = vi.fn();
    await sendLiveInput("agent-alpha", "hi", { onError, onUnknown }, { fetchFn: mockFetch as any, root: "../api", watchdogMs: 30 });
    expect(onError).toHaveBeenCalledWith("stream stalled", { code: "stream_stalled", terminal: false });
    expect(onUnknown).not.toHaveBeenCalled();
  });

  it("建连超时 → onError connect_timeout（terminal:false）", async () => {
    const mockFetch = vi.fn().mockImplementation((_url: string, init?: { signal?: AbortSignal }) => new Promise((_resolve, reject) => {
      const sig = init?.signal;
      if (!sig) return;
      if (sig.aborted) reject(Object.assign(new Error("aborted"), { name: "AbortError" }));
      else sig.addEventListener("abort", () => reject(Object.assign(new Error("aborted"), { name: "AbortError" })));
    }));
    const onError = vi.fn();
    await sendLiveInput("agent-alpha", "hi", { onError }, { fetchFn: mockFetch as any, root: "../api", connectTimeoutMs: 30 });
    expect(onError).toHaveBeenCalledWith("connect timeout", { code: "connect_timeout", terminal: false });
  });

  it("POST 带 trace_id（body + X-Trace-Id 头一致，tr_ + 16 hex）", async () => {
    const mockFetch = vi.fn().mockResolvedValue({ ok: true, body: streamBody(sse([{ type: "done", full_text: "ok" }])) });
    await sendLiveInput("agent-alpha", "hi", {}, { fetchFn: mockFetch as any, root: "../api" });
    const init = mockFetch.mock.calls[0]![1] as { body: string; headers: Record<string, string> };
    const payload = JSON.parse(init.body) as { trace_id: string };
    expect(payload.trace_id).toMatch(/^tr_[0-9a-f]{16}$/);
    expect(init.headers["X-Trace-Id"]).toBe(payload.trace_id);
  });
});

describe("v2 getTurnState / resolveUnknownTurn（§2.3.2 / §2.3.3）", () => {
  const turn = (state: string, extra: Record<string, unknown> = {}) => ({
    client_msg_id: "c1", machine_id: "agent-alpha", state, text: "回复正文", ...extra,
  });
  const routeFetch = (chat: unknown, history: unknown) => vi.fn().mockImplementation((url: string) => {
    if (url.includes("/chat/")) {
      return Promise.resolve(chat instanceof Response ? chat : { ok: true, json: async () => chat });
    }
    return Promise.resolve(history instanceof Response ? history : { ok: true, json: async () => history });
  });
  const resp = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

  it("turn-state done → outcome done，不再拉历史", async () => {
    const mockFetch = routeFetch(turn("done"), { messages: [] });
    const r = await resolveUnknownTurn("agent-alpha", "c1", { fetchFn: mockFetch as any, root: "../api" });
    expect(r.outcome).toBe("done");
    expect(r.turn?.text).toBe("回复正文");
    expect(mockFetch).toHaveBeenCalledTimes(1);
  });

  it("turn-state error → outcome failed，带 code", async () => {
    const mockFetch = routeFetch(turn("error", { error: { code: "turn_vanished", message: "gone" } }), { messages: [] });
    const r = await resolveUnknownTurn("agent-alpha", "c1", { fetchFn: mockFetch as any, root: "../api" });
    expect(r.outcome).toBe("failed");
    expect(r.turn?.error?.code).toBe("turn_vanished");
  });

  it("turn-state streaming → outcome active", async () => {
    const mockFetch = routeFetch(turn("streaming"), { messages: [] });
    const r = await resolveUnknownTurn("agent-alpha", "c1", { fetchFn: mockFetch as any, root: "../api" });
    expect(r.outcome).toBe("active");
  });

  it("turn-state 404 → 历史回填：用户消息 + 回复都在 → done-by-backfill", async () => {
    const mockFetch = routeFetch(resp(404, { detail: "unknown client_msg_id" }), {
      messages: [
        { id: "u1", role: "user", text: "hi", client_msg_id: "c1" },
        { id: "a1", role: "assistant", text: "回复来了" },
      ],
      changed: true,
    });
    const r = await resolveUnknownTurn("agent-alpha", "c1", { fetchFn: mockFetch as any, root: "../api" });
    expect(r.outcome).toBe("done");
    expect(r.userConfirmed).toBe(true);
    expect(r.replySeen).toBe(true);
    expect(r.history).toHaveLength(2);
  });

  it("turn-state 404 → 历史只有用户消息 → unknown 但 userConfirmed", async () => {
    const mockFetch = routeFetch(resp(404, { detail: "unknown" }), {
      messages: [{ id: "u1", role: "user", text: "hi", client_msg_id: "c1" }],
      changed: true,
    });
    const r = await resolveUnknownTurn("agent-alpha", "c1", { fetchFn: mockFetch as any, root: "../api" });
    expect(r.outcome).toBe("unknown");
    expect(r.userConfirmed).toBe(true);
    expect(r.replySeen).toBe(false);
  });

  it("turn-state 404 → 历史里没有这条 → unknown 且未确认", async () => {
    const mockFetch = routeFetch(resp(404, { detail: "unknown" }), { messages: [{ id: "u0", role: "user", text: "别人的" }], changed: true });
    const r = await resolveUnknownTurn("agent-alpha", "c1", { fetchFn: mockFetch as any, root: "../api" });
    expect(r.outcome).toBe("unknown");
    expect(r.userConfirmed).toBeUndefined();
  });

  it("turn-state 5xx 重试 3 次（退避可注入），之后进历史", async () => {
    // 注意：这里用 plain mock 而不用 Response——Response body 只能消费一次，3 次重试会互相干扰
    const mockFetch = vi.fn().mockImplementation((url: string) => {
      if (String(url).includes("/chat/")) return Promise.resolve({ ok: false, status: 500, json: async () => ({ detail: "boom" }) });
      return Promise.resolve({ ok: true, json: async () => ({ messages: [], changed: true }) });
    });
    const sleep = vi.fn().mockResolvedValue(undefined);
    const r = await resolveUnknownTurn("agent-alpha", "c1", { fetchFn: mockFetch as any, root: "../api", delaysMs: [5, 9], sleep });
    expect(r.outcome).toBe("unknown");
    expect(mockFetch.mock.calls.filter(([u]) => String(u).includes("/chat/"))).toHaveLength(3);
    expect(sleep).toHaveBeenCalledTimes(2);
    expect(sleep).toHaveBeenNthCalledWith(1, 5);
    expect(sleep).toHaveBeenNthCalledWith(2, 9);
  });

  it("getTurnState：404 / 500 / 超时都返回 ok:false", async () => {
    const f404 = vi.fn().mockResolvedValue(resp(404, { detail: "unknown client_msg_id" }));
    const r404 = await getTurnState("agent-alpha", "c1", { fetchFn: f404 as any, root: "../api" });
    expect(r404).toEqual({ ok: false, status: 404, error: "unknown client_msg_id" });
    const f500 = vi.fn().mockResolvedValue(resp(500, { detail: "boom" }));
    const r500 = await getTurnState("agent-alpha", "c1", { fetchFn: f500 as any, root: "../api" });
    expect(r500.ok).toBe(false);
    if (!r500.ok) expect(r500.status).toBe(500);
  });
});

describe("v2 mergeLiveMessages（seq + provisional §2.3.4）", () => {
  const u = (id: string, text: string, extra: Partial<LiveMessage> = {}): LiveMessage => ({ id, role: "user", text, ...extra });
  const a = (id: string, text: string, extra: Partial<LiveMessage> = {}): LiveMessage => ({ id, role: "assistant", text, ...extra });

  it("delta：按 seq 追加并排序（乱序到达也能排正）", () => {
    const prev = [u("m1", "一", { seq: 1 }), a("m2", "二", { seq: 2 })];
    const out = mergeLiveMessages(prev, [u("m5", "五", { seq: 5 }), a("m4", "四", { seq: 4 })], 1000, { delta: true });
    expect(out.map((m) => m.seq)).toEqual([1, 2, 4, 5]);
  });

  it("delta：同 seq 去重（只留后到的）", () => {
    const prev = [u("m1", "一", { seq: 1 })];
    const out = mergeLiveMessages(prev, [a("x", "旧", { seq: 3 }), a("y", "新", { seq: 3 })], 1000, { delta: true });
    expect(out.filter((m) => m.seq === 3).map((m) => m.id)).toEqual(["y"]);
  });

  it("delta：同 seq 更新正文（增长），不重复", () => {
    const prev = [a("m1", "旧", { seq: 1 })];
    const out = mergeLiveMessages(prev, [a("m1", "新正文", { seq: 1 })], 1000, { delta: true });
    expect(out).toHaveLength(1);
    expect(out[0]?.text).toBe("新正文");
  });

  it("delta：provisional 按 cid 替换乐观 assistant 占位，并标用户消息 sent", () => {
    const prev = [
      u("live-u-1", "hi", { client_msg_id: "c1", sent_at: 1, send_state: "sending" }),
      a("live-a-1", "", { client_msg_id: "c1" }),
    ];
    const out = mergeLiveMessages(prev, [a("prov-c1", "正在写", { provisional: true, seq: null, client_msg_id: "c1" })], 1000, { delta: true });
    expect(out.some((m) => m.id === "live-a-1")).toBe(false);
    expect(out.some((m) => m.id === "prov-c1")).toBe(true);
    expect(out.find((m) => m.id === "live-u-1")?.send_state).toBe("sent");
  });

  it("delta：正式回复到达后，旧 provisional 与乐观占位都让位", () => {
    const prev = [
      u("live-u-1", "hi", { client_msg_id: "c1", sent_at: 1 }),
      a("prov-c1", "正在写", { provisional: true, seq: null, client_msg_id: "c1" }),
    ];
    const out = mergeLiveMessages(prev, [a("a9", "完成", { seq: 9 })], 1000, { delta: true });
    expect(out.some((m) => m.id === "prov-c1")).toBe(false);
    expect(out.map((m) => m.id)).toContain("a9");
  });

  it("delta：正式用户消息按 cid 确认乐观气泡", () => {
    const prev = [u("live-u-1", "hi", { client_msg_id: "c1", sent_at: 1 })];
    const out = mergeLiveMessages(prev, [u("d1", "hi", { seq: 3, client_msg_id: "c1" })], 1000, { delta: true });
    expect(out.map((m) => m.id)).toEqual(["d1"]);
  });

  it("全量：provisional 替换乐观占位，用户气泡标 sent", () => {
    const prev = [
      u("live-u-1", "hi", { client_msg_id: "c1", sent_at: 1, send_state: "sending" }),
      a("live-a-1", "", { client_msg_id: "c1" }),
    ];
    const out = mergeLiveMessages(prev, [a("prov-c1", "正在写", { provisional: true, seq: null, client_msg_id: "c1" })], 1000);
    expect(out.some((m) => m.id === "live-a-1")).toBe(false);
    expect(out.some((m) => m.id === "prov-c1")).toBe(true);
    expect(out.find((m) => m.id === "live-u-1")?.send_state).toBe("sent");
  });

  it("全量：同 seq 去重", () => {
    const prev = [u("p0", "旧", { seq: 1 })];
    const out = mergeLiveMessages(prev, [a("x", "一", { seq: 5 }), a("y", "二", { seq: 5 })], 1000);
    expect(out.filter((m) => m.seq === 5)).toHaveLength(1);
  });
});

describe("mergeLiveMessages 终结标记透传（D2，E2E 1117-050244）", () => {
  const u = (id: string, text: string, extra: Partial<LiveMessage> = {}): LiveMessage => ({ id, role: "user", text, ...extra });
  const a = (id: string, text: string, extra: Partial<LiveMessage> = {}): LiveMessage => ({ id, role: "assistant", text, ...extra });

  it("全量：打断占位被正式回复替换后，已打断标记落在正式回复上", () => {
    const prev = [
      u("m1", "旧", {}),
      u("live-u-1", "写篇短文", { client_msg_id: "c1", send_state: "sent" }),
      a("live-a-1", "部分正文", { client_msg_id: "c1", interrupted: true }),
    ];
    const incoming = [
      u("m1", "旧", {}),
      u("dom-u-1", "写篇短文", { client_msg_id: "c1" }),
      a("dom-a-1", "完整正文", {}),
    ];
    const out = mergeLiveMessages(prev, incoming, 1000);
    expect(out.some((m) => m.id === "live-a-1")).toBe(false);
    const reply = out.find((m) => m.id === "dom-a-1");
    expect(reply?.text).toBe("完整正文");
    expect(reply?.interrupted).toBe(true);
  });

  it("全量：同 id 再次轮询回来，标记不丢失", () => {
    const prev = [a("m5", "部分", { interrupted: true })];
    const out = mergeLiveMessages(prev, [a("m5", "部分", {})], 1000);
    expect(out).toHaveLength(1);
    expect(out[0]?.interrupted).toBe(true);
  });

  it("全量：truncated 同理（done 后 +800ms 重载不洗掉截断警告）", () => {
    const prev = [
      u("live-u-1", "hi", { client_msg_id: "c1", send_state: "sent" }),
      a("live-a-1", "长回复", { client_msg_id: "c1", truncated: true }),
    ];
    const incoming = [
      u("dom-u-1", "hi", { client_msg_id: "c1" }),
      a("dom-a-1", "长回复", {}),
    ];
    const out = mergeLiveMessages(prev, incoming, 1000);
    expect(out.find((m) => m.id === "dom-a-1")?.truncated).toBe(true);
  });

  it("全量：不串轮次——只有被打断的那个轮次带标记", () => {
    const prev = [
      u("u1", "一", { client_msg_id: "c1" }),
      a("a1", "回复一", { client_msg_id: "c1" }),
      u("live-u-2", "二", { client_msg_id: "c2", send_state: "sent" }),
      a("live-a-2", "部分二", { client_msg_id: "c2", interrupted: true }),
    ];
    const incoming = [
      u("u1", "一", { client_msg_id: "c1" }),
      a("a1", "回复一", { client_msg_id: "c1" }),
      u("dom-u-2", "二", { client_msg_id: "c2" }),
      a("dom-a-2", "回复二", {}),
    ];
    const out = mergeLiveMessages(prev, incoming, 1000);
    expect(out.find((m) => m.id === "dom-a-2")?.interrupted).toBe(true);
    expect(out.find((m) => m.id === "a1")?.interrupted).toBeFalsy();
  });

  it("增量：同 seq 更新正文，不洗掉已打断标记", () => {
    const prev = [a("m1", "部分", { seq: 1, interrupted: true })];
    const out = mergeLiveMessages(prev, [a("m1", "更长", { seq: 1 })], 1000, { delta: true });
    expect(out).toHaveLength(1);
    expect(out[0]?.text).toBe("更长");
    expect(out[0]?.interrupted).toBe(true);
  });

  it("增量：正式回复到达、占位让位后，标记落在正式回复上", () => {
    const prev = [
      u("live-u-1", "hi", { client_msg_id: "c1", send_state: "sending", sent_at: 1 }),
      a("live-a-1", "部分", { client_msg_id: "c1", interrupted: true }),
    ];
    const out = mergeLiveMessages(prev, [a("a9", "完整", { seq: 9 })], 1000, { delta: true });
    expect(out.some((m) => m.id === "live-a-1")).toBe(false);
    expect(out.find((m) => m.id === "a9")?.interrupted).toBe(true);
  });
});

describe("v2 轮询健康（§2.7.2）", () => {
  it("pollHealth：0–1 健康，2–4 不稳定，5+ 已断开", () => {
    expect(pollHealth(0)).toBe("healthy");
    expect(pollHealth(1)).toBe("healthy");
    expect(pollHealth(2)).toBe("degraded");
    expect(pollHealth(4)).toBe("degraded");
    expect(pollHealth(5)).toBe("down");
    expect(pollHealth(99)).toBe("down");
  });
  it("pollBackoffMs：2s → 4s → 8s → 最大 15s", () => {
    expect(pollBackoffMs(0)).toBe(0);
    expect(pollBackoffMs(1)).toBe(2000);
    expect(pollBackoffMs(2)).toBe(4000);
    expect(pollBackoffMs(3)).toBe(8000);
    expect(pollBackoffMs(4)).toBe(15000);
    expect(pollBackoffMs(10)).toBe(15000);
  });
});

describe("修复轮：占位保留（P1-1）/ 失败态不被文本认领（hark 发送失败）", () => {
  const u = (id: string, text: string, extra: Partial<LiveMessage> = {}): LiveMessage => ({ id, role: "user", text, ...extra });
  const a = (id: string, text: string, extra: Partial<LiveMessage> = {}): LiveMessage => ({ id, role: "assistant", text, ...extra });

  it("全量：生成中时，空占位不被规则③丢弃（P1-1）", () => {
    // 用户已被某次轮询确认（正式消息，无 live-u- 在途），正式回复还没来，占位为空。
    const prev = [
      u("u-1", "问", {}),
      u("u-2", "打断测试", { client_msg_id: "c1" }),
      a("live-a-1", "", { client_msg_id: "c1" }),
    ];
    const incoming = [u("u-1", "问", {}), u("u-2", "打断测试", { client_msg_id: "c1" })];
    const out = mergeLiveMessages(prev, incoming, 1000, { generating: true });
    expect(out.some((m) => m.id === "live-a-1")).toBe(true);
  });

  it("全量：不在生成中时，空占位仍按规则③丢弃（不删规则本身）", () => {
    const prev = [
      u("u-1", "问", {}),
      u("u-2", "打断测试", { client_msg_id: "c1" }),
      a("live-a-1", "", { client_msg_id: "c1" }),
    ];
    const incoming = [u("u-1", "问", {}), u("u-2", "打断测试", { client_msg_id: "c1" })];
    const out = mergeLiveMessages(prev, incoming, 1000, { generating: false });
    expect(out.some((m) => m.id === "live-a-1")).toBe(false);
  });

  it("全量：generating 未传（旧 daemon 不带该字段）时，规则③行为不变", () => {
    const prev = [
      u("u-1", "问", {}),
      u("u-2", "打断测试", { client_msg_id: "c1" }),
      a("live-a-1", "", { client_msg_id: "c1" }),
    ];
    const incoming = [u("u-1", "问", {}), u("u-2", "打断测试", { client_msg_id: "c1" })];
    const out = mergeLiveMessages(prev, incoming, 1000);
    expect(out.some((m) => m.id === "live-a-1")).toBe(false);
  });

  it("全量：send_state=failed 的乐观用户消息不被同文旧消息认领", () => {
    // hark 发送失败复现：网关 502 后面板标失败，但下一次轮询带回一条同文旧消息
    // （无 cid、prev 里没见过），旧代码用文本匹配把它“确认”掉，失败气泡静默消失。
    const prev = [
      u("u-1", "问", {}),
      a("a-1", "答", {}),
      u("live-u-1", "你好世界", { client_msg_id: "c1", send_state: "failed", send_error: "not_delivered", sent_at: 999 }),
    ];
    const incoming = [u("u-1", "问", {}), a("a-1", "答", {}), u("u-9", "你好世界", {})];
    const out = mergeLiveMessages(prev, incoming, 1000);
    const failed = out.find((m) => m.id === "live-u-1");
    expect(failed?.send_state).toBe("failed");
    // 旧消息本身仍在列表里（只是不认领失败气泡）
    expect(out.find((m) => m.id === "u-9")).toBeTruthy();
  });

  it("全量：sending 的乐观用户消息仍可被同文消息确认（正向路径不受影响）", () => {
    const prev = [u("live-u-1", "你好世界", { client_msg_id: "c1", send_state: "sending", sent_at: 999 })];
    const incoming = [u("u-9", "你好世界", {})];
    const out = mergeLiveMessages(prev, incoming, 1000);
    expect(out.some((m) => m.id === "live-u-1")).toBe(false);
    expect(out.find((m) => m.id === "u-9")).toBeTruthy();
  });

  it("全量：failed 的乐观用户消息仍可被 cid 匹配确认（回执优先于终结态）", () => {
    // 502 可能是误报（daemon 实际收到了）：history 里的 cid 是送达铁证，可以确认。
    const prev = [u("live-u-1", "你好世界", { client_msg_id: "c1", send_state: "failed", sent_at: 999 })];
    const incoming = [u("dom-u-1", "你好世界", { client_msg_id: "c1" })];
    const out = mergeLiveMessages(prev, incoming, 1000);
    expect(out.some((m) => m.id === "live-u-1")).toBe(false);
    expect(out.find((m) => m.id === "dom-u-1")).toBeTruthy();
  });
});

describe("修复轮：挂起 interrupted 标志（P0-1）", () => {
  const u = (id: string, text: string, extra: Partial<LiveMessage> = {}): LiveMessage => ({ id, role: "user", text, ...extra });
  const a = (id: string, text: string, extra: Partial<LiveMessage> = {}): LiveMessage => ({ id, role: "assistant", text, ...extra });
  const pend = (at: number, partial = "半句话"): PendingInterrupted => ({ clientMsgId: "c1", partial, at });

  it("findTurnAssistantIndex：按用户 cid 找其后第一条 assistant", () => {
    const msgs = [u("u-1", "旧", {}), a("a-1", "旧答", {}), u("u-2", "新", { client_msg_id: "c1" }), a("a-2", "新答", {})];
    expect(findTurnAssistantIndex(msgs, "c1")).toBe(3);
  });

  it("findTurnAssistantIndex：用户无 cid 时按 id 找（乐观消息的 id 即 cid）", () => {
    const msgs = [u("live-u-1", "新", {}), a("live-a-1", "", { client_msg_id: "live-u-1" })];
    expect(findTurnAssistantIndex(msgs, "live-u-1")).toBe(1);
  });

  it("findTurnAssistantIndex：截断于下一条用户消息，不串轮次", () => {
    const msgs = [u("u-2", "新", { client_msg_id: "c1" }), u("u-3", "更晚", { client_msg_id: "c2" }), a("a-3", "晚答", {})];
    expect(findTurnAssistantIndex(msgs, "c1")).toBe(-1);
  });

  it("findTurnAssistantIndex：用户之后没有 assistant 时返回 -1（ai=-1 状态）", () => {
    const msgs = [u("u-1", "旧", {}), a("a-1", "旧答", {}), u("u-2", "新", { client_msg_id: "c1" })];
    expect(findTurnAssistantIndex(msgs, "c1")).toBe(-1);
    expect(findTurnAssistantIndex(msgs, "不存在")).toBe(-1);
  });

  it("applyPendingInterrupted：目标出现时补标 interrupted，正文只延长不缩短", () => {
    const msgs = [u("u-2", "新", { client_msg_id: "c1" }), a("a-2", "正式回复正文正式回复正文", {})];
    const { msgs: out, done } = applyPendingInterrupted(msgs, pend(1000), 2000);
    expect(done).toBe(true);
    expect(out[1]?.interrupted).toBe(true);
    expect(out[1]?.text).toBe("正式回复正文正式回复正文");
  });

  it("applyPendingInterrupted：partial 更长时正文取 partial（只延长）", () => {
    const msgs = [u("u-2", "新", { client_msg_id: "c1" }), a("a-2", "短", {})];
    const { msgs: out, done } = applyPendingInterrupted(msgs, pend(1000, "半句话半句话半句话"), 2000);
    expect(done).toBe(true);
    expect(out[1]?.text).toBe("半句话半句话半句话");
  });

  it("applyPendingInterrupted：目标未出现时不标记、保留（done=false）", () => {
    const msgs = [u("u-2", "新", { client_msg_id: "c1" })];
    const { msgs: out, done } = applyPendingInterrupted(msgs, pend(1000), 2000);
    expect(done).toBe(false);
    expect(out).toBe(msgs);
  });

  it("applyPendingInterrupted：超过 30 秒 TTL 时丢弃、不标记（done=true）", () => {
    const msgs = [u("u-2", "新", { client_msg_id: "c1" }), a("a-2", "迟到的回复", {})];
    const { msgs: out, done } = applyPendingInterrupted(msgs, pend(1000), 1000 + PENDING_INTERRUPTED_TTL_MS + 1);
    expect(done).toBe(true);
    expect(out[1]?.interrupted).toBeFalsy();
  });

  it("applyPendingInterrupted：目标已被别的路径标过时直接终结（幂等）", () => {
    const msgs = [u("u-2", "新", { client_msg_id: "c1" }), a("a-2", "正式", { interrupted: true })];
    const { msgs: out, done } = applyPendingInterrupted(msgs, pend(1000), 2000);
    expect(done).toBe(true);
    expect(out).toBe(msgs);
  });

  it("applyPendingInterrupted：pending 为空时不做事（done=false）", () => {
    const msgs = [u("u-2", "新", { client_msg_id: "c1" })];
    const { msgs: out, done } = applyPendingInterrupted(msgs, null, 2000);
    expect(done).toBe(false);
    expect(out).toBe(msgs);
  });
});

describe("handleUnknown：挂起 unknown 标志（注入门禁）", () => {
  const u = (id: string, text: string, extra: Partial<LiveMessage> = {}): LiveMessage => ({ id, role: "user", text, ...extra });
  const a = (id: string, text: string, extra: Partial<LiveMessage> = {}): LiveMessage => ({ id, role: "assistant", text, ...extra });
  const pend = (at: number): PendingUnknown => ({ clientMsgId: "c1", at });

  it("findTurnUserIndex：正式消息按 client_msg_id 找", () => {
    const msgs = [u("u-1", "旧", {}), u("u-2", "新", { client_msg_id: "c1" })];
    expect(findTurnUserIndex(msgs, "c1")).toBe(1);
  });

  it("findTurnUserIndex：乐观消息按 id 找（id 即 cid）", () => {
    const msgs = [u("live-u-1", "新", {})];
    expect(findTurnUserIndex(msgs, "live-u-1")).toBe(0);
  });

  it("findTurnUserIndex：找不到时返回 -1", () => {
    const msgs = [u("u-1", "旧", { client_msg_id: "c0" })];
    expect(findTurnUserIndex(msgs, "c1")).toBe(-1);
  });

  it("findTurnUserIndex：assistant 同 cid 不匹配（role 门控）", () => {
    // 乐观 assistant 占位也带本轮 cid（client_msg_id），不能误认成用户消息。
    const msgs = [a("live-a-1", "", { client_msg_id: "c1" })];
    expect(findTurnUserIndex(msgs, "c1")).toBe(-1);
  });

  it("applyPendingUnknown：目标出现时补标 unknown，正文不动", () => {
    const msgs = [u("u-2", "断流测试", { client_msg_id: "c1" })];
    const { msgs: out, done } = applyPendingUnknown(msgs, pend(1000), 2000);
    expect(done).toBe(false);
    expect(out[0]?.send_state).toBe("unknown");
    expect(out[0]?.unknown_exhausted).toBe(false);
    expect(out[0]?.text).toBe("断流测试");
  });

  it("applyPendingUnknown：目标 sending 时补标", () => {
    const msgs = [u("live-u-1", "断流测试", { send_state: "sending" })];
    const { msgs: out, done } = applyPendingUnknown(msgs, { clientMsgId: "live-u-1", at: 1000 }, 2000);
    expect(done).toBe(false);
    expect(out[0]?.send_state).toBe("unknown");
  });

  it("applyPendingUnknown：目标未出现时不标记、保留（done=false）", () => {
    const msgs = [u("u-1", "旧", {})];
    const { msgs: out, done } = applyPendingUnknown(msgs, pend(1000), 2000);
    expect(done).toBe(false);
    expect(out).toBe(msgs);
  });

  it("applyPendingUnknown：超过 30 秒 TTL 时丢弃、不标记（done=true）", () => {
    const msgs = [u("u-2", "迟到的消息", { client_msg_id: "c1" })];
    const { msgs: out, done } = applyPendingUnknown(msgs, pend(1000), 1000 + PENDING_UNKNOWN_TTL_MS + 1);
    expect(done).toBe(true);
    expect(out[0]?.send_state).toBeUndefined();
  });

  it("applyPendingUnknown：目标已是 sent 时不覆盖、终结", () => {
    const msgs = [u("u-2", "新", { client_msg_id: "c1", send_state: "sent" })];
    const { msgs: out, done } = applyPendingUnknown(msgs, pend(1000), 2000);
    expect(done).toBe(true);
    expect(out).toBe(msgs);
  });

  it("applyPendingUnknown：目标已是 failed 时不覆盖、终结", () => {
    const msgs = [u("u-2", "新", { client_msg_id: "c1", send_state: "failed" })];
    const { msgs: out, done } = applyPendingUnknown(msgs, pend(1000), 2000);
    expect(done).toBe(true);
    expect(out).toBe(msgs);
  });

  it("applyPendingUnknown：目标已是 unknown 且已穷尽时不再重复写、终结", () => {
    const msgs = [u("u-2", "新", { client_msg_id: "c1", send_state: "unknown", unknown_exhausted: true })];
    const { msgs: out, done } = applyPendingUnknown(msgs, pend(1000), 2000);
    expect(done).toBe(true);
    expect(out).toBe(msgs);
    expect(out[0]?.unknown_exhausted).toBe(true);
  });

  it("applyPendingUnknown：目标已是 unknown（未穷尽）时不动、但 ref 继续留着", () => {
    // send_state 没有 carry 机制：若这里终结，下一轮合并洗掉标志后无人补标
    // （组件测试曾因此失败：备注闪一下就消失）。
    const msgs = [u("u-2", "新", { client_msg_id: "c1", send_state: "unknown", unknown_exhausted: false })];
    const { msgs: out, done } = applyPendingUnknown(msgs, pend(1000), 2000);
    expect(done).toBe(false);
    expect(out).toBe(msgs);
  });

  it("applyPendingUnknown：补标后 ref 不终结，下一轮合并洗掉后仍能再补标", () => {
    const p = pend(1000);
    const msgs = [u("u-2", "断流测试", { client_msg_id: "c1" })];
    const first = applyPendingUnknown(msgs, p, 2000);
    expect(first.done).toBe(false);
    expect(first.msgs[0]?.send_state).toBe("unknown");
    // 下一轮合并：正式消息不带 send_state，把标志洗掉
    const washed = [u("u-2", "断流测试", { client_msg_id: "c1" })];
    const second = applyPendingUnknown(washed, p, 3000);
    expect(second.done).toBe(false);
    expect(second.msgs[0]?.send_state).toBe("unknown");
  });

  it("applyPendingUnknown：pending 为空时不做事（done=false）", () => {
    const msgs = [u("u-2", "新", { client_msg_id: "c1" })];
    const { msgs: out, done } = applyPendingUnknown(msgs, null, 2000);
    expect(done).toBe(false);
    expect(out).toBe(msgs);
  });
});

describe("双渲染修复：liveMsgsCache 新鲜度（TTL）", () => {
  it("30 秒内写入的快照是新鲜的", () => {
    const mid = "ttl-fresh";
    setLiveMsgsCache(mid, [{ id: "a", role: "assistant" as const, text: "hi" }], 1_000);
    expect(getFreshLiveMsgs(mid, 1_000 + LIVE_CACHE_TTL_MS)).toHaveLength(1);
  });

  it("超过 30 秒的快照过期，不直接渲染", () => {
    const mid = "ttl-stale";
    setLiveMsgsCache(mid, [{ id: "a", role: "assistant" as const, text: "hi" }], 1_000);
    expect(getFreshLiveMsgs(mid, 1_000 + LIVE_CACHE_TTL_MS + 1)).toBeUndefined();
  });

  it("无缓存时返回 undefined（首开显示骨架）", () => {
    expect(getFreshLiveMsgs("ttl-never-seen")).toBeUndefined();
  });

  it("touch 刷新写入时刻（changed:false 的轮询确认新鲜）", () => {
    const mid = "ttl-touch";
    setLiveMsgsCache(mid, [{ id: "a", role: "assistant" as const, text: "hi" }], 1_000);
    touchLiveMsgsCache(mid, 1_000 + LIVE_CACHE_TTL_MS - 1_000);
    expect(getFreshLiveMsgs(mid, 1_000 + LIVE_CACHE_TTL_MS + 5_000)).toHaveLength(1);
  });

  it("touch 不存在的机器不建缓存", () => {
    touchLiveMsgsCache("ttl-no-such");
    expect(liveMsgsCache.has("ttl-no-such")).toBe(false);
  });
});

describe("双渲染修复：mergeLiveMessages 增量 diff", () => {
  const m = (id: string, text: string, extra: Partial<LiveMessage> = {}): LiveMessage =>
    ({ id, role: "assistant", text, ...extra });

  it("未变消息复用 prev 对象（对象身份不变，React 不重渲染该行）", () => {
    const prev = [m("a", "一"), m("b", "二")];
    const incoming = [m("a", "一"), m("b", "二")];
    const out = mergeLiveMessages(prev, incoming, 1000);
    expect(out[0]).toBe(prev[0]);
    expect(out[1]).toBe(prev[1]);
  });

  it("新消息追加，旧消息对象身份不变（追加呈现而非整列重建）", () => {
    const prev = [m("a", "一")];
    const incoming = [m("a", "一"), m("b", "二")];
    const out = mergeLiveMessages(prev, incoming, 1000);
    expect(out.map((x) => x.id)).toEqual(["a", "b"]);
    expect(out[0]).toBe(prev[0]);
    expect(out[1]).toBe(incoming[1]);
  });

  it("滑出尾窗的旧消息仍被丢弃", () => {
    const prev = [m("a", "一"), m("b", "二")];
    const out = mergeLiveMessages(prev, [m("b", "二"), m("c", "三")], 1000);
    expect(out.map((x) => x.id)).toEqual(["b", "c"]);
  });

  it("内容变化的消息用新对象", () => {
    const prev = [m("a", "一")];
    const out = mergeLiveMessages(prev, [m("a", "一改")], 1000);
    expect(out[0]).not.toBe(prev[0]);
    expect(out[0]!.text).toBe("一改");
  });

  it("未变消息的客户端字段自然保留（send_state 不再被合并洗掉）", () => {
    const prev = [{ id: "u1", role: "user" as const, text: "问", send_state: "unknown" as const, unknown_exhausted: true }];
    const out = mergeLiveMessages(prev, [{ id: "u1", role: "user" as const, text: "问" }], 1000);
    expect(out[0]).toBe(prev[0]);
    expect(out[0]!.send_state).toBe("unknown");
    expect(out[0]!.unknown_exhausted).toBe(true);
  });

  it("timestamp 变化不触发重建（daemon 可能每次重算）", () => {
    const prev = [m("a", "一", { timestamp: "2026-11-17T00:00:00Z" })];
    const out = mergeLiveMessages(prev, [m("a", "一", { timestamp: "2026-11-17T00:01:00Z" })], 1000);
    expect(out[0]).toBe(prev[0]);
  });

  it("incoming 空正文 assistant 仍被 prev 正文兜底", () => {
    const prev = [m("a", "有正文")];
    const out = mergeLiveMessages(prev, [m("a", "")], 1000);
    expect(out[0]!.text).toBe("有正文");
  });

  it("sameLiveContent：buttons 变化算变化，相同算相同", () => {
    expect(sameLiveContent(m("a", "一", { buttons: ["x"] }), m("a", "一", { buttons: ["x", "y"] }))).toBe(false);
    expect(sameLiveContent(m("a", "一", { buttons: ["x"] }), m("a", "一", { buttons: ["x"] }))).toBe(true);
  });
});

describe("双渲染修复：滚动锚点", () => {
  // jsdom 里 clientHeight 与 getBoundingClientRect 都是 0，逐元素 mock。
  const mockRect = (el: HTMLElement, top: number) => {
    vi.spyOn(el, "getBoundingClientRect").mockReturnValue({
      top, left: 0, bottom: top + 100, right: 0, width: 0, height: 100, x: 0, y: top, toJSON: () => ({}),
    } as DOMRect);
  };
  const setup = () => {
    const container = document.createElement("div");
    Object.defineProperty(container, "clientHeight", { value: 400 });
    mockRect(container, 100); // 视口 100..500
    const rows: HTMLElement[] = [];
    for (const [key, top] of [["r1", 150], ["r2", 300], ["r3", 480], ["r4", 600]] as const) {
      const row = document.createElement("div");
      row.setAttribute("data-row-key", key);
      mockRect(row, top);
      container.appendChild(row);
      rows.push(row);
    }
    return { container, rows };
  };

  it("pickScrollAnchor 取视口内最后一条可见行", () => {
    const { container } = setup();
    expect(pickScrollAnchor(container)).toEqual({ key: "r3", offset: 380 });
  });

  it("无可见行时返回 null", () => {
    const container = document.createElement("div");
    Object.defineProperty(container, "clientHeight", { value: 400 });
    mockRect(container, 100);
    expect(pickScrollAnchor(container)).toBeNull();
  });

  it("anchorScrollDelta 返回把锚点行放回原位的修正量", () => {
    const { container, rows } = setup();
    const anchor = pickScrollAnchor(container)!;
    // 顶部删掉一行后锚点行上移 50px
    mockRect(rows[2]!, 430);
    expect(anchorScrollDelta(container, anchor)).toBe(-50);
  });

  it("锚点行消失时返回 null（不做滚动调整）", () => {
    const { container, rows } = setup();
    const anchor = pickScrollAnchor(container)!;
    rows[2]!.remove();
    expect(anchorScrollDelta(container, anchor)).toBeNull();
  });

  it("锚点行位置未变时修正量为 0", () => {
    const { container } = setup();
    const anchor = pickScrollAnchor(container)!;
    expect(anchorScrollDelta(container, anchor)).toBe(0);
  });
});
