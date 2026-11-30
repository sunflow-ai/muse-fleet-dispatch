// 透传机器会话：ThreadView 接 live 通道（A3 重写时丢失，补回）。网页消息替换冻住的 DB 轮次；按钮走 /click；长会话进虚拟列表仍显示 live 尾部。
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { renderApp } from "@/test/render";
import { fx } from "@/test/data";
import { liveMsgsCache, liveMsgsCacheAt, liveVersionCache, liveSeqCache, setLiveMsgsCache } from "@/lib/livePipe";
import { useLive } from "@/store/live";
import { install, type FakeServer } from "@/test/server";

const ids = fx.ids as Record<string, string>;

function makePassthrough(srv: FakeServer, tid: string): string {
  const th = srv.thread[tid]!;
  const mid = th.turns[0]!.machine_id;
  const m = srv.machines.machines.find((x) => x.id === mid)!;
  (m as unknown as { passthrough: boolean }).passthrough = true;
  return mid;
}

function setup(messages: unknown[], generating = false) {
  const s = install();
  makePassthrough(s, ids.done as string);
  liveRoute(s, messages, generating);
  return renderApp("/t/" + ids.done, s);
}

function liveRoute(srv: FakeServer, messages: unknown[], generating = false) {
  srv.routes.unshift(["GET", /^\/api\/v1\/dispatch\/live\/([^/]+)\/history$/, () => ({ messages, version: "v1", changed: true, generating })]);
  srv.routes.unshift(["POST", /^\/api\/v1\/dispatch\/live\/([^/]+)\/click$/, () => ({ ok: true })]);
  srv.routes.unshift(["POST", /^\/api\/v1\/dispatch\/live\/([^/]+)\/interrupt$/, () => ({ ok: true })]);
}

beforeEach(() => {
  liveMsgsCache.clear(); liveMsgsCacheAt.clear(); liveVersionCache.clear(); liveSeqCache.clear();
  // useLive store 也是模块级单例：上一个测试留下的 version 会让未读同步的第一轮
  // 就带 since_version（P0-2 测试曾因此误认轮询归属），一并复位。
  useLive.setState({ state: {}, version: {}, seen: {} });
});

describe("透传会话接 live", () => {
  it("live 消息替换 DB 条目；头部显示全双工直通；按钮点击走 /click", async () => {
    const user = userEvent.setup();
    const { srv } = setup([
      { id: "u-1", role: "user", text: "你：网页里的问题" },
      { id: "a-1", role: "assistant", text: "助手：网页里的回答", buttons: ["继续生成"] },
    ]);
    expect(await screen.findByText("网页里的回答")).toBeInTheDocument();
    expect(screen.getByText("网页里的问题")).toBeInTheDocument();
    expect(screen.getByText("全双工直通")).toBeInTheDocument();
    expect(screen.queryByRole("separator")).toBeNull();
    await user.click(screen.getByRole("button", { name: "继续生成" }));
    await waitFor(() => expect(srv.posts(/\/live\/[^/]+\/click$/)).toHaveLength(1));
    expect(srv.posts(/\/live\/[^/]+\/click$/)[0]!.body).toMatchObject({ text: "继续生成" });
  });

  it("长会话（>50 行）进虚拟列表，live 尾部仍渲染、不再一次性渲染全部行", async () => {
    // jsdom 没有布局：给元素 800px 假尺寸，虚拟列表才算得出可见区（同 sessions/virtual.test）
    const rect = HTMLElement.prototype.getBoundingClientRect;
    HTMLElement.prototype.getBoundingClientRect = function () { return { x: 0, y: 0, top: 0, left: 0, right: 320, bottom: 800, width: 320, height: 800, toJSON() {} } as DOMRect; };
    Object.defineProperty(HTMLElement.prototype, "offsetHeight", { configurable: true, get: () => 800 });
    Object.defineProperty(HTMLElement.prototype, "offsetWidth", { configurable: true, get: () => 320 });
    Object.defineProperty(HTMLElement.prototype, "clientHeight", { configurable: true, get: () => 800 });
    Object.defineProperty(HTMLElement.prototype, "scrollHeight", { configurable: true, get(this: HTMLElement) { const b = this.querySelector<HTMLElement>("div.relative.w-full[style]"); return b ? parseInt(b.style.height, 10) || 800 : 800; } });
    // 假 ResizeObserver：observe 时回报一次尺寸（虚拟列表靠它测行高、确认可写滚动）
    const RO0 = (globalThis as unknown as { ResizeObserver: unknown }).ResizeObserver;
    (globalThis as unknown as { ResizeObserver: unknown }).ResizeObserver = class {
      constructor(private cb: (e: unknown[]) => void) {}
      observe(t: Element) { queueMicrotask(() => this.cb([{ target: t, contentRect: { width: 320, height: 160 }, borderBoxSize: [{ inlineSize: 320, blockSize: 160 }] }])); }
      unobserve() {} disconnect() {}
    };
    // jsdom 的 scrollTop / scrollTo 不落地：记下来（scroll 事件按浏览器那样异步派发），虚拟列表 scrollToEnd 才能把可见区移到末尾
    type S = HTMLElement & { __st?: number };
    const sto = Object.getOwnPropertyDescriptor(Element.prototype, "scrollTop");
    const sTo = Element.prototype.scrollTo;
    Object.defineProperty(HTMLElement.prototype, "scrollTop", { configurable: true, get(this: S) { return this.__st ?? 0; }, set(this: S, v: number) { this.__st = v; setTimeout(() => this.dispatchEvent(new Event("scroll")), 0); /* 浏览器的 scroll 事件是异步的 */ } });
    Element.prototype.scrollTo = function (this: S, a?: ScrollToOptions | number, b?: number) { const top = typeof a === "object" ? a.top : b; if (top != null) this.scrollTop = top; } as typeof Element.prototype.scrollTo;
    try {
    const many = Array.from({ length: 60 }, (_, i) => ({ id: `a-${i}`, role: i % 2 ? "assistant" : "user", text: `第${i}条` }));
    setup(many);
    const log = await screen.findByRole("log", { name: "会话消息" });
    await waitFor(() => expect(log.querySelector("div.relative.w-full[style]")).toBeTruthy());
    await waitFor(() => expect(within(log).getByText("第59条")).toBeInTheDocument());
    expect(within(log).queryByText("第0条")).toBeNull();
    } finally {
      HTMLElement.prototype.getBoundingClientRect = rect;
      delete (HTMLElement.prototype as { offsetHeight?: number }).offsetHeight;
      delete (HTMLElement.prototype as { offsetWidth?: number }).offsetWidth;
      delete (HTMLElement.prototype as { scrollTop?: number }).scrollTop;
      delete (HTMLElement.prototype as { clientHeight?: number }).clientHeight;
      delete (HTMLElement.prototype as { scrollHeight?: number }).scrollHeight;
      if (sto) Object.defineProperty(Element.prototype, "scrollTop", sto);
      Element.prototype.scrollTo = sTo;
      (globalThis as unknown as { ResizeObserver: unknown }).ResizeObserver = RO0;
    }
  });

  it("生成中：Composer 出现停止按钮，点了调 /interrupt", async () => {
    const user = userEvent.setup();
    const { srv } = setup([{ id: "u-1", role: "user", text: "问" }, { id: "a-1", role: "assistant", text: "正在写" }], true);
    const stop = await screen.findByRole("button", { name: "停止生成" });
    expect(screen.getByText("正在回复")).toBeInTheDocument();
    await user.click(stop);
    await waitFor(() => expect(srv.posts(/\/live\/[^/]+\/interrupt$/).length).toBeGreaterThan(0));
  });
});

describe("透传会话发文件", () => {
  it("非图片显示文件条；先上传拿 file id，再经 /live/input 的 attachments 发出", async () => {
    const { api } = await import("@/lib/api");
    const up = vi.spyOn(api, "uploadImage").mockResolvedValue({ id: "f_0123456789abcdef", name: "报告.pdf" });
    const user = userEvent.setup();
    const s = install();
    makePassthrough(s, ids.done as string);
    liveRoute(s, [{ id: "u-1", role: "user", text: "问" }, { id: "a-1", role: "assistant", text: "答" }]);
    s.routes.unshift(["POST", /^\/api\/v1\/dispatch\/live\/([^/]+)\/input$/, () => new Response('data: {"type":"done","full_text":"收到"}\n', { status: 200, headers: { "Content-Type": "text/event-stream" } })]);
    const { srv } = renderApp("/t/" + ids.done, s);
    await screen.findByText("答");
    const input = document.querySelector<HTMLInputElement>('input[type="file"]')!;
    expect(input.accept).toContain(".pdf");
    await user.upload(input, new File([new Uint8Array(2048)], "报告.pdf", { type: "application/pdf" }));
    const tray = screen.getByLabelText("待发送文件");
    expect(within(tray).getByText("报告.pdf")).toBeInTheDocument();
    expect(within(tray).getByText("2.0 KB")).toBeInTheDocument();
    expect(tray.querySelector("img")).toBeNull();
    await user.type(screen.getByRole("textbox", { name: /Enter 发送/ }), "看看这个");
    await user.click(screen.getByRole("button", { name: /发送/ }));
    await waitFor(() => expect(srv.posts(/\/live\/[^/]+\/input$/)).toHaveLength(1));
    expect(up).toHaveBeenCalledTimes(1);
    expect(srv.posts(/\/live\/[^/]+\/input$/)[0]!.body).toMatchObject({ text: "看看这个", attachments: ["f_0123456789abcdef"] });
    up.mockRestore();
  });

  it("上传失败：不发 /live/input，文字和文件退回输入框", async () => {
    const { api } = await import("@/lib/api");
    const up = vi.spyOn(api, "uploadImage").mockRejectedValue(new Error("不支持的文件类型"));
    const user = userEvent.setup();
    const { srv } = setup([{ id: "a-1", role: "assistant", text: "答" }]);
    await screen.findByText("答");
    const input = document.querySelector<HTMLInputElement>('input[type="file"]')!;
    await user.upload(input, new File(["# hi"], "notes.md", { type: "text/markdown" }));
    await user.type(screen.getByRole("textbox", { name: /Enter 发送/ }), "附件");
    await user.click(screen.getByRole("button", { name: /发送/ }));
    await waitFor(() => expect(up).toHaveBeenCalled());
    await waitFor(() => expect(within(screen.getByLabelText("待发送文件")).getByText("notes.md")).toBeInTheDocument());
    expect(screen.getByRole("textbox", { name: /Enter 发送/ })).toHaveValue("附件");
    expect(srv.posts(/\/live\/[^/]+\/input$/)).toHaveLength(0);
    up.mockRestore();
  });
});

describe("非透传会话发文件", () => {
  it("纯 PDF：配文 📎 文件，先发消息拿 turn_id，再用 uploadImage 挂附件", async () => {
    const { api } = await import("@/lib/api");
    const up = vi.spyOn(api, "uploadImage").mockResolvedValue({ id: "f_1111111111111111" });
    const user = userEvent.setup();
    const { srv } = renderApp("/t/" + ids.done);
    await screen.findByRole("log", { name: "会话消息" });
    const input = document.querySelector<HTMLInputElement>('input[type="file"]')!;
    await user.upload(input, new File([new Uint8Array(10)], "a.pdf", { type: "application/pdf" }));
    await user.click(screen.getByRole("button", { name: /发送/ }));
    await waitFor(() => expect(up).toHaveBeenCalledTimes(1));
    const msg = srv.posts(/\/threads\/[^/]+\/messages$/)[0]!;
    expect(msg.body).toMatchObject({ text: "📎 文件：a.pdf" });
    expect((up.mock.calls[0]![1] as File).name).toBe("a.pdf");
    expect(srv.posts(/\/live\/[^/]+\/input$/)).toHaveLength(0);
    up.mockRestore();
  });
});

describe("v2 发送状态机（§2.7.1）", () => {
  const sseResp = (body: string) => new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
  const sendText = async (user: ReturnType<typeof userEvent.setup>, text: string) => {
    await user.type(screen.getByRole("textbox", { name: /Enter 发送/ }), text);
    await user.click(screen.getByRole("button", { name: /发送/ }));
  };

  it("发送：先显示「发送中…」，sent 回执到后备注消失", async () => {
    const user = userEvent.setup();
    const s = install();
    makePassthrough(s, ids.done as string);
    liveRoute(s, [{ id: "u-1", role: "user", text: "问" }, { id: "a-1", role: "assistant", text: "答" }]);
    let release!: (v: Response) => void;
    const gate = new Promise<Response>((r) => { release = r; });
    s.routes.unshift(["POST", /^\/api\/v1\/dispatch\/live\/([^/]+)\/input$/, () => gate]);
    renderApp("/t/" + ids.done, s);
    await screen.findByText("答");
    const log = screen.getByRole("log", { name: "会话消息" });
    await sendText(user, "我的问题");
    // 乐观气泡：还没拿到回执，先标发送中
    await waitFor(() => expect(within(log).getByText(/发送中…/)).toBeInTheDocument());
    release(sseResp('data: {"type":"status","status":"sent","dom_msg_id":"d1","seq":7}\n\ndata: {"type":"delta","text":"你好"}\n\ndata: {"type":"done","full_text":"你好"}\n\n'));
    await waitFor(() => expect(within(log).getByText("你好")).toBeInTheDocument());
    expect(within(log).queryByText(/发送中…/)).toBeNull();
    expect(within(log).getByText("我的问题")).toBeInTheDocument();
  });

  it("流裸 EOF → 未知状态 + 重试按钮（不按完成呈现）", async () => {
    const user = userEvent.setup();
    const s = install();
    makePassthrough(s, ids.done as string);
    liveRoute(s, [{ id: "u-1", role: "user", text: "问" }, { id: "a-1", role: "assistant", text: "答" }]);
    s.routes.unshift(["POST", /^\/api\/v1\/dispatch\/live\/([^/]+)\/input$/, () => sseResp('data: {"type":"status","status":"typing"}\n\ndata: {"type":"delta","text":"半句"}\n\n')]);
    renderApp("/t/" + ids.done, s);
    await screen.findByText("答");
    const log = screen.getByRole("log", { name: "会话消息" });
    await sendText(user, "断流测试");
    // 恢复流程查完 turn-state（404）+ 历史（无此消息）后，标未知 + 重试按钮
    await waitFor(() => expect(within(log).getByText(/没能确认是否送达/)).toBeInTheDocument(), { timeout: 8000 });
    expect(within(log).getByRole("button", { name: "重试" })).toBeInTheDocument();
    expect(within(log).getByRole("button", { name: "重新检查" })).toBeInTheDocument();
    // 部分正文保留展示（但消息本身是未知态，不是完成态）
    expect(within(log).getByText("半句")).toBeInTheDocument();
  });

  it("interrupted →「已打断」+ 部分正文保留", async () => {
    const user = userEvent.setup();
    const s = install();
    makePassthrough(s, ids.done as string);
    liveRoute(s, [{ id: "u-1", role: "user", text: "问" }, { id: "a-1", role: "assistant", text: "答" }]);
    s.routes.unshift(["POST", /^\/api\/v1\/dispatch\/live\/([^/]+)\/input$/, () => sseResp('data: {"type":"status","status":"typing"}\n\ndata: {"type":"delta","text":"半句话"}\n\ndata: {"type":"interrupted","message":"stopped"}\n\n')]);
    renderApp("/t/" + ids.done, s);
    await screen.findByText("答");
    const log = screen.getByRole("log", { name: "会话消息" });
    await sendText(user, "打断测试");
    await waitFor(() => expect(within(log).getByText(/已打断/)).toBeInTheDocument(), { timeout: 8000 });
    expect(within(log).getByText("半句话")).toBeInTheDocument();
  });
  // D3：占位已被轮询丢掉（生成中途 history 已含正式回复）时打断，仍要在正式回复上标「已打断」。
  // 机制见 v2-d2-diagnostic.md：占位在生成中途就被 mergeFull 的让位规则丢掉，
  // onInterrupted 按占位 id 找不到目标就整体 no-op，标志从未被设置。
  const setupPlaceholderDropped = (formalText: string) => {
    const s = install();
    makePassthrough(s, ids.done as string);
    let hist: unknown[] = [
      { id: "u-1", role: "user", text: "问" },
      { id: "a-1", role: "assistant", text: "答" },
    ];
    s.routes.unshift(["GET", /^\/api\/v1\/dispatch\/live\/([^/]+)\/history$/, () => ({ messages: hist, version: "v1", changed: true, generating: true })]);
    s.routes.unshift(["POST", /^\/api\/v1\/dispatch\/live\/([^/]+)\/click$/, () => ({ ok: true })]);
    s.routes.unshift(["POST", /^\/api\/v1\/dispatch\/live\/([^/]+)\/interrupt$/, () => ({ ok: true })]);
    // /input 收到后才把本轮正式回复放进 history；SSE 延迟到正式回复已渲染
    // （占位已被 mergeFull 丢掉）后再返回 delta + interrupted。
    s.routes.unshift(["POST", /^\/api\/v1\/dispatch\/live\/([^/]+)\/input$/, async (_m, body) => {
      const cid = String(body?.client_msg_id ?? "");
      hist = [
        { id: "u-1", role: "user", text: "问" },
        { id: "a-1", role: "assistant", text: "答" },
        { id: "u-2", role: "user", text: "打断测试", client_msg_id: cid },
        { id: "a-2", role: "assistant", text: formalText },
      ];
      for (let k = 0; k < 500; k++) {
        if (document.body.textContent?.includes(formalText)) break;
        await new Promise((r) => setTimeout(r, 10));
      }
      return sseResp('data: {"type":"status","status":"typing"}\n\ndata: {"type":"delta","text":"半句话"}\n\ndata: {"type":"interrupted","message":"stopped"}\n\n');
    }]);
    renderApp("/t/" + ids.done, s);
    return s;
  };

  it("interrupted（占位已被轮询丢掉）→ 正式回复标「已打断」，正文不缩短", async () => {
    const user = userEvent.setup();
    setupPlaceholderDropped("半句话半句话半句话半句话");
    await screen.findByText("答");
    const log = screen.getByRole("log", { name: "会话消息" });
    await sendText(user, "打断测试");
    await waitFor(() => expect(within(log).getByText(/已打断/)).toBeInTheDocument(), { timeout: 8000 });
    // 正式回复正文保留完整长度，不被流式 partial（"半句话"）截短
    expect(within(log).getByText("半句话半句话半句话半句话")).toBeInTheDocument();
  });

  it("interrupted（占位已被轮询丢掉）→ partial 更长时稳态仍以 DOM 正文为准", async () => {
    const user = userEvent.setup();
    setupPlaceholderDropped("半句");
    await screen.findByText("答");
    const log = screen.getByRole("log", { name: "会话消息" });
    await sendText(user, "打断测试");
    await waitFor(() => expect(within(log).getByText(/已打断/)).toBeInTheDocument(), { timeout: 8000 });
    // 稳态是 DOM 正文：onInterrupted 后的 +500ms 重载以 history 为准，
    // carryTerminalFlags 只透传 interrupted 标志、不透传正文；"只延长"仅保证
    // 打断瞬间不被 stale partial 截短，不保证跨重载。
    await waitFor(() => expect(within(log).getByText("半句")).toBeInTheDocument(), { timeout: 8000 });
  });

  it("error 事件 → 失败 + 重试（同一 client_msg_id），重试成功后恢复", async () => {
    const user = userEvent.setup();
    const s = install();
    makePassthrough(s, ids.done as string);
    liveRoute(s, [{ id: "u-1", role: "user", text: "问" }, { id: "a-1", role: "assistant", text: "答" }]);
    let n = 0;
    s.routes.unshift(["POST", /^\/api\/v1\/dispatch\/live\/([^/]+)\/input$/, () => {
      n++;
      return n === 1
        ? sseResp('data: {"type":"error","code":"not_delivered","message":"nope"}\n\n')
        : sseResp('data: {"type":"status","status":"sent","dom_msg_id":"d9","seq":9}\n\ndata: {"type":"done","full_text":"好了"}\n\n');
    }]);
    const { srv } = renderApp("/t/" + ids.done, s);
    await screen.findByText("答");
    const log = screen.getByRole("log", { name: "会话消息" });
    await sendText(user, "再试一次");
    await waitFor(() => expect(within(log).getByText(/发送失败：消息没发到网页上/)).toBeInTheDocument(), { timeout: 8000 });
    await user.click(within(log).getByRole("button", { name: "重试" }));
    await waitFor(() => expect(srv.posts(/\/live\/[^/]+\/input$/)).toHaveLength(2), { timeout: 8000 });
    const posts = srv.posts(/\/live\/[^/]+\/input$/);
    expect(posts[0]!.body?.client_msg_id).toBe(posts[1]!.body?.client_msg_id);
    await waitFor(() => expect(within(log).getByText("好了")).toBeInTheDocument(), { timeout: 8000 });
    expect(within(log).queryByText(/发送失败/)).toBeNull();
  });
});

describe("v2 轮询失败 UI（§2.7.2）", () => {
  it("轮询连续失败 2 次 → 头 pill 变「连接不稳定」", async () => {
    const s = install();
    makePassthrough(s, ids.done as string);
    s.routes.unshift(["GET", /^\/api\/v1\/dispatch\/live\/([^/]+)\/history$/, () => new Response(JSON.stringify({ ok: false, error: "炸了" }), { status: 502, headers: { "Content-Type": "application/json" } })]);
    s.routes.unshift(["POST", /^\/api\/v1\/dispatch\/live\/([^/]+)\/click$/, () => ({ ok: true })]);
    s.routes.unshift(["POST", /^\/api\/v1\/dispatch\/live\/([^/]+)\/interrupt$/, () => ({ ok: true })]);
    renderApp("/t/" + ids.done, s);
    await waitFor(() => expect(screen.getByText("连接不稳定")).toBeInTheDocument(), { timeout: 10000 });
  });

  it("轮询连续失败 5 次 → 「已断开」横幅 + 重试按钮", async () => {
    vi.useFakeTimers();
    try {
      const s = install();
      makePassthrough(s, ids.done as string);
      s.routes.unshift(["GET", /^\/api\/v1\/dispatch\/live\/([^/]+)\/history$/, () => new Response(JSON.stringify({ ok: false, error: "炸了" }), { status: 502, headers: { "Content-Type": "application/json" } })]);
      s.routes.unshift(["POST", /^\/api\/v1\/dispatch\/live\/([^/]+)\/click$/, () => ({ ok: true })]);
      s.routes.unshift(["POST", /^\/api\/v1\/dispatch\/live\/([^/]+)\/interrupt$/, () => ({ ok: true })]);
      renderApp("/t/" + ids.done, s);
      // 退避链 2s→4s→8s→15s：第 5 次失败约在 29 秒处，推进 60 秒足够
      await vi.advanceTimersByTimeAsync(60000);
      const alert = screen.getByRole("alert");
      expect(within(alert).getByText(/已断开/)).toBeInTheDocument();
      expect(within(alert).getByRole("button", { name: "重试" })).toBeInTheDocument();
      // 「已断开」在横幅与头 pill 各出现一处
      expect(screen.getAllByText("已断开")).toHaveLength(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it("live 成功拉到 0 条 → 空状态「还没有消息」", async () => {
    setup([], false);
    expect(await screen.findByText("还没有消息")).toBeInTheDocument();
    expect(screen.getByText("在下面发一条开始")).toBeInTheDocument();
  });
});

describe("修复轮（P0-1 挂起标志 / P0-2 stop 不孤儿化轮询 / 失败态不消失）", () => {
  const sseResp = (body: string) => new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
  const sendText = async (user: ReturnType<typeof userEvent.setup>, text: string) => {
    await user.type(screen.getByRole("textbox", { name: /Enter 发送/ }), text);
    await user.click(screen.getByRole("button", { name: /发送/ }));
  };

  it("interrupted（占位已丢、正式回复晚到）→ 回复进列表后补标「已打断」（P0-1）", async () => {
    // 复现 090213：interrupted 到达时占位已被规则③丢掉、正式回复还没进列表
    // （ai=-1），旧代码静默丢弃事件；修复后挂起标志在回复晚到时补标。
    const user = userEvent.setup();
    const s = install();
    makePassthrough(s, ids.done as string);
    let hist: unknown[] = [
      { id: "u-1", role: "user", text: "问" },
      { id: "a-1", role: "assistant", text: "答" },
    ];
    // generating:false：daemon 尚未报生成中（或旧 daemon 不带该字段），
    // 第二轮轮询会按规则③丢掉空占位。
    s.routes.unshift(["GET", /^\/api\/v1\/dispatch\/live\/([^/]+)\/history$/, () => ({ messages: hist, version: "v1", changed: true, generating: false })]);
    s.routes.unshift(["POST", /^\/api\/v1\/dispatch\/live\/([^/]+)\/click$/, () => ({ ok: true })]);
    s.routes.unshift(["POST", /^\/api\/v1\/dispatch\/live\/([^/]+)\/interrupt$/, () => ({ ok: true })]);
    s.routes.unshift(["POST", /^\/api\/v1\/dispatch\/live\/([^/]+)\/input$/, async (_m, body) => {
      const cid = String(body?.client_msg_id ?? "");
      // 只放用户消息（已确认），不放正式回复。
      hist = [
        { id: "u-1", role: "user", text: "问" },
        { id: "a-1", role: "assistant", text: "答" },
        { id: "u-2", role: "user", text: "打断测试", client_msg_id: cid },
      ];
      // 等用户消息渲染（第一轮轮询已合并：用户被确认），再等 2.5 秒
      // （第二轮轮询已把空占位按规则③丢掉；发送后轮询间隔 1 秒）。
      for (let k = 0; k < 500; k++) {
        if (document.body.textContent?.includes("打断测试")) break;
        await new Promise((r) => setTimeout(r, 10));
      }
      await new Promise((r) => setTimeout(r, 2500));
      // 正式回复在 SSE 返回后 1.5 秒才进 history（晚到 1.3 秒的复现）。
      setTimeout(() => {
        hist = [...hist, { id: "a-2", role: "assistant", text: "正式回复正文正式回复正文" }];
      }, 1500);
      return sseResp('data: {"type":"status","status":"typing"}\n\ndata: {"type":"delta","text":"半句话"}\n\ndata: {"type":"interrupted","message":"stopped"}\n\n');
    }]);
    renderApp("/t/" + ids.done, s);
    await screen.findByText("答");
    const log = screen.getByRole("log", { name: "会话消息" });
    await sendText(user, "打断测试");
    await waitFor(() => expect(within(log).getByText(/已打断/)).toBeInTheDocument(), { timeout: 12000 });
    // 正文只延长不缩短：正式回复比 partial 长，保留正式回复
    expect(within(log).getByText("正式回复正文正式回复正文")).toBeInTheDocument();
  });

  it("stop 不丢弃在途轮询：点击停止时已在飞行的轮询结果仍合并（P0-2）", async () => {
    // 复现 E3：stop 前发起的轮询在 stop 后完成，旧代码因 effect 重跑 + seq 变化
    // 把 2124ms 的结果整单丢弃；修复后点击不再重置 isLiveRunning，在途轮询正常合并。
    const user = userEvent.setup();
    const s = install();
    makePassthrough(s, ids.done as string);
    let gated = false;
    let released = false;
    let release!: (v: unknown) => void;
    const gate = new Promise<unknown>((r) => { release = r; });
    // 注意：App 级的 useLivePoll（未读同步）也在拉同一 history 端点，不能按全局
    // 调用次数认“第二轮轮询”。区分点是 since_version：ThreadView 第一轮加载时
    // 缓存为空不带版本，第二轮才带；未读同步的下一轮在 10 秒后，测不到。
    s.routes.unshift(["GET", /^\/api\/v1\/dispatch\/live\/([^/]+)\/history$/, (_m, _b, u) => {
      if (u.searchParams.has("since_version") && !gated) {
        gated = true;
        return gate; // 在途轮询：等测试放行
      }
      // 放行后的轮询全部 502：旧代码丢掉在途结果后没有任何补救能把新消息带回来。
      if (released) return new Response(JSON.stringify({ ok: false, error: "bad gateway" }), { status: 502, headers: { "Content-Type": "application/json" } });
      return { messages: [{ id: "u-1", role: "user", text: "问" }, { id: "a-1", role: "assistant", text: "答" }], version: "v1", changed: true, generating: true };
    }]);
    s.routes.unshift(["POST", /^\/api\/v1\/dispatch\/live\/([^/]+)\/click$/, () => ({ ok: true })]);
    s.routes.unshift(["POST", /^\/api\/v1\/dispatch\/live\/([^/]+)\/interrupt$/, () => ({ ok: true })]);
    renderApp("/t/" + ids.done, s);
    await screen.findByText("答");
    const stop = await screen.findByRole("button", { name: "停止生成" });
    // 等 ThreadView 的第二轮轮询起飞（带 since_version 的那次）
    await waitFor(() => expect(gated).toBe(true), { timeout: 8000 });
    await user.click(stop);
    // 放行在途轮询：它带回一条新消息（放行后其余轮询一律 502）
    released = true;
    release({ messages: [{ id: "u-1", role: "user", text: "问" }, { id: "a-1", role: "assistant", text: "答" }, { id: "a-2", role: "assistant", text: "新消息" }], version: "v2", changed: true, generating: true });
    const log = screen.getByRole("log", { name: "会话消息" });
    await waitFor(() => expect(within(log).getByText("新消息")).toBeInTheDocument(), { timeout: 8000 });
  });

  it("发送失败后轮询带回同文旧消息，失败气泡 + 重试按钮不消失", async () => {
    // hark 发送失败复现：error 事件标失败后，下一次轮询带回一条同文旧消息，
    // 旧代码用文本匹配把它“确认”掉，失败气泡静默消失、重试按钮也没了。
    const user = userEvent.setup();
    const s = install();
    makePassthrough(s, ids.done as string);
    let hist: unknown[] = [
      { id: "u-1", role: "user", text: "问" },
      { id: "a-1", role: "assistant", text: "答" },
    ];
    s.routes.unshift(["GET", /^\/api\/v1\/dispatch\/live\/([^/]+)\/history$/, () => ({ messages: hist, version: "v1", changed: true, generating: false })]);
    s.routes.unshift(["POST", /^\/api\/v1\/dispatch\/live\/([^/]+)\/click$/, () => ({ ok: true })]);
    s.routes.unshift(["POST", /^\/api\/v1\/dispatch\/live\/([^/]+)\/interrupt$/, () => ({ ok: true })]);
    s.routes.unshift(["POST", /^\/api\/v1\/dispatch\/live\/([^/]+)\/input$/, () => sseResp('data: {"type":"error","code":"not_delivered","message":"nope"}\n\n')]);
    renderApp("/t/" + ids.done, s);
    await screen.findByText("答");
    const log = screen.getByRole("log", { name: "会话消息" });
    await sendText(user, "你好世界");
    await waitFor(() => expect(within(log).getByText(/发送失败：消息没发到网页上/)).toBeInTheDocument(), { timeout: 8000 });
    // 轮询带回一条同文、无 cid、此前没见过的旧消息（冒充“送达确认”）
    const histCalls = () => s.calls.filter((c) => c.method === "GET" && /\/live\/[^/]+\/history/.test(c.path)).length;
    const before = histCalls();
    hist = [...hist, { id: "u-9", role: "user", text: "你好世界" }];
    // 先确认带新 history 的轮询确实跑过一轮（否则断言还没经过合并，没有意义）
    await waitFor(() => expect(histCalls()).toBeGreaterThan(before), { timeout: 8000 });
    await waitFor(() => {
      expect(within(log).getByText(/发送失败：消息没发到网页上/)).toBeInTheDocument();
      expect(within(log).getByRole("button", { name: "重试" })).toBeInTheDocument();
    }, { timeout: 8000 });
  });
});

describe("handleUnknown 注入门禁（正式用户消息标 unknown）", () => {
  const sseResp = (body: string) => new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
  const sendText = async (user: ReturnType<typeof userEvent.setup>, text: string) => {
    await user.type(screen.getByRole("textbox", { name: /Enter 发送/ }), text);
    await user.click(screen.getByRole("button", { name: /发送/ }));
  };

  it("流裸 EOF（轮询已确认发送）→ 正式用户消息标未知 + 文案，轮询不洗掉，定多后消失", async () => {
    // 复现注入 1117-110337：发送 → 轮询确认发送、乐观消息被正式消息替换 →
    // daemon 被杀、流裸 EOF。旧代码只按 m.id === cid 匹配，正式消息（DOM id）
    // 的 unknown 标志从未落下；且即使落下，下一次轮询合并也会用无 send_state
    // 的正式消息把它洗掉（靠 pending-unknown ref 补标）。
    const user = userEvent.setup();
    const s = install();
    makePassthrough(s, ids.done as string);
    let hist: unknown[] = [
      { id: "u-1", role: "user", text: "问" },
      { id: "a-1", role: "assistant", text: "答" },
    ];
    s.routes.unshift(["GET", /^\/api\/v1\/dispatch\/live\/([^/]+)\/history$/, () => ({ messages: hist, version: "v1", changed: true, generating: false })]);
    s.routes.unshift(["POST", /^\/api\/v1\/dispatch\/live\/([^/]+)\/click$/, () => ({ ok: true })]);
    s.routes.unshift(["POST", /^\/api\/v1\/dispatch\/live\/([^/]+)\/interrupt$/, () => ({ ok: true })]);
    // turn-state 门控：handleUnknown 的 resolveUnknownTurn 先查 turn-state；
    // 门住它，中间态（"正在确认是否送达…"）才可观测；每次调用返回新的
    // 404 Response（getTurnState 会读 body，复用同一 Response 会抛）。
    let releaseTurn!: () => void;
    const turnGate = new Promise<void>((r) => { releaseTurn = r; });
    s.routes.unshift(["GET", /^\/api\/v1\/dispatch\/live\/([^/]+)\/chat\/([^/]+)$/, () =>
      turnGate.then(() => new Response(JSON.stringify({ ok: false, error: "not found" }), { status: 404, headers: { "Content-Type": "application/json" } })),
    ]);
    s.routes.unshift(["POST", /^\/api\/v1\/dispatch\/live\/([^/]+)\/input$/, async (_m, body) => {
      const cid = String(body?.client_msg_id ?? "");
      // 轮询确认发送：正式用户消息进 history（DOM id + cid）。
      hist = [
        { id: "u-1", role: "user", text: "问" },
        { id: "a-1", role: "assistant", text: "答" },
        { id: "u-2", role: "user", text: "断流测试", client_msg_id: cid },
      ];
      // 等正式用户消息渲染（第一轮轮询已合并确认），再等 2.5 秒（≥1 轮
      // 轮询；乐观消息已被正式消息替换，空占位已被规则③丢掉）。
      for (let k = 0; k < 500; k++) {
        if (document.body.textContent?.includes("断流测试")) break;
        await new Promise((r) => setTimeout(r, 10));
      }
      await new Promise((r) => setTimeout(r, 2500));
      // 流裸 EOF：typing + 一个 delta，无终结事件（daemon 被杀的复现）。
      // 注：不 assert "半句"——占位已被规则③丢掉，delta 无处可去。
      return sseResp('data: {"type":"status","status":"typing"}\n\ndata: {"type":"delta","text":"半句"}\n\n');
    }]);
    renderApp("/t/" + ids.done, s);
    await screen.findByText("答");
    const log = screen.getByRole("log", { name: "会话消息" });
    const histCalls = () => s.calls.filter((c) => c.method === "GET" && /\/live\/[^/]+\/history/.test(c.path)).length;
    await sendText(user, "断流测试");
    // 中间态：turn-state 被门住，handleUnknown 已标 unknown（正式消息上）。
    // 旧代码在此失败：标志从未落下。
    await waitFor(() => expect(within(log).getByText(/正在确认是否送达/)).toBeInTheDocument(), { timeout: 12000 });
    expect(within(log).getByRole("button", { name: "重试" })).toBeInTheDocument();
    expect(within(log).getByRole("button", { name: "重新检查" })).toBeInTheDocument();
    // 轮询不洗掉：再等 ≥2 次 history 调用（ThreadView 轮询 1 秒；App 级
    // useLivePoll 在窗口内至多 1 次，+2 保证至少 1 次 ThreadView 合并），
    // unknown 备注仍在。无 pending ref 时此断言失败。
    const midCalls = histCalls();
    await waitFor(() => expect(histCalls()).toBeGreaterThanOrEqual(midCalls + 2), { timeout: 12000 });
    expect(within(log).getByText(/正在确认是否送达/)).toBeInTheDocument();
    // 放行 turn-state：404（daemon 重启丢了 turn store）→ 历史确认用户消息
    // 在 DOM 里 → outcome "unknown" + userConfirmed → 备注消失、消息仍在。
    // 结局分支未修 cid 匹配时此断言失败（备注永久残留）。
    releaseTurn();
    await waitFor(() => expect(within(log).queryByText(/正在确认是否送达/)).not.toBeInTheDocument(), { timeout: 15000 });
    expect(within(log).getByText("断流测试")).toBeInTheDocument();
    expect(within(log).queryByRole("button", { name: "重试" })).not.toBeInTheDocument();
    // ref 已清除：再等 1 次 history 调用，备注不重现。
    const afterCalls = histCalls();
    await waitFor(() => expect(histCalls()).toBeGreaterThan(afterCalls), { timeout: 8000 });
    await new Promise((r) => setTimeout(r, 500));
    expect(within(log).queryByText(/正在确认是否送达/)).not.toBeInTheDocument();
  }, 30000);
});

describe("双渲染修复（挂载时序）", () => {
  const FRESH = [
    { id: "u-1", role: "user", text: "新问题" },
    { id: "a-1", role: "assistant", text: "新回答" },
  ];

  it("过期缓存不直接渲染：先骨架，等首轮询返回后只渲染一次新鲜列表", async () => {
    // 用户原报「先刷之前的，然后突然又刷最新的」：挂载时 60 秒前的旧快照
    // 必须不进 DOM，首轮询回来之前只显示骨架。
    const s = install();
    const mid = makePassthrough(s, ids.done as string);
    setLiveMsgsCache(mid, [
      { id: "old-u", role: "user", text: "旧问题" },
      { id: "old-a", role: "assistant", text: "旧回答" },
    ], Date.now() - 60_000);
    // 首轮询先闸住（ThreadView 轮询与未读同步都走同一端点，全部闸住才确定）
    let released = false;
    let release!: (v: unknown) => void;
    const gate = new Promise<unknown>((r) => { release = r; });
    s.routes.unshift(["GET", /^\/api\/v1\/dispatch\/live\/([^/]+)\/history$/, () => {
      if (!released) return gate;
      return { messages: FRESH, version: "v1", changed: true, generating: false };
    }]);
    s.routes.unshift(["POST", /^\/api\/v1\/dispatch\/live\/([^/]+)\/click$/, () => ({ ok: true })]);
    s.routes.unshift(["POST", /^\/api\/v1\/dispatch\/live\/([^/]+)\/interrupt$/, () => ({ ok: true })]);
    renderApp("/t/" + ids.done, s);
    // 骨架立即出现……
    expect(await screen.findByLabelText("加载中")).toBeInTheDocument();
    // ……且 DB 会话加载完成后仍在（FakeServer 毫秒级，等 1 秒足够；首轮询仍被闸住）。
    // 旧代码此时已关掉骨架、把过期快照刷出来——这个断言是区分新旧代码的关键。
    await new Promise((r) => setTimeout(r, 1000));
    expect(screen.getByLabelText("加载中")).toBeInTheDocument();
    expect(screen.queryByText("旧回答")).toBeNull();
    expect(screen.queryByText("旧问题")).toBeNull();
    released = true;
    release({ messages: FRESH, version: "v1", changed: true, generating: false });
    expect(await screen.findByText("新回答")).toBeInTheDocument();
    expect(screen.queryByText("旧回答")).toBeNull();
    expect(screen.queryByLabelText("加载中")).toBeNull();
  });

  it("新鲜缓存立即渲染：首轮询带新消息时只追加，旧行 DOM 不重建", async () => {
    // TTL 的另一面：30 秒内的快照仍 0ms 渲染（不退化成每次开页都骨架等轮询）；
    // 首轮询回来后新消息追加，旧行对象身份与 DOM 节点都不变。
    const s = install();
    const mid = makePassthrough(s, ids.done as string);
    setLiveMsgsCache(mid, [
      { id: "u-1", role: "user", text: "旧问题" },
      { id: "a-1", role: "assistant", text: "旧回答" },
    ], Date.now());
    const withNew = [
      { id: "u-1", role: "user", text: "旧问题" },
      { id: "a-1", role: "assistant", text: "旧回答" },
      { id: "a-2", role: "assistant", text: "新回答" },
    ];
    let released = false;
    let release!: (v: unknown) => void;
    const gate = new Promise<unknown>((r) => { release = r; });
    s.routes.unshift(["GET", /^\/api\/v1\/dispatch\/live\/([^/]+)\/history$/, () => {
      if (!released) return gate;
      return { messages: withNew, version: "v1", changed: true, generating: false };
    }]);
    s.routes.unshift(["POST", /^\/api\/v1\/dispatch\/live\/([^/]+)\/click$/, () => ({ ok: true })]);
    s.routes.unshift(["POST", /^\/api\/v1\/dispatch\/live\/([^/]+)\/interrupt$/, () => ({ ok: true })]);
    renderApp("/t/" + ids.done, s);
    const oldNode = await screen.findByText("旧回答");
    expect(screen.queryByLabelText("加载中")).toBeNull();
    released = true;
    release({ messages: withNew, version: "v1", changed: true, generating: false });
    expect(await screen.findByText("新回答")).toBeInTheDocument();
    expect(screen.getByText("旧回答")).toBe(oldNode);
  });

  it("首轮询失败时不挂骨架：退回 DB 历史 + 横幅", async () => {
    // 骨架门只在 pollFail===0 时成立；daemon 故障时第一次轮询失败即退回 DB 历史，
    // 不能让骨架无限期挂着（与「已断开」横幅的 POLL_FAIL_DOWN 门禁是两回事）。
    const s = install();
    const mid = makePassthrough(s, ids.done as string);
    setLiveMsgsCache(mid, [
      { id: "old-u", role: "user", text: "旧问题" },
      { id: "old-a", role: "assistant", text: "旧回答" },
    ], Date.now() - 60_000);
    s.routes.unshift(["GET", /^\/api\/v1\/dispatch\/live\/([^/]+)\/history$/, () => new Response(JSON.stringify({ ok: false, error: "炸了" }), { status: 502, headers: { "Content-Type": "application/json" } })]);
    s.routes.unshift(["POST", /^\/api\/v1\/dispatch\/live\/([^/]+)\/click$/, () => ({ ok: true })]);
    s.routes.unshift(["POST", /^\/api\/v1\/dispatch\/live\/([^/]+)\/interrupt$/, () => ({ ok: true })]);
    renderApp("/t/" + ids.done, s);
    // 先骨架（首轮询在途），失败后骨架消失、DB 历史出现
    expect(await screen.findByLabelText("加载中")).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByLabelText("加载中")).toBeNull(), { timeout: 8000 });
    expect(screen.queryByText("旧回答")).toBeNull();
  });

  it("助手正在生成且暂无文本时显示思考中动效", async () => {
    setup([
      { id: "u-1", role: "user", text: "请帮我查数据" },
      { id: "a-1", role: "assistant", text: "" },
    ], true);
    expect(await screen.findByText("正在思考与执行...")).toBeInTheDocument();
  });
});
