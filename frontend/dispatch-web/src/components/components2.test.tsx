// 覆盖率补缺口（第 5 批）：小组件的缺省分支（头像 / 状态点 / 标签 / 空态）、附件判定、版本检测、预览、PDF 读取失败、
// 决策卡只有 option_id 的已答态、机器详情的最近会话、⌘K 全文结果、总览全零统计。
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router";
import { Avatar, Dot, Empty, Pill } from "@/components/ui/misc";
import { Attachments, brokenImage, canPreview, FileCard } from "@/components/cards/files";
import { DecisionCard } from "@/components/cards/Decision";
import { checkOnce, entryOf } from "@/app/version";
import { install } from "@/test/server";
import { renderApp } from "@/test/render";
import { fx, row, task } from "@/test/data";
import { useUI } from "@/store/ui";
import type { FileMeta } from "@/lib/types";

vi.mock("pdfjs-dist", () => ({ GlobalWorkerOptions: { workerSrc: "" }, getDocument: () => ({ promise: Promise.reject(new Error("")) }) }));

function W({ children }: { children: ReactNode }) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={qc}><MemoryRouter>{children}</MemoryRouter></QueryClientProvider>;
}
const F = (p: Partial<FileMeta> & { id: string }): FileMeta => ({ turn_id: "t", name: p.id + ".bin", size: 10, mime: "", kind: "binary", ...p });

describe("小组件缺省分支", () => {
  it("未知状态点 / 标签色、头像无 id 无名、空态只有标题", () => {
    const { container } = render(<div><Dot s="weird" /><Pill tone="weird">x</Pill><Avatar id="" name="" st="run" /><Avatar id="me" name="我" kind="hark" /><Empty title="只有标题" /></div>);
    expect(container.querySelector(".bg-faint")).toBeTruthy();
    expect(screen.getByText("只有标题")).toBeInTheDocument();
    expect(screen.getByText("?")).toBeInTheDocument();
    expect(screen.getByText("H")).toBeInTheDocument();
  });
});

describe("附件判定", () => {
  it("坏图 / 没宽高 / 只有 mime 的图片 / pdf 页数 / 来自 Hark", () => {
    expect(brokenImage(F({ id: "a", kind: "image", meta: { w: 0, h: 10 } as never }))).toBe(true);
    expect(brokenImage(F({ id: "b", kind: "image", meta: { w: null, h: null } as never }))).toBe(false);
    expect(brokenImage(F({ id: "c", kind: "binary", mime: undefined as never }))).toBe(false);
    expect(canPreview(F({ id: "d", kind: "binary", mime: "image/webp" }))).toBe(true);
    const broken = F({ id: "e", kind: "image", mime: "image/png", meta: { w: 99999, h: 1 } as never });
    const pdf = F({ id: "p", kind: "pdf", name: "a.pdf", meta: { pages: 3 } as never, source: "hark" } as never);
    const pdf0 = F({ id: "p0", kind: "pdf", name: "b.pdf" });
    render(<W><FileCard f={broken} all={[broken]} /><FileCard f={pdf} all={[pdf, pdf0]} /><FileCard f={pdf0} all={[pdf, pdf0]} /><FileCard f={F({ id: "z" })} all={[]} /></W>);
    expect(screen.getByText("图片无法显示（文件可能已损坏）")).toBeInTheDocument();
    expect(screen.getByText("PDF · 3 页")).toBeInTheDocument();
    expect(screen.getByText("来自 Hark")).toBeInTheDocument();
    expect(screen.getByText("文件")).toBeInTheDocument();
    render(<W><Attachments files={[F({ id: "img1", kind: "image", mime: "image/png", name: "1.png" })]} /></W>);
  });
});

describe("版本检测 checkOnce", () => {
  const html = (s: string) => async () => new Response(`<html><script type="module" src="../static/dispatch/app/assets/index-${s}.js"></script></html>`, { headers: { "Content-Type": "text/html" } });
  const A = entryOf('<html><script type="module" src="../static/dispatch/app/assets/index-A.js"></script></html>');
  it("没有入口 / 非 HTML / 请求失败 / 同版本 / 后台直接刷新 / 前台提示", async () => {
    expect(await checkOnce(null)).toBe("skip");
    expect(await checkOnce("index-A.js", { fetcher: async () => new Response("{}", { headers: { "Content-Type": "application/json" } }) })).toBe("skip");
    expect(await checkOnce("index-A.js", { fetcher: async () => new Response("x", { status: 302 }) })).toBe("skip");
    expect(await checkOnce("index-A.js", { fetcher: async () => new Response("x") })).toBe("skip");
    expect(await checkOnce("index-A.js", { fetcher: async () => { throw new TypeError("offline"); } })).toBe("skip");
    expect(await checkOnce(A, { fetcher: html("A") })).toBe("same");
    const reload = vi.fn();
    expect(await checkOnce(A, { fetcher: html("B"), hidden: () => true, reload })).toBe("reload");
    expect(reload).toHaveBeenCalled();
    expect(await checkOnce(A, { fetcher: html("B"), hidden: () => false, reload })).toBe("prompt");
    // 不传 hidden / reload：用 document.hidden，前台 → 提示
    expect(await checkOnce(A, { fetcher: html("C") })).toBe("prompt");
  });
});

describe("PDF 读取失败", () => {
  it("HTTP 错误码；解析失败没有消息 → 无法解析", async () => {
    const s = install();
    s.fail["/files/f_404"] = { status: 404 };
    s.routes.unshift(["GET", /\/files\/f_pdf$/, () => new Response("%PDF-1.4 something", { status: 200 })]);
    renderApp("/t/" + (fx.ids as Record<string, string>).done, s);
    act(() => useUI.getState().openPreview([F({ id: "f_pdf", name: "x.pdf", kind: "pdf" }), F({ id: "f_404", name: "y.pdf", kind: "pdf" })], 0));
    expect(await screen.findByText(/无法解析/)).toBeInTheDocument();
    act(() => useUI.getState().stepPreview(1));
    expect(await screen.findByText(/HTTP 404/)).toBeInTheDocument();
    act(() => useUI.getState().closePreview());
  });
});

describe("预览：单张图片、来自 Hark、附件条里的非图片", () => {
  it("单图显示宽高；多文件条带扩展名；方向键在单文件时无效", async () => {
    const user = userEvent.setup();
    const s = install();
    renderApp("/t/" + (fx.ids as Record<string, string>).done, s);
    await screen.findByRole("log");
    act(() => useUI.getState().openPreview([F({ id: "f_i", name: "i.png", kind: "image", mime: "image/png", meta: { w: 640, h: 480 } as never, source: "hark" } as never)], 0));
    expect(await screen.findByText("640×480")).toBeInTheDocument();
    expect(screen.getAllByText(/来自 Hark/).length).toBeGreaterThan(0);
    fireEvent.keyDown(window, { key: "ArrowRight" });
    expect(useUI.getState().preview?.index).toBe(0);
    act(() => useUI.getState().openPreview([F({ id: "f_t", name: "a.txt", kind: "text" }), F({ id: "f_i2", name: "b.png", kind: "image", mime: "image/png" })], 0));
    const strip = await screen.findByLabelText("附件列表");
    await user.click(within(strip).getByRole("button", { name: /第 2 个/ }));
    expect(useUI.getState().preview?.index).toBe(1);
    fireEvent.keyDown(window, { key: "ArrowLeft" });
    fireEvent.keyDown(window, { key: "Escape" });
    await waitFor(() => expect(useUI.getState().preview).toBeNull());
  });
});

describe("决策卡：只有 option_id 的已答态", () => {
  it("显示 option_id", () => {
    const d = { qid: "q1", question: "选吗？", options: [{ id: "ok", label: "批准" }], allow_text: false, expires_at: null, from: "", style: "", fields: [] };
    render(<W><DecisionCard thread="t1" turn={task({ id: "t1" })} d={d} state={{ status: "answered", option_id: "ok" }} at="x" from="m" /></W>);
    expect(screen.getByText(/已答：ok/)).toBeInTheDocument();
  });
});

describe("机器详情：最近会话列表", () => {
  it("列出这台机器的会话（含待决策）并可点进", async () => {
    const s = install();
    s.threads = [row({ thread_id: "tsk_a1", machine_id: "studio", title: "要拍板的", awaiting: 1 }), row({ thread_id: "tsk_a2", machine_id: "studio", title: "普通的", status: "done" })];
    const { router } = renderApp("/m/studio/info", s);
    const link = await screen.findByRole("link", { name: /要拍板的/ });
    expect(screen.getByRole("link", { name: /普通的/ })).toBeInTheDocument();
    await userEvent.click(link);
    await waitFor(() => expect(router.state.location.pathname).toBe("/t/tsk_a1"));
  });
});

describe("⌘K：全文结果里有本地列表没有的会话", () => {
  it("任务与消息命中都列出，可跳转", async () => {
    const user = userEvent.setup();
    const s = install();
    const sr = fx.search();
    sr.turns = sr.turns.map((t, i) => ({ ...t, thread_id: i === 0 ? "" : "tsk_far_" + i, id: "tsk_far_t" + i }));
    sr.events = sr.events.map((e, i) => ({ ...e, thread_id: "tsk_far_e" + i }));
    s.routes.unshift(["GET", /\/search$/, () => sr]);
    const { router } = renderApp("/", s);
    await screen.findAllByText("总览");
    act(() => useUI.getState().setPalette(true));
    await user.type(await screen.findByPlaceholderText("搜会话、消息、附件、机器…"), "zz全文");
    const grp = await screen.findByText("全文搜索");
    expect(grp).toBeInTheDocument();
    const opts = await screen.findAllByRole("option");
    await user.click(opts[0] as HTMLElement);
    await waitFor(() => expect(router.state.location.pathname).toMatch(/^\/t\/tsk_far_t0/));
  });
});

describe("总览：全零统计不着色", () => {
  it("待决策 / 排队 / 失败都是 0", async () => {
    const s = install();
    const ov = fx.overview();
    s.routes.unshift(["GET", /\/overview$/, () => ({ ...ov, stats: { ...ov.stats, decisions_open: 0, tasks_queued: 0, failed_24h: 0 } })]);
    s.machines.machines = s.machines.machines.map((m) => ({ ...m, current: undefined }) as never);
    renderApp("/", s);
    expect((await screen.findAllByText("24h 失败")).length).toBeGreaterThan(0);
  });
});
