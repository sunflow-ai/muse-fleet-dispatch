// 新状态模型：已取消 / 已完成的会话归「空闲」组，不再单独成组、不再带「已取消」标签；
// 待决策 / 异常进「需要你」组，行内带 ui_state chip。
import { waitFor } from "@testing-library/react";
import { renderApp } from "@/test/render";
import { install } from "@/test/server";

beforeEach(() => { (globalThis as { __mobile?: boolean }).__mobile = false; });

describe("会话列表：空闲与需要你", () => {
  it("已取消的会话进空闲组、无「已取消」标签；带待决策的进需要你组并带「需要你」chip", async () => {
    const s = install();
    const [a, b] = s.threads;
    s.threads = [{ ...a!, status: "cancelled", bucket: "done", awaiting: 0, ui_state: "idle", reason: "", pinned: false, archived: false, deleted: false },
      { ...b!, status: "cancelled", bucket: "awaiting", awaiting: 1, ui_state: "needs_you", reason: "等待你的决定", pinned: false, archived: false, deleted: false }, ...s.threads.slice(2)];
    const { container } = renderApp("/all", s);
    await waitFor(() => expect(container.querySelector(`[data-row="${a!.thread_id}"]`)).toBeTruthy());
    const tag = (id: string, text: string) => Array.from(container.querySelectorAll(`[data-row="${id}"] span`)).some((x) => x.textContent === text);
    expect(tag(a!.thread_id, "已取消")).toBe(false);
    expect(tag(a!.thread_id, "需要你")).toBe(false);
    expect(tag(b!.thread_id, "需要你")).toBe(true);
    const chip = container.querySelector(`[data-row="${b!.thread_id}"] [data-testid="state-chip"]`);
    expect(chip?.getAttribute("title")).toBe("等待你的决定");
    const heads = Array.from(container.querySelectorAll("h3")).map((h) => h.textContent ?? "");
    expect(heads.some((h) => h.includes("已取消"))).toBe(false);
    expect(heads.some((h) => h.includes("需要你"))).toBe(true);
    expect(heads.some((h) => h.includes("空闲"))).toBe(true);
  });

  it("异常会话带「异常」chip，也进需要你组；工作中带「工作中」chip；空闲无 chip", async () => {
    const s = install();
    const [a, b, c] = s.threads;
    s.threads = [{ ...a!, status: "failed", ui_state: "error", reason: "出现错误" },
      { ...b!, status: "running", ui_state: "working", reason: "正在处理" },
      { ...c!, status: "done", ui_state: "idle", reason: "" }, ...s.threads.slice(3)];
    const { container } = renderApp("/all", s);
    await waitFor(() => expect(container.querySelector(`[data-row="${a!.thread_id}"]`)).toBeTruthy());
    const chip = (id: string) => container.querySelector(`[data-row="${id}"] [data-testid="state-chip"]`)?.textContent ?? null;
    expect(chip(a!.thread_id)).toBe("异常");
    expect(chip(b!.thread_id)).toBe("工作中");
    expect(chip(c!.thread_id)).toBeNull();
  });
});

describe("会话列表：机器视图空态", () => {
  it("这台机器还没有会话时提示「和这台机器还没有会话」", async () => {
    const { screen } = await import("@testing-library/react");
    const s = install();
    s.threads = [];
    renderApp("/m/hatch", s);
    expect((await screen.findAllByText("和这台机器还没有会话")).length).toBeGreaterThan(0);
  });
});

describe("会话列表：全部视图空态", () => {
  it("一个会话都没有时提示「还没有会话」", async () => {
    const { screen } = await import("@testing-library/react");
    const s = install();
    s.threads = [];
    renderApp("/all", s);
    expect((await screen.findAllByText("还没有会话")).length).toBeGreaterThan(0);
  });
});
