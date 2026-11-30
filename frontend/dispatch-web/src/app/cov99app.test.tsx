// scen8f：补分支覆盖——会话页头部用时的时间兜底（没有 started_at / claimed_at）、取消中；列表左滑操作按置顶 / 已关闭 / 已删除切换。
import { screen, waitFor } from "@testing-library/react";
import { renderApp } from "@/test/render";
import { install } from "@/test/server";
import { fx } from "@/test/data";

const ids = fx.ids as Record<string, string>;
beforeEach(() => { (globalThis as { __mobile?: boolean }).__mobile = false; });

describe("会话页头部：用时兜底", () => {
  it("已结束、没有 started_at / claimed_at → 按 created_at 算「用时」", async () => {
    const s = install();
    const th = s.thread[ids.done as string]!;
    const t = th.turns[th.turns.length - 1]!;
    Object.assign(t, { started_at: null, claimed_at: null });
    renderApp("/t/" + ids.done, s);
    expect(await screen.findByText(/用时/)).toBeInTheDocument();
  });

  it("进行中、没有 started_at → 按 claimed_at 算「已跑」（请求了取消）", async () => {
    const s = install();
    const th = s.thread[ids.rich as string]!;
    const t = th.turns[th.turns.length - 1]!;
    Object.assign(t, { started_at: null, cancel_requested: true });
    renderApp("/t/" + ids.rich, s);
    expect(await screen.findByText(/已跑/)).toBeInTheDocument();
  });

  it("进行中、连 claimed_at 也没有 、已结束没有 finished_at：头部照常渲染", async () => {
    const s = install();
    const th = s.thread[ids.rich as string]!;
    Object.assign(th.turns[th.turns.length - 1]!, { started_at: null, claimed_at: null });
    const th2 = s.thread[ids.done as string]!;
    Object.assign(th2.turns[th2.turns.length - 1]!, { finished_at: null });
    const r = renderApp("/t/" + ids.rich, s);
    await screen.findByRole("heading", { level: 1 });
    r.unmount();
    renderApp("/t/" + ids.done, s);
    expect(await screen.findByRole("heading", { level: 1 })).toBeInTheDocument();
  });
});

describe("会话列表左滑操作", () => {
  it("置顶的行显示「取消」；已关闭的行没有「关闭」；已删除的行没有「删除」", async () => {
    const s = install();
    const [a, b, c] = s.threads;
    s.threads = [{ ...a!, pinned: true }, { ...b!, archived: true }, { ...c!, deleted: true }, ...s.threads.slice(3)];
    const { container } = renderApp("/all", s);
    await waitFor(() => expect(container.querySelector(`[data-row="${a!.thread_id}"]`)).toBeTruthy());
    const btns = (id: string) => Array.from(container.querySelectorAll(`[data-row="${id}"] [aria-hidden] button`)).map((x) => x.textContent);
    expect(btns(a!.thread_id)).toContain("取消");
    expect(btns(b!.thread_id)).not.toContain("关闭");
    expect(btns(c!.thread_id)).not.toContain("删除");
  });
});
