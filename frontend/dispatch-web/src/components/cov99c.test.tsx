// scen8i：补分支覆盖（第三批）——新会话页按机器状态的说明（轮询中 / 没有心跳）、会话页头部「轮询中」、
// 总览实时事件为空、某台机器还没有会话。
import { screen } from "@testing-library/react";
import { renderApp } from "@/test/render";
import { install } from "@/test/server";
import { fx } from "@/test/data";

const ids = fx.ids as Record<string, string>;
beforeEach(() => { (globalThis as { __mobile?: boolean }).__mobile = false; });

const setAll = (s: ReturnType<typeof install>, p: Record<string, unknown>) => {
  s.machines = { ...s.machines, machines: s.machines.machines.map((m) => (m.registered ? { ...m, ...p } : m)) };
};

describe("新会话页：按机器状态说明", () => {
  it("就绪机器 → 说明自动化浏览器模式并显示自动化就绪", async () => {
    const s = install();
    setAll(s, { current: { running: 0, queued: 0, done: 0, failed: 0 } });
    renderApp("/m/muse-3/new", s);
    expect(await screen.findByText(/自动化浏览器模式：消息秒级键入，回复实时逐字流式返回。/)).toBeInTheDocument();
    expect((await screen.findAllByText(/自动化就绪/)).length).toBeGreaterThan(0);
  });

  it("未接入机器 → 提示这台机器尚未接入", async () => {
    const s = install();
    s.machines = { ...s.machines, machines: s.machines.machines.map((m) => (m.id === "muse-3" ? { ...m, registered: false } : m)) };
    renderApp("/m/muse-3/new", s);
    expect(await screen.findByText(/这台机器尚未接入。/)).toBeInTheDocument();
  });
});

describe("会话页头部：机器自动化状态", () => {
  it("显示「自动化就绪」", async () => {
    const s = install();
    renderApp("/t/" + ids.done, s);
    await screen.findByRole("heading", { level: 1 });
    expect((await screen.findAllByText("自动化就绪")).length).toBeGreaterThan(0);
  });
});

describe("空状态", () => {
  it("总览：实时事件为空 → 「还没有事件」", async () => {
    const s = install();
    s.routes.unshift(["GET", /^\/api\/v1\/dispatch\/overview$/, () => ({ ...fx.overview(), feed: [] })]);
    renderApp("/all", s);
    expect(await screen.findByText("还没有事件")).toBeInTheDocument();
  });

  it("某台机器还没有会话 → 「和这台机器还没有会话」", async () => {
    const s = install();
    s.threads = [];
    s.threadsAll = [];
    renderApp("/m/athena", s);
    expect(await screen.findByText("和这台机器还没有会话")).toBeInTheDocument();
  });
});
