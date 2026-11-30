// C 批新增卡片：tool（AI Elements Tool）/ reasoning（AI Elements Reasoning）/ CardList 同名合并。
import { fireEvent, render as rtl, screen } from "@testing-library/react";
import * as Tip from "@radix-ui/react-tooltip";
import type { ReactElement } from "react";
import { CardList, Reasoning, ToolBlocks, type CardCtx } from "@/components/cards/registry";
import type { CardBlock } from "@/lib/thread";

const ctx: CardCtx = { files: new Map(), raw: false };
const render = (el: ReactElement) => rtl(<Tip.Provider>{el}</Tip.Provider>);

describe("ToolBlocks 工具卡", () => {
  it("默认折叠显示名称/状态/耗时，展开后看得到输入输出", () => {
    const b: CardBlock = { type: "tool", name: "exec", status: "done", duration_ms: 1500, input: { cmd: "ls" }, output: "共 3 个文件" };
    render(<ToolBlocks list={[b]} />);
    expect(screen.getByText("exec")).toBeTruthy();
    expect(screen.getByText("完成")).toBeTruthy();
    expect(screen.getByText("1.5s")).toBeTruthy();
    expect(screen.queryByText("共 3 个文件")).toBeNull();
    fireEvent.click(screen.getByRole("button"));
    expect(screen.getByText("共 3 个文件")).toBeTruthy();
    expect(screen.getByText("输入")).toBeTruthy();
    expect(screen.getByText("输出")).toBeTruthy();
  });

  it("失败状态与 error 优先展示", () => {
    const b: CardBlock = { type: "tool", name: "fetch", error: "超时" };
    render(<ToolBlocks list={[b]} />);
    expect(screen.getByText("失败")).toBeTruthy();
    fireEvent.click(screen.getByRole("button"));
    expect(screen.getByText("超时")).toBeTruthy();
  });
});

describe("CardList 同名工具合并", () => {
  it("连续同名 tool 合并为 ×N，异名不合", () => {
    const blocks: CardBlock[] = [
      { type: "tool", name: "search", status: "done", output: "结果一" },
      { type: "tool", name: "search", status: "done", output: "结果二" },
      { type: "tool", name: "read", status: "done", output: "文件内容" },
    ];
    render(<CardList blocks={blocks} ctx={ctx} />);
    expect(screen.getByText("×2")).toBeTruthy();
    expect(screen.getAllByText("search")).toHaveLength(1);
    expect(screen.getByText("read")).toBeTruthy();
    fireEvent.click(screen.getAllByRole("button")[0] as HTMLElement);
    expect(screen.getByText("第 1 次 · 完成")).toBeTruthy();
    expect(screen.getByText("第 2 次 · 完成")).toBeTruthy();
  });
});

describe("Reasoning 推理卡", () => {
  it("已结束默认折叠，标题带已思考时长，展开可见内容", () => {
    const b: CardBlock = { type: "reasoning", text: "先想清楚再动手", duration_ms: 4200 };
    render(<Reasoning b={b} />);
    expect(screen.getByText(/已思考 4\.2 秒/)).toBeTruthy();
    expect(screen.queryByText("先想清楚再动手")).toBeNull();
    fireEvent.click(screen.getByRole("button"));
    expect(screen.getByText("先想清楚再动手")).toBeTruthy();
  });

  it("进行中自动展开并显示微光文案", () => {
    const b: CardBlock = { type: "reasoning", text: "正在推理中", status: "running" };
    render(<Reasoning b={b} />);
    expect(screen.getByText("思考中…")).toBeTruthy();
    expect(screen.getByText("正在推理中")).toBeTruthy();
  });
});
