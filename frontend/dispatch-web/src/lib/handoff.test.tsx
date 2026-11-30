// 信箱词汇迁移后只剩「思考中卡片」两态与 Hark 中继卡文案：回执与会话条目都不再区分接线员转主 agent。
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router";
import { ItemList, type Ctx } from "@/components/thread/Items";
import { buildItems, type Item } from "@/lib/thread";
import { turn } from "@/test/data";
import type { Thread } from "@/lib/types";

function W({ children }: { children: ReactNode }) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={qc}><MemoryRouter>{children}</MemoryRouter></QueryClientProvider>;
}
const ctx: Ctx = { thread: "t1", name: (id) => (id === "hatch" ? "主力机" : id), files: new Map(), raw: false };
const H = (p: Partial<NonNullable<ReturnType<typeof turn>["handoff"]>> = {}) => ({ at: "Sat 2026-11-07 2:00 AM CST (UTC+08:00)", eta_s: 120, n: 1, warned: false, taken_at: null, pending: true, ...p });
const at = "Sat 2026-11-07 2:00 AM CST (UTC+08:00)";

describe("思考中卡片 / Hark 中继卡", () => {
  // 已删「回执：交接中显示已收到 · 转主 agent」与「会话条目：交接中用 handoff 代替正在处理」两个用例：
  // 信箱词汇迁移后 receiptOf 不再看 handoff，buildItems 也不再产出 handoff 条目（源码里没有对应概念）。
  it("卡片两态：思考中 / 等待超时转告警", () => {
    const items: Item[] = [
      { k: "a", t: "handoff", mid: "hatch", turn: turn({ id: "a", handoff: H() }) },
      { k: "d", t: "handoff", mid: "hatch", turn: turn({ id: "d", handoff: H({ warned: true }) }) },
      { k: "e", t: "handoff", mid: "x", turn: turn({ id: "e", handoff: null }) },
    ];
    render(<W><ItemList items={items} ctx={ctx} /></W>);
    expect(screen.getAllByRole("status")).toHaveLength(3);
    expect(screen.getByText("主力机 思考中...")).toBeInTheDocument();
    expect(screen.getAllByText("正在思考与生成回复...")).toHaveLength(2); // 没有 handoff 数据也按未告警渲染
    expect(screen.getByText("主力机 准备中")).toBeInTheDocument();
    expect(screen.getByText("正在等待连接就绪，请稍候。")).toBeInTheDocument();
  });

  it("Hark 中继卡写明在哪台机器自己的 Hark 里问、原文回写", () => {
    const th: Thread = { thread_id: "p", cursor: 5, turns: [
      turn({ id: "p", status: "running", events: [{ id: 1, seq: 1, turn_id: "p", kind: "child", text: JSON.stringify({ child_id: "r", machine_id: "hatch", title: "Hark：日报", relay: "hark" }), created_at: at }] }),
      turn({ id: "r", parent_id: "p", kind: "relay", status: "running", relay: { target: "hark", via: "hatch", timeout_s: 900 }, events: [] }),
    ] };
    render(<W><ItemList items={buildItems(th)} ctx={ctx} /></W>);
    expect(screen.getByText(/经 主力机 浏览器中继 · 在它自己的 Hark 里问，原文回写/)).toBeInTheDocument();
  });
});
