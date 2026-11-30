// 组件单测：卡片注册表、Markdown、附件、决策卡各态、对话框、手势、确认框。
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router";
import { Toaster } from "sonner";
import { Card } from "@/components/cards/registry";
import { Attachments, Thumb } from "@/components/cards/files";
import { CodeBlock, Markdown } from "@/components/md/Markdown";
import { DecisionCard, DecisionRef } from "@/components/cards/Decision";
import { AliasDialog, TokenDialog } from "@/components/machines/dialogs";
import { ConfirmHost, confirm } from "@/components/ui/confirm";
import { usePullRefresh, useSwipe } from "@/components/sessions/gestures";
import { ManualCopy } from "@/app/ManualCopy";
import { copyText } from "@/lib/copy";
import { install, type FakeServer } from "@/test/server";
import { task, machine } from "@/test/data";
import { useUI } from "@/store/ui";
import type { FileMeta } from "@/lib/types";
import { useRef } from "react";

let srv: FakeServer;
beforeEach(() => { srv = install(); useUI.setState({ preview: null, manualCopy: null }); });
function W({ children }: { children: ReactNode }) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={qc}><MemoryRouter>{children}<ConfirmHost /><ManualCopy /><Toaster /></MemoryRouter></QueryClientProvider>;
}
const r = (n: ReactNode) => render(<W>{n}</W>);
const F = (p: Partial<FileMeta> & { id: string }): FileMeta => ({ turn_id: "t", name: p.id + ".png", size: 2048, mime: "image/png", kind: "image", ...p });

describe("卡片注册表", () => {
  it("各类型渲染、未知类型降级可展开、字段缺失不报错", async () => {
    const files = new Map([["f1", F({ id: "f1", caption: "说明" })]]);
    const blocks = [
      { type: "text", text: "**粗体**" }, { type: "text", markdown: "md 文本" },
      { type: "link", url: "https://x.com/a", title: "标题", description: "描述", role: "docs", thumbnail: "https://x.com/t.png" },
      { type: "link", url: "javascript:alert(1)" }, { type: "link", url: "https://y.com" },
      { type: "table", title: "表", columns: ["a", "b"], rows: [[1, { x: 1 }], [null, 2]], note: "注" },
      { type: "table", rows: [{ k: "v", n: 1 }] }, { type: "table", rows: ["单值"] }, { type: "table" },
      { type: "summary", title: "长摘要", subtitle: "副", markdown: "x\n".repeat(20) }, { type: "summary", text: "短" },
      { type: "code", code: "print(1)", lang: "py", title: "代码" },
      { type: "file", file_id: "f1" }, { type: "file", file_id: "nope", name: "别的.zip" }, { type: "file", file_id: "nope2" },
      { type: "image", file_id: "f1", caption: "图注" }, { type: "image", file_id: "zz" }, { type: "image", file_id: "zz2", name: "n.png" },
      { type: "progress", title: "步骤", steps: [{ label: "一", status: "done" }, { label: "二", status: "running", detail: "进行" }, { label: "三", status: "skipped" }, { label: "四", status: "bogus" }, null] },
      { type: "progress" },
      { type: "approval", title: "批", fields: [{ label: "金额", value: 1 }], note: "看清楚" }, { type: "approval", fields: "坏" },
      { type: "kv", title: "键值", items: [{ label: "a", value: { b: 1 } }] }, { type: "kv" },
      { type: "callout", tone: "warn", title: "注意", text: "小心" }, { type: "callout", text: "默认" },
      { type: "weird", title: "怪" }, { type: "" },
    ];
    r(<div>{blocks.map((b, i) => <Card key={i} b={b as never} ctx={{ files, raw: false }} />)}</div>);
    expect(screen.getByText("粗体")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /标题/ })).toHaveAttribute("href", "https://x.com/a");
    expect(screen.getByText("2 行")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /长摘要/ }));
    await userEvent.click(screen.getByRole("button", { name: /^摘要/ }));
    const unk = screen.getAllByRole("button", { name: /当前版本还不认识/ });
    await userEvent.click(unk[0] as HTMLElement);
    expect(screen.getByText(/"type": "weird"/)).toBeInTheDocument();
    await userEvent.click(unk[0] as HTMLElement);
    expect(screen.getByText("1/5")).toBeInTheDocument();
  });
});

describe("Markdown / 代码块", () => {
  it("块级与行内、原文模式、代码块复制与高亮、未闭合围栏", async () => {
    const md = "# 标题\n\n段落 **粗** *斜* `码` [链](https://a.b) [坏链](javascript:x) ~~删~~\n\n- a\n  - b\n1. c\n\n> 引用\n\n---\n\n| a | b |\n|:-|-:|\n| 1 | 2 |\n\n```py\nprint(1)\n```\n\n```\n未闭合";
    const { rerender } = r(<Markdown text={md} />);
    expect(screen.getByRole("heading", { name: "标题" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "链" })).toHaveAttribute("href", "https://a.b/");
    await waitFor(() => expect(document.querySelector(".hljs-built_in, .hljs-keyword, [class^=hljs]")).toBeTruthy());
    const btns = screen.getAllByRole("button", { name: /复制/ });
    (document as unknown as { execCommand: () => boolean }).execCommand = () => true;
    await userEvent.click(btns[0] as HTMLElement);
    rerender(<W><Markdown text={md} raw /></W>);
    expect(screen.getByText(/# 标题/)).toBeInTheDocument();
    rerender(<W><CodeBlock code={"x\n".repeat(40)} lang="" title="长代码" /></W>);
    const more = screen.queryByRole("button", { name: /展开|收起/ });
    if (more) await userEvent.click(more);
  });
});

describe("附件", () => {
  it("单图、多图网格 +N、文件卡（pdf/文本可预览、二进制只下载）、坏图", async () => {
    const files = [F({ id: "a" }), F({ id: "b" }), F({ id: "c" }), F({ id: "d" }), F({ id: "e" }), F({ id: "p", name: "x.pdf", kind: "pdf", mime: "application/pdf", meta: { pages: 3 } }),
      F({ id: "t", name: "x.py", kind: "text", mime: "text/x-python" }), F({ id: "z", name: "x.zip", kind: "binary", mime: "" }), F({ id: "bad", name: "坏.png", kind: "image", meta: { w: 0, h: 0 }, status: "broken" })];
    r(<Attachments files={files} />);
    expect(screen.getByText((_, el) => el?.tagName === "SPAN" && /^\+\d$/.test(el.textContent ?? ""))).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "查看图片 a.png" }));
    expect(useUI.getState().preview?.index).toBe(0);
    await userEvent.click(screen.getAllByRole("button", { name: "预览" })[0] as HTMLElement);
    expect(screen.getByText(/PDF · 3 页/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "下载 x.zip" })).toBeInTheDocument();
    const img = document.querySelector('img[alt="a.png"]') as HTMLImageElement;
    fireEvent.error(img);
    expect(screen.getAllByText("图片无法显示").length).toBeGreaterThan(0);
  });
  it("一张大图带图注", () => {
    r(<Attachments files={[F({ id: "one", caption: "图注一", meta: { w: 10, h: 5 } })]} />);
    expect(screen.getByText("图注一")).toBeInTheDocument();
    r(<Thumb f={F({ id: "two" })} onOpen={() => undefined} big />);
  });
});

describe("决策卡各态", () => {
  const d = { qid: "q1", question: "选吗？", options: [{ id: "ok", label: "批准" }, { id: "no", label: "驳回", detail: "说明" }], allow_text: true, expires_at: null, from: "", style: "", fields: [] };
  it("打开：选项 / 自由输入提交；有效期；需批准卡主按钮", async () => {
    const t = task({ id: "t1" });
    const { rerender } = r(<DecisionCard thread="t1" turn={t} d={{ ...d, expires_at: new Date(Date.now() + 3600e3).toISOString() }} state={null} at="x" from="hatch" />);
    expect(screen.getByText(/前有效（还剩/)).toBeInTheDocument();
    await userEvent.type(screen.getByRole("textbox", { name: "自由输入你的决定" }), "我的决定");
    await userEvent.click(screen.getByRole("button", { name: "提交自由输入" }));
    await waitFor(() => expect(srv.posts(/\/decide$/)).toHaveLength(1));
    expect(srv.posts(/\/decide$/)[0]!.body).toMatchObject({ qid: "q1", option_id: null, text: "我的决定" });
    rerender(<W><DecisionCard thread="t1" turn={t} d={{ ...d, style: "approval", fields: [{ label: "金额", value: "¥1" }] }} state={null} at="x" from="hatch" pinned /></W>);
    expect(screen.getByRole("group", { name: /需要你批准/ })).toHaveAttribute("data-pinned", "true");
    await userEvent.click(screen.getByRole("button", { name: "批准" }));
    await waitFor(() => expect(srv.posts(/\/decide$/)).toHaveLength(2));
  });
  it("已答 / 已关闭（原因）/ 已过期（截止时间）/ 轮次取消", () => {
    const t = task({ id: "t1" });
    const { rerender } = r(<DecisionCard thread="t1" turn={t} d={d} state={{ status: "answered", option_id: "no", label: "驳回", follow_up_turn_id: "x" }} at="x" from="m" />);
    expect(screen.getByText(/已答：驳回 · 已让机器继续/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /批准/ })).toBeDisabled();
    rerender(<W><DecisionCard thread="t1" turn={t} d={d} state={{ status: "answered", text: "自由" }} at="x" from="m" /></W>);
    expect(screen.getByText(/已答：自由/)).toBeInTheDocument();
    rerender(<W><DecisionCard thread="t1" turn={t} d={d} state={{ status: "closed" }} reason="轮次已取消" at="x" from="m" /></W>);
    expect(screen.getByText(/已关闭，不能再选/)).toBeInTheDocument();
    rerender(<W><DecisionCard thread="t1" turn={t} d={d} state={{ status: "expired", expires_at: "2026-11-06T05:00:00Z" }} at="x" from="m" /></W>);
    expect(screen.getByText(/已过期（\d\d:\d\d 截止），不能再选/)).toBeInTheDocument();
    rerender(<W><DecisionCard thread="t1" turn={t} d={d} state={{ status: "expired" }} at="x" from="m" /></W>);
    expect(screen.getByText("已过期，不能再选")).toBeInTheDocument();
    rerender(<W><DecisionCard thread="t1" turn={task({ id: "t1", status: "cancelled" })} d={d} state={null} at="x" from="m" /></W>);
    expect(screen.getByText(/已关闭，不能再选：本轮已取消/)).toBeInTheDocument();
  });
  it("指引行：去作答", async () => {
    const j = vi.fn();
    r(<DecisionRef d={d} onJump={j} />);
    await userEvent.click(screen.getByRole("button", { name: "去作答" }));
    expect(j).toHaveBeenCalled();
  });
});

describe("对话框", () => {
  it("别名：保存 / 清除 / 取消", async () => {
    const close = vi.fn();
    r(<AliasDialog m={machine({ id: "hatch", alias: "旧" })} onClose={close} />);
    const box = screen.getByRole("textbox", { name: "别名" });
    await userEvent.clear(box);
    await userEvent.type(box, "新别名");
    await userEvent.click(screen.getByRole("button", { name: "保存" }));
    await waitFor(() => expect(srv.posts(/\/prefs$/)[0]!.body).toEqual({ alias: "新别名" }));
    await userEvent.click(screen.getByRole("button", { name: "清除别名" }));
    await userEvent.click(screen.getByRole("button", { name: "取消" }));
    expect(close).toHaveBeenCalledTimes(3);
  });
  it("令牌：生成（测试替身服务端）→ 显示一次、复制；失败提示；重置文案", async () => {
    const close = vi.fn();
    (document as unknown as { execCommand: () => boolean }).execCommand = () => true;
    const { rerender } = r(<TokenDialog m={machine({ id: "new-box", registered: false })} onClose={close} />);
    await userEvent.click(screen.getByRole("button", { name: "生成令牌" }));
    expect(await screen.findByText("tok-xyz-123")).toBeInTheDocument();
    for (const b of screen.getAllByRole("button", { name: "复制" })) await userEvent.click(b);
    await userEvent.click(screen.getByRole("button", { name: "我已保存好" }));
    rerender(<W><TokenDialog m={machine({ id: "hatch", registered: true })} onClose={close} /></W>);
    srv.fail["/machines"] = { status: 500, times: 1 };
    await userEvent.click(screen.getByRole("button", { name: "重置令牌" }));
    expect(await screen.findByText(/生成令牌失败/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "取消" }));
  });
  it("确认框：输入匹配才能确认、单选、Esc 取消、新确认顶掉旧的", async () => {
    r(<span />);
    let p = confirm({ title: "删？", input: { label: "输入 abc", expect: "abc" } });
    const ok = await screen.findByRole("button", { name: "确定" });
    expect(ok).toBeDisabled();
    await userEvent.type(screen.getByRole("textbox"), "abc");
    await userEvent.click(ok);
    expect(await p).toBe(true);
    p = confirm({ title: "选", choice: { label: "怎么办", options: [{ id: "a", label: "甲" }, { id: "b", label: "乙" }], value: "a" } });
    await userEvent.click(await screen.findByRole("radio", { name: "乙" }));
    await userEvent.click(screen.getByRole("button", { name: "确定" }));
    expect(await p).toEqual({ choice: "b" });
    p = confirm({ title: "一" });
    const p2 = confirm({ title: "二" });
    expect(await p).toBe(false);
    await screen.findByText("二");
    await userEvent.keyboard("{Escape}");
    expect(await p2).toBe(false);
  });
  it("手动复制框：复制后关闭、重新全选", async () => {
    Object.defineProperty(window, "isSecureContext", { value: false, configurable: true });
    (document as unknown as { execCommand: () => boolean }).execCommand = () => false;
    r(<span />);
    await act(async () => { await copyText("要复制的", "标签"); });
    const ta = await screen.findByRole("textbox", { name: "要复制的内容" });
    await userEvent.click(screen.getByRole("button", { name: "重新全选" }));
    fireEvent.copy(ta);
    await waitFor(() => expect(useUI.getState().manualCopy).toBeNull());
    await act(async () => { await copyText("再来"); });
    await screen.findByRole("textbox", { name: "要复制的内容" });
    await userEvent.click(screen.getAllByRole("button", { name: "关闭" })[0] as HTMLElement);
  });
});

describe("手势", () => {
  function Row() {
    const sw = useSwipe();
    return <div {...sw.bind} style={sw.style} data-testid="row" data-open={sw.open}><a href="#x" onClick={sw.guard}>行</a><button type="button" onClick={sw.close}>收</button></div>;
  }
  function List({ onR }: { onR: () => Promise<void> }) {
    const ref = useRef<HTMLDivElement>(null);
    const p = usePullRefresh(ref, onR);
    return <div ref={ref} {...p.bind} data-testid="list">{p.indicator}<span>内容</span></div>;
  }
  const t = (x: number, y: number) => ({ touches: [{ clientX: x, clientY: y }] });
  it("左滑展开 / 竖滑不动 / 点击只收起", () => {
    r(<Row />);
    const row = screen.getByTestId("row");
    fireEvent.touchStart(row, t(300, 10));
    fireEvent.touchMove(row, t(200, 12));
    fireEvent.touchMove(row, t(100, 12));
    fireEvent.touchEnd(row);
    expect(row.dataset.open).toBe("true");
    fireEvent.click(screen.getByText("行"));
    expect(row.dataset.open).toBe("false");
    fireEvent.touchStart(row, t(300, 10));
    fireEvent.touchMove(row, t(302, 100));
    fireEvent.touchEnd(row);
    fireEvent.touchMove(row, { touches: [] });
    fireEvent.touchStart(row, { touches: [] });
    fireEvent.click(screen.getByText("行"));
    fireEvent.touchStart(row, t(300, 10));
    fireEvent.touchMove(row, t(280, 10));
    fireEvent.touchEnd(row);
    fireEvent.click(screen.getByText("收"));
  });
  it("下拉刷新：够深才刷新", async () => {
    const onR = vi.fn(async () => undefined);
    r(<List onR={onR} />);
    const l = screen.getByTestId("list");
    fireEvent.touchStart(l, t(10, 10));
    fireEvent.touchMove(l, t(10, 60));
    expect(screen.getByText("下拉刷新")).toBeInTheDocument();
    fireEvent.touchEnd(l);
    expect(onR).not.toHaveBeenCalled();
    fireEvent.touchStart(l, t(10, 10));
    fireEvent.touchMove(l, t(10, 5));
    fireEvent.touchMove(l, t(10, 300));
    expect(screen.getByText("松开刷新")).toBeInTheDocument();
    fireEvent.touchEnd(l);
    await waitFor(() => expect(onR).toHaveBeenCalledTimes(1));
    fireEvent.touchEnd(l);
    fireEvent.touchMove(l, { touches: [] });
    void within;
  });
});
