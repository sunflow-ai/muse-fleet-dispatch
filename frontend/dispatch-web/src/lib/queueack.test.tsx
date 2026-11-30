// 信箱化改造后：排队回执不再区分「本机已回执」，queue_ack 只影响排队卡的说明文案（Items.tsx 的 queued 分支）。
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router";
import { ItemList, type Ctx } from "@/components/thread/Items";
import { receiptOf, type Item } from "@/lib/thread";
import { turn } from "@/test/data";

function W({ children }: { children: ReactNode }) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={qc}><MemoryRouter>{children}</MemoryRouter></QueryClientProvider>;
}
const ctx: Ctx = { thread: "t1", name: (id) => (id === "hatch" ? "主力机" : id), files: new Map(), raw: false };
const at = "Sat 2026-11-07 3:40 AM CST (UTC+08:00)";

describe("排队回执", () => {
  it("回执文案：排队中的信统一「已送达」，与已送达未读靠 tone 区分", () => {
    expect(receiptOf({ status: "queued", queue_ack: at }, null)).toEqual({ tone: "q", text: "已送达" });
    expect(receiptOf({ status: "queued", queue_ack: null }, null)).toEqual({ tone: "q", text: "已送达" });
    expect(receiptOf({ status: "running", rt_cursor: 1 }, 5)).toEqual({ tone: "s", text: "已送达" });
  });

  // 排队卡由 queued 条目渲染；buildItems 对排队中的轮次改出「正在处理」气泡，所以这里直接构造条目
  it("排队卡：已回执说明正在处理前一条消息、无需重发；未回执说明正在调度等待键入", () => {
    const items = (ack: string | null): Item[] => [{ k: "q", t: "queued", mid: "hatch", turn: turn({ id: "t1", machine_id: "hatch", status: "queued", queue_ack: ack }) }];
    const { unmount } = render(<W><ItemList items={items(at)} ctx={ctx} /></W>);
    expect(screen.getByText("主力机 正在处理前一条消息")).toBeInTheDocument();
    expect(screen.getByText(/已在排队中，无需重发/)).toBeInTheDocument();
    expect(screen.queryByText(/正在调度 · 等待/)).toBeNull();
    unmount();
    render(<W><ItemList items={items(null)} ctx={ctx} /></W>);
    expect(screen.getByText("正在调度 · 等待 主力机 键入")).toBeInTheDocument();
    expect(screen.getByText(/已转交自动化守护服务，秒级调度输入。/)).toBeInTheDocument();
  });
});
