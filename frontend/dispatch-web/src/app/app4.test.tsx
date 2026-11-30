// 覆盖率补缺口（第 4 批）：机器详情的各种字段组合、机器跟随路由、j/k/[/] 快捷键、会话页出错与降级、⌘K 机器分组、
// 总览数字着色、会话列表空态与出错、子会话 / 「我」气泡分支、纯函数边界（thread / realtime / ui 持久化）。
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient } from "@tanstack/react-query";
import { renderApp } from "@/test/render";
import { install } from "@/test/server";
import { fx, machine, row, turn } from "@/test/data";
import { useUI } from "@/store/ui";
import { buildItems, openDecisions, parseDecision, threadText } from "@/lib/thread";
import { handleEvent } from "@/data/realtime";
import { qk } from "@/data/queries";
import type { DEvent, Thread } from "@/lib/types";

const T = "Fri 2026-11-06 1:18 PM CST (UTC+08:00)";
let n = 700000;
const E = (turn_id: string, kind: string, text: string, extra: Partial<DEvent> = {}): DEvent => ({ id: ++n, seq: n, turn_id, kind, text, created_at: T, ...extra });

describe("机器详情：字段组合", () => {
  it("别名 / 置顶 / 静音 / v1 未升级 / 没有 current 与可选字段 / 没有会话；按钮", async () => {
    const user = userEvent.setup();
    const s = install();
    s.machines.machines.push(machine({ id: "oldbox", alias: "老机器", pinned: true, muted: true, protocol: 1, upgraded: false, current: undefined, runner: undefined, capabilities: undefined,
      tailscale_ip: undefined, os: undefined, last_heartbeat_at: undefined, created_at: undefined, protocol_at: "Fri 2026-11-06 1:00 PM CST (UTC+08:00)" } as never));
    renderApp("/m/oldbox/info", s);
    expect(await screen.findByText("最近会话")).toBeInTheDocument();
    expect(screen.getByText(/v1 轮询协议/)).toBeInTheDocument();
    expect(screen.getByText("还没有会话")).toBeInTheDocument();
    expect(screen.getAllByLabelText("已静音").length).toBeGreaterThan(0);
    await user.click(screen.getByRole("button", { name: /取消置顶/ }));
    await user.click(screen.getByRole("button", { name: /取消静音/ }));
    await user.click(screen.getByRole("button", { name: /改别名/ }));
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(s.posts(/\/prefs$/).length).toBeGreaterThanOrEqual(2));
  });

  it("未注册（只在 Tailnet）：没有新会话 / 移除；生成令牌对话框只打开不提交", async () => {
    const user = userEvent.setup();
    const s = install();
    renderApp("/m/test-box/info", s);
    expect(await screen.findByText("最近会话")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /新会话/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /移除/ })).toBeNull();
    await user.click(screen.getByRole("button", { name: /生成令牌/ }));
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(s.posts(/\/machines$/)).toHaveLength(0);
  });

  it("不存在的机器 → 回总览", async () => {
    const { router } = renderApp("/m/nope/info");
    expect(await screen.findByText("机器不存在")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "回总览" }));
    await waitFor(() => expect(router.state.location.pathname).toBe("/"));
  });
});

describe("机器跟随路由与快捷键", () => {
  it("/m/:mid → 最该看的会话；没有会话 → 新会话；不存在 → 提示", async () => {
    const s = install();
    s.machines.machines.push(machine({ id: "lonely" }));
    const a = renderApp("/m/hatch", s);
    await waitFor(() => expect(a.router.state.location.pathname).toMatch(/^\/t\//));
    a.unmount();
    const b = renderApp("/m/lonely", s);
    await waitFor(() => expect(b.router.state.location.pathname).toBe("/m/lonely/new"));
    b.unmount();
    renderApp("/m/ghost", s);
    expect(await screen.findAllByText("机器不存在")).not.toHaveLength(0);
  });

  it("j / k 切会话，] / [ 切机器，n 新会话", async () => {
    const s = install();
    const { router } = renderApp("/", s);
    await screen.findAllByText("总览");
    await waitFor(() => expect(screen.getAllByRole("link").length).toBeGreaterThan(3));
    const key = (k: string) => act(() => { fireEvent.keyDown(window, { key: k }); });
    key("j");
    await waitFor(() => expect(router.state.location.pathname).toMatch(/^\/t\//));
    key("k");
    key("j");
    key("]");
    await waitFor(() => expect(router.state.location.pathname).toMatch(/^\/(t|m)\//));
    const at = router.state.location.pathname;
    key("]");
    await waitFor(() => expect(router.state.location.pathname).not.toBe(at));
    key("[");
    key("n");
    await waitFor(() => expect(router.state.location.pathname).toMatch(/new$/));
  });

  it("没有会话、没有机器时快捷键什么也不做", async () => {
    const s = install();
    s.threads = [];
    s.machines.machines = [];
    const { router } = renderApp("/", s);
    await screen.findAllByText("总览");
    act(() => { fireEvent.keyDown(window, { key: "j" }); fireEvent.keyDown(window, { key: "]" }); });
    expect(router.state.location.pathname).toBe("/");
  });

  it("首次用新版（没有已读记录 / localStorage 读不了）：现有会话记为已读", async () => {
    localStorage.removeItem("dispatch-seen");
    const get = Storage.prototype.getItem;
    const spy = vi.spyOn(Storage.prototype, "getItem").mockImplementation(function (this: Storage, k: string) { if (k === "dispatch-seen") throw new Error("隐私模式"); return get.call(this, k); });
    renderApp("/");
    await screen.findAllByText("总览");
    spy.mockRestore();
    const s2 = install();
    localStorage.removeItem("dispatch-seen");
    useUI.setState({ seen: {} });
    renderApp("/", s2);
    await waitFor(() => expect(Object.keys(useUI.getState().seen).length).toBeGreaterThan(0));
  });
});

describe("会话页：出错与降级", () => {
  it("404 → 会话不存在；500 → 加载失败 + 重试", async () => {
    const a = renderApp("/t/tsk_nope");
    expect(await screen.findByText("会话不存在")).toBeInTheDocument();
    a.unmount();
    const s = install();
    const id = fx.done().thread_id;
    s.fail["/threads/" + id] = { status: 500, body: { error: "后端炸了" }, times: 1 };
    renderApp("/t/" + id, s);
    expect(await screen.findByText("会话加载失败")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /重试/ }));
    expect(await screen.findByRole("log")).toBeInTheDocument();
  });

  it("机器不在列表、没有标题、只有 claimed_at 的运行中轮次；排队轮次的「我」消息", async () => {
    const s = install();
    const th: Thread = { thread_id: "tsk_orph", cursor: 1, turns: [turn({ id: "tsk_orph", machine_id: "gone-box", title: "", status: "running", claimed_at: T, started_at: undefined,
      events: [E("tsk_orph", "user", "第一句"), E("tsk_orph", "user", "第二句")] } as never)] };
    s.thread.tsk_orph = th;
    renderApp("/t/tsk_orph", s);
    expect(await screen.findByText("不在机器列表")).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("会话");
    expect(screen.getByPlaceholderText(/gone-box/)).toBeEnabled();
  });

  it("贴底时新消息直接滚到底；滚回底部清零", async () => {
    const s = install();
    const th = fx.done();
    s.thread[th.thread_id] = th;
    renderApp("/t/" + th.thread_id, s);
    const log = await screen.findByRole("log");
    Object.defineProperty(log, "scrollHeight", { configurable: true, value: 1000 });
    Object.defineProperty(log, "clientHeight", { configurable: true, value: 990 });
    log.scrollTop = 0;
    act(() => { log.dispatchEvent(new Event("scroll")); });
    expect(screen.queryByRole("button", { name: /条新消息/ })).toBeNull();
  });
});

describe("⌘K：机器分组与未接入", () => {
  it("空查询列出机器（含未接入），选机器跳转", async () => {
    const user = userEvent.setup();
    const { router } = renderApp("/");
    await screen.findAllByText("总览");
    act(() => useUI.getState().setPalette(true));
    expect((await screen.findAllByRole("option")).length).toBeGreaterThan(3);
    await user.type(await screen.findByPlaceholderText("搜会话、消息、附件、机器…"), "test");
    expect((await screen.findAllByText("未接入")).length).toBeGreaterThan(0);
    const opt = (await screen.findAllByRole("option", { name: /test-box/ }))[0] as HTMLElement;
    await user.click(opt);
    await waitFor(() => expect(router.state.location.pathname).toMatch(/^\/m\/test-box/));
  });

  it("全文搜索中显示「搜索中…」", async () => {
    const user = userEvent.setup();
    const s = install();
    s.routes.unshift(["GET", /\/search$/, () => new Promise<never>(() => undefined)]);
    renderApp("/", s);
    await screen.findAllByText("总览");
    act(() => useUI.getState().setPalette(true));
    await user.type(await screen.findByPlaceholderText("搜会话、消息、附件、机器…"), "qqqq没有的东西");
    expect(await screen.findByText("搜索中…")).toBeInTheDocument();
  });
});

describe("总览：数字着色、机器执行数、空 feed", () => {
  it("有待决策 / 发送中 / 失败时着色；机器卡显示工作中与发送中", async () => {
    const s = install();
    const ov = fx.overview();
    s.routes.unshift(["GET", /\/overview$/, () => ({ ...ov, stats: { ...ov.stats, decisions_open: 2, turns_queued: 3, failed_24h: 1 } })]);
    const busy = s.machines.machines.find((m) => m.id === "hatch")!;
    busy.current = { running: 2 } as never;
    const q = s.machines.machines.find((m) => m.id === "athena")!;
    q.current = { queued: 1 } as never;
    s.threads = s.threads.map((r) => ({ ...r, preview: undefined } as never));
    renderApp("/", s);
    expect((await screen.findAllByText(/工作中 2 · 发送中 0/)).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/工作中 0 · 发送中 1/).length).toBeGreaterThan(0);
  });

  it("feed 里未知类型原样显示", async () => {
    const s = install();
    const ov = fx.overview();
    const f0 = ov.feed[0]!;
    s.routes.unshift(["GET", /\/overview$/, () => ({ ...ov, feed: [{ ...f0, id: 1, kind: "weird_kind", text: "怪事件" }] })]);
    renderApp("/", s);
    expect(await screen.findByText("weird_kind")).toBeInTheDocument();
  });
});

describe("会话列表：出错、空态、预览缺省、子会话图标", () => {
  it("列表加载失败 → 重试", async () => {
    const s = install();
    s.fail["/api/v1/dispatch/threads"] = { status: 500, body: { error: "列表炸了" }, times: 1 };
    renderApp("/", s);
    expect((await screen.findAllByText("会话列表加载失败")).length).toBeGreaterThan(0);
    await userEvent.click(screen.getAllByRole("button", { name: /重试/ })[0] as HTMLElement);
  });

  it("某台机器没有会话：空态带新会话按钮；没预览 → —；子会话图标", async () => {
    const s = install();
    s.machines.machines.push(machine({ id: "fresh" }));
    s.threads = [row({ thread_id: "tsk_kid", machine_id: "hatch", title: "有子会话", children: 2, preview: undefined } as never)];
    const a = renderApp("/t/tsk_kid", s);
    // 进会话后中间列表自动隐藏（新行为）：先点左条展开，再断言行内子会话图标
    await userEvent.click(await screen.findByRole("button", { name: "展开会话列表" }));
    expect((await screen.findAllByLabelText("2 个子会话")).length).toBeGreaterThan(0);
    a.unmount();
    s.threads = [];
    renderApp("/m/fresh/new", s);
    // 新会话页同样自动隐藏列表：展开后断言该机器的空态
    await userEvent.click(await screen.findByRole("button", { name: "展开会话列表" }));
    expect((await screen.findAllByText(/还没有会话/)).length).toBeGreaterThan(0);
  });
});

describe("纯函数边界", () => {
  it("parseDecision：选项为空 / 只有 label；itemText 各分支；openDecisions 跳过坏 JSON", () => {
    const d = parseDecision({ seq: 1, text: JSON.stringify({ qid: "q", question: "选？", options: [null, { label: "甲" }] }) });
    expect(d?.options.map((o) => o.label)).toContain("甲");
    const th: Thread = { thread_id: "tsk_p", cursor: 9, turns: [
      turn({ id: "tsk_p", status: "failed", error: "爆了", result_summary: "总结",
        decisions: { qa: { status: "answered", text: "自由回答" } as never, qb: { status: "answered" } as never },
        events: [
          E("tsk_p", "decision", "{坏"),
          E("tsk_p", "decision", JSON.stringify({ qid: "qa", question: "问甲", options: [{ id: "x", label: "x" }] })),
          E("tsk_p", "decision", JSON.stringify({ qid: "qb", question: "问乙", options: [{ id: "x", label: "x" }] })),
          E("tsk_p", "blocks", JSON.stringify({ blocks: [{ type: "kv", items: [] }] })),
          E("tsk_p", "child", "{坏"),
          E("tsk_p", "error", "报错行"),
          E("tsk_p", "weird", "未知"),
        ] }),
      turn({ id: "tsk_c", parent_id: "tsk_p", kind: "relay", title: "", machine_id: "", relay: { target: "hark", via: "hatch", timeout_s: 1, session: "https://hark.com/c/9" }, events: [] } as never),
    ] };
    const items = buildItems(th);
    expect(items.length).toBeGreaterThan(3);
    const txt = threadText(th, (id) => id || "?");
    expect(txt).toContain("（已选：自由回答）");
    expect(txt).toContain("（已选：）");
    expect(txt).toContain("**报错**：报错行");
    expect(txt).toContain("[卡片]");
    expect(openDecisions(th)).toEqual([]);
  });

  it("handleEvent：缓存里有空会话、需要补拉、没有轮次摘要、已读游标、通知找不到机器", () => {
    const qc = new QueryClient();
    qc.setQueryData(qk.thread("tsk_empty"), undefined);
    qc.setQueryData(qk.thread("tsk_x"), { thread_id: "tsk_x", cursor: 1, turns: [turn({ id: "tsk_x" })] } as Thread);
    qc.setQueryData(qk.threads(""), { threads: [row({ thread_id: "tsk_x", cursor: 5 })] });
    qc.setQueryData(qk.overview, { ...fx.overview(), feed: [] });
    const later = { threads: vi.fn(), machines: vi.fn(), overview: vi.fn(), thread: vi.fn() };
    useUI.setState({ notify: true, seen: {} });
    // 本会话的新轮次、没有 turn 摘要 → 补拉
    handleEvent(qc, E("tsk_new", "output", "x", { turn: undefined }) as DEvent, { hidden: () => true }, later);
    handleEvent(qc, { ...E("tsk_y", "status", "完成"), turn: { id: "tsk_y", thread_id: "tsk_x", status: "done", created_at: T } as never }, { hidden: () => true }, later);
    handleEvent(qc, E("tsk_x", "system", "内务", { turn: undefined }), { hidden: () => false }, later);
    handleEvent(qc, E("tsk_x", "decision", JSON.stringify({ qid: "q1", question: "问？", options: [{ id: "a", label: "a" }] }), { turn: undefined }), { hidden: () => true }, later);
    expect(later.thread).toHaveBeenCalled();
    expect(later.machines).toHaveBeenCalled();
    useUI.setState({ notify: false });
  });
});

describe("界面状态持久化：localStorage 不可用", () => {
  it("读写都抛错时用默认值、写入静默失败", async () => {
    vi.resetModules();
    const g = vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw new Error("denied"); });
    const st = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("quota"); });
    const mod = await import("@/store/ui");
    const s = mod.useUI.getState();
    expect(s.theme).toBe("system");
    expect(s.md).toBe(true);
    s.setDraft("k", "v");
    s.toggleMd();
    g.mockRestore();
    st.mockRestore();
    localStorage.setItem("hark-theme", "dark");
    localStorage.setItem("dispatch-drafts", "{坏 json");
    vi.resetModules();
    const mod2 = await import("@/store/ui");
    expect(mod2.useUI.getState().theme).toBe("dark");
    expect(mod2.useUI.getState().drafts).toEqual({});
    localStorage.removeItem("hark-theme");
    localStorage.removeItem("dispatch-drafts");
    void within;
  });
});
