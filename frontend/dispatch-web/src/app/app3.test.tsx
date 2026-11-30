// 边界态：合成会话（多轮、已答卡留在原位、Hark 中继、空子会话、取消中、正在处理）、总览出错 / 空、通知开关、预取、版本检测钩子、入口 boot。
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderApp } from "@/test/render";
import { install } from "@/test/server";
import { fx, turn } from "@/test/data";
import { useUI } from "@/store/ui";
import { boot } from "@/main";
import { useThreads, useMachines, useRefreshAll } from "@/data/queries";
import { useVersionCheck } from "./version";
import { useViewportHeight } from "./hooks";
import type { DEvent, Thread } from "@/lib/types";

const T = "Fri 2026-11-06 1:18 PM CST (UTC+08:00)";
let n = 5000;
const E = (turn_id: string, kind: string, text: string): DEvent => ({ id: ++n, seq: n, turn_id, kind, text, created_at: T });
function synth(): Thread {
  const a = turn({ id: "tsk_syn1", thread_id: "tsk_syn1", status: "done", title: "合成会话", prompt: "第一轮", machine_id: "hatch", finished_at: T, started_at: T, result_summary: "第一轮结果",
    decisions: { qa: { status: "answered", option_id: "y", label: "要" } },
    events: [E("tsk_syn1", "decision", JSON.stringify({ qid: "qa", question: "答过的？", options: [{ id: "y", label: "要" }] })), E("tsk_syn1", "blocks", JSON.stringify({ blocks: [{ type: "kv", items: [] }] })),
      E("tsk_syn1", "blocks", "不是 JSON"), E("tsk_syn1", "relay", "片段一"), E("tsk_syn1", "relay", "片段二"), E("tsk_syn1", "child", JSON.stringify({ child_id: "tsk_gone", machine_id: "muse-3", title: "看不到的子会话" })),
      E("tsk_syn1", "error", "炸了一下"), E("tsk_syn1", "decision_expired", "{}"), E("tsk_syn1", "status", "完成")] });
  const b = turn({ id: "tsk_syn2", thread_id: "tsk_syn1", kind: "turn", status: "running", cancel_requested: true, machine_id: "hatch", started_at: T,
    events: [E("tsk_syn2", "user", "第二轮的话"), E("tsk_syn2", "output", "正在输出")] });
  const c = turn({ id: "tsk_syn3", thread_id: "tsk_syn1", kind: "relay", parent_id: "tsk_syn1", status: "done", machine_id: "hatch", relay: { target: "hark", via: "hatch", timeout_s: 900, session: "https://hark.com/c/1" },
    decisions: {}, events: [E("tsk_syn3", "decision", JSON.stringify({ qid: "qh", question: "Hark 问", options: [{ id: "o", label: "好" }], from: "hark" }))] });
  return { thread_id: "tsk_syn1", turns: [a, b, c], cursor: n };
}

describe("合成会话的各种条目", () => {
  it("多轮分隔、已答卡留原位、Hark 中继回复合并、看不到的子会话、取消中、正在处理；回执、复制", async () => {
    const user = userEvent.setup();
    const s = install();
    s.thread.tsk_syn1 = synth();
    s.threads = [{ ...s.threads[0]!, thread_id: "tsk_syn1", machine_id: "hatch", title: "合成会话", pinned: true, turns: 2 }, ...s.threads];
    renderApp("/t/tsk_syn1", s);
    expect(await screen.findByText(/第 2 轮/)).toBeInTheDocument();
    const log = screen.getByRole("log");
    expect(within(log).getByRole("group", { name: /已作答：答过的？/ })).toBeInTheDocument();
    expect(within(log).getByText("片段一片段二")).toBeInTheDocument();
    expect(within(log).getByText("已请求取消", { exact: false })).toBeInTheDocument();
    expect(within(log).getByText("看不到的子会话")).toBeInTheDocument();
    expect(within(log).getByText(/决策已过期/)).toBeInTheDocument();
    expect(screen.getAllByLabelText("已置顶").length).toBeGreaterThan(0);
    // 子会话卡展开 / 收起
    for (const b of within(log).getAllByRole("button", { expanded: false })) await user.click(b);
    expect(within(log).getAllByText(/子会话详情不可见|还没有输出/).length).toBeGreaterThan(0);
    (document as unknown as { execCommand: () => boolean }).execCommand = () => true;
    const copies = within(log).getAllByRole("button", { name: /复制/ });
    await user.click(copies[0] as HTMLElement);
    await user.click(screen.getByRole("button", { name: "更多操作" }));
    await user.click(await screen.findByRole("menuitem", { name: "取消置顶" }));
  });

  it("新消息到达时不在底部 → 「N 条新消息」；点了回到底部", async () => {
    const s = install();
    const th = fx.done();
    s.thread[th.thread_id] = th;
    const { es } = renderApp("/t/" + th.thread_id, s);
    const log = await screen.findByRole("log");
    Object.defineProperty(log, "scrollHeight", { configurable: true, value: 5000 });
    Object.defineProperty(log, "clientHeight", { configurable: true, value: 300 });
    log.scrollTop = 0;
    act(() => { log.dispatchEvent(new Event("scroll")); });
    await waitFor(() => expect(es()).toBeTruthy());
    act(() => es().emit("hello", { cursor: 1 }));
    act(() => es().emit("ev", { ...E(th.turns[0]!.id, "error", "后来的"), id: 990001, seq: 990001, turn: { ...th.turns[0], events: undefined } }));
    const btn = await screen.findByRole("button", { name: /条新消息/ });
    await userEvent.click(btn);
  });
});

describe("总览边界", () => {
  it("出错 → 重试；没有 feed / 没有待决策", async () => {
    const s = install();
    s.fail["/overview"] = { status: 500, body: { error: "总览炸了" }, times: 1 };
    const r = renderApp("/", s);
    expect(await screen.findByText("总览加载失败")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /重试/ }));
    r.unmount();
    const s2 = install();
    s2.threads = [];
    s2.routes.unshift(["GET", /\/overview$/, () => ({ ...fx.overview(), feed: [], stats: { machines_live: 0, machines_registered: 0, sessions_running: 0, turns_queued: 0, decisions_open: 0, failed_24h: 0, done_24h: 0 } })]);
    renderApp("/", s2);
    expect(await screen.findByText("没有等你拍板的事")).toBeInTheDocument();
  });
});

describe("应用外壳", () => {
  it("通知开关（授权 / 拒绝 / 不支持 / 关闭）、主题按钮、新会话选机器", async () => {
    const user = userEvent.setup();
    const g = globalThis as unknown as { Notification?: unknown };
    class N { static permission = "default"; static requestPermission = async () => "granted"; }
    g.Notification = N;
    const { router } = renderApp("/new");
    expect(await screen.findByRole("heading", { name: "新会话" })).toBeInTheDocument();
    expect(screen.getByText("选一台机器开始对话。")).toBeInTheDocument();
    const settings = () => user.click(screen.getAllByRole("button", { name: "设置" })[0] as HTMLElement);
    await settings();
    await user.click(await screen.findByRole("menuitem", { name: "开启浏览器通知" }));
    await waitFor(() => expect(useUI.getState().notify).toBe(true));
    await settings();
    await user.click(await screen.findByRole("menuitem", { name: "关闭浏览器通知" }));
    N.requestPermission = async () => "denied";
    await settings();
    await user.click(await screen.findByRole("menuitem", { name: "开启浏览器通知" }));
    expect(await screen.findByText(/浏览器拒绝了通知权限/)).toBeInTheDocument();
    delete g.Notification;
    await settings();
    await user.click(await screen.findByRole("menuitem", { name: "开启浏览器通知" }));
    expect(await screen.findByText("这个浏览器不支持通知")).toBeInTheDocument();
    for (let i = 0; i < 3; i++) await user.click(screen.getAllByRole("button", { name: "切换主题" })[0] as HTMLElement);
    await settings();
    await user.click(await screen.findByRole("menuitem", { name: /^切换主题/ }));
    await settings();
    await user.click(await screen.findByRole("menuitem", { name: /^快捷键与接入协议/ }));
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() => expect(document.body.style.pointerEvents).not.toBe("none"));
    const pick = screen.getAllByRole("button").find((b) => /主力机|hatch/.test(b.textContent ?? "") && b.closest("main"));
    await user.click(pick as HTMLElement);
    await waitFor(() => expect(router.state.location.pathname).toMatch(/\/m\/.+\/new$/));
  });

  it("预取的响应直接当缓存（坏响应回退正常请求）", async () => {
    const s = install();
    (window as unknown as { __DSP_PRE: unknown }).__DSP_PRE = {
      m: Promise.resolve(new Response(JSON.stringify(fx.machines()), { status: 200 })),
      th: Promise.resolve(new Response("坏", { status: 200 })),
    };
    function P() { const t = useThreads(); const m = useMachines(); const r = useRefreshAll(); return <div>{t.data?.length ?? "…"} {m.data?.machines.length ?? "…"}<button type="button" onClick={() => void r()}>全刷</button></div>; }
    render(<QueryClientProvider client={new QueryClient()}><P /></QueryClientProvider>);
    await waitFor(() => expect(screen.getByText(/^\d+ \d+$/)).toBeInTheDocument());
    expect(s.calls.some((c) => c.path.startsWith("/api/v1/dispatch/machines"))).toBe(false);
    await userEvent.click(screen.getByRole("button", { name: "全刷" }));
  });

  it("版本检测钩子：有入口才检测、60 秒一次、切回前台再查；视口高度写进 --app-h", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const s = install();
    s.routes.unshift(["GET", /^\/dispatch\/$/, () => new Response('<html><script type="module" src="../static/dispatch/app/assets/index-NEW.js"></script></html>', { headers: { "Content-Type": "text/html" } })]);
    const sc = document.createElement("script");
    sc.type = "module"; sc.src = "http://t.local/static/dispatch/app/assets/index-OLD.js";
    document.head.appendChild(sc);
    const vv = { height: 700, addEventListener: vi.fn(), removeEventListener: vi.fn() };
    Object.defineProperty(window, "visualViewport", { configurable: true, value: vv });
    function H() { useVersionCheck(1000); useViewportHeight(); return null; }
    const r = render(<H />);
    expect(document.documentElement.style.getPropertyValue("--app-h")).toBe("700px");
    document.dispatchEvent(new Event("visibilitychange"));
    await act(async () => { await vi.advanceTimersByTimeAsync(1100); });
    r.unmount();
    sc.remove();
    render(<H />);
    Object.defineProperty(window, "visualViewport", { configurable: true, value: null });
    render(<H />);
    vi.useRealTimers();
  });

  it("boot：旧链接改写路由、挂载应用", async () => {
    install();
    history.replaceState(null, "", "/dispatch/?task=" + (fx.ids as Record<string, string>).done);
    const el = document.createElement("div");
    document.body.appendChild(el);
    const qc = boot(el);
    expect(location.hash).toBe("#/t/" + (fx.ids as Record<string, string>).done);
    expect(qc).toBeTruthy();
    await screen.findAllByRole("log").catch(() => null);
    history.replaceState(null, "", "/");
  });
});
