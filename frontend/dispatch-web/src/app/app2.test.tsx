// 应用 UI 路径：会话列表、机器列表、⌘K、会话页菜单、新会话、手机单栏、预览（pdf.js 用替身）、入口（旧版 ?ui=classic）。
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { renderApp } from "@/test/render";
import { install } from "@/test/server";
import { fx, row } from "@/test/data";
import { useUI } from "@/store/ui";
import { classicHtml, legacyHash, start } from "@/main";
import type { FileMeta } from "@/lib/types";

vi.mock("pdfjs-dist", () => ({
  GlobalWorkerOptions: { workerSrc: "" },
  getDocument: ({ data }: { data: Uint8Array }) => ({
    promise: data.length < 4 ? Promise.reject(new Error("坏 PDF")) : Promise.resolve({
      numPages: 3, destroy: async () => undefined,
      getPage: async () => ({ getViewport: ({ scale }: { scale: number }) => ({ width: 300 * scale, height: 400 * scale }), render: () => ({ promise: Promise.resolve(), cancel: () => undefined }) }),
    }),
  }),
}));

const ids = fx.ids as Record<string, string>;
const files = ids.files as unknown as Record<string, string>;
beforeEach(() => { (globalThis as { __mobile?: boolean }).__mobile = false; });

describe("会话列表", () => {
  it("筛选、搜索、按机器分组、看已关闭/已删除、行菜单（置顶 / 改标题 / 关闭 / 删除 / 恢复）", async () => {
    const user = userEvent.setup();
    const { srv } = renderApp("/all");
    const list = await screen.findByRole("region", { name: "会话列表" }).catch(() => screen.getAllByLabelText("会话列表")[0] as HTMLElement);
    await user.type(within(list).getByRole("textbox", { name: "搜会话" }), "续费");
    await user.clear(within(list).getByRole("textbox", { name: "搜会话" }));
    await user.click(within(list).getByRole("button", { name: "按机器分组" }));
    await user.click(within(list).getByRole("button", { name: "平铺列表" }));
    await user.click(within(list).getByRole("button", { name: "刷新" }));
    await user.click(within(list).getByRole("button", { name: "显示已关闭 / 已删除的会话" }));
    await user.click(await within(list).findByRole("button", { name: "隐藏已关闭 / 已删除" }));
    const menus = within(list).getAllByRole("button", { name: /^会话 .* 的操作$/ });
    await user.click(menus[0] as HTMLElement);
    await user.click(await screen.findByRole("menuitem", { name: /置顶/ }));
    await waitFor(() => expect(srv.posts(/\/meta$/).length).toBeGreaterThan(0));
    await user.click(within(list).getAllByRole("button", { name: /^会话 .* 的操作$/ })[0] as HTMLElement);
    await user.click(await screen.findByRole("menuitem", { name: "改标题" }));
    const dlg = await screen.findByRole("dialog");
    const box = within(dlg).getByRole("textbox");
    await user.clear(box);
    await user.type(box, "新的标题");
    await user.click(within(dlg).getByRole("button", { name: "保存" }));
    await waitFor(() => expect(srv.posts(/\/meta$/).some((c) => c.body?.title === "新的标题")).toBe(true));
    await user.click(within(list).getAllByRole("button", { name: /^会话 .* 的操作$/ })[0] as HTMLElement);
    await user.click(await screen.findByRole("menuitem", { name: "关闭" }));
    await waitFor(() => expect(srv.posts(/\/archive$/)).toHaveLength(1));
  });

  it("右键菜单：会话行右键弹出与 ⋯ 相同的操作项，点删除真走删除流", async () => {
    const user = userEvent.setup();
    const { srv } = renderApp("/all");
    const list = (await screen.findAllByLabelText("会话列表"))[0] as HTMLElement;
    const rowEl = await waitFor(() => {
      const el = list.querySelector("[data-row]");
      if (!el) throw new Error("row not ready");
      return el as HTMLElement;
    });
    fireEvent.contextMenu(rowEl);
    expect(await screen.findByRole("menuitem", { name: /置顶/ })).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: "改标题" })).toBeInTheDocument();
    await user.click(screen.getByRole("menuitem", { name: "删除" }));
    // 删除确认弹窗出现并确认 → 后端收到 delete
    const dlg = await screen.findByRole("dialog", { name: /删除这个会话/ });
    await user.click(within(dlg).getByRole("button", { name: "删除" }));
    await waitFor(() => expect(srv.posts(/\/delete$/).length).toBeGreaterThan(0));
  });

  it("已关闭 / 已删除分区：重开、恢复", async () => {
    const user = userEvent.setup();
    const s = install();
    s.threadsAll = [...s.threadsAll, row({ thread_id: "tsk_arch1", title: "关掉的", archived: true, bucket: "closed" }), row({ thread_id: "tsk_del1", title: "删掉的", deleted: true, restorable: true })];
    renderApp("/all", s);
    const list = (await screen.findAllByLabelText("会话列表"))[0] as HTMLElement;
    await user.click(await within(list).findByRole("button", { name: "显示已关闭 / 已删除的会话" }));
    await user.click(await within(list).findByRole("button", { name: /^已删除/ }));
    const arch = await within(list).findByRole("link", { name: /关掉的/ });
    expect(arch).toBeInTheDocument();
    await user.click(within(list).getByRole("button", { name: "会话 关掉的 的操作" }));
    await user.click(await screen.findByRole("menuitem", { name: "重开" }));
    await user.click(within(list).getByRole("button", { name: "会话 删掉的 的操作" }));
    await user.click(await screen.findByRole("menuitem", { name: "恢复" }));
    await waitFor(() => expect(s.posts(/\/restore$/)).toHaveLength(1));
  });
});

describe("机器列表", () => {
  it("右键菜单：机器行右键弹出与 ⋯ 相同的操作项", async () => {
    renderApp("/");
    const nav = (await screen.findAllByRole("complementary", { name: "导航" }))[0] as HTMLElement;
    const rowEl = await waitFor(() => {
      const el = nav.querySelector("[data-mrow]");
      if (!el) throw new Error("machine row not ready");
      return el as HTMLElement;
    });
    fireEvent.contextMenu(rowEl);
    expect(await screen.findByRole("menuitem", { name: "机器详情" })).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: /置顶|取消置顶/ })).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: /令牌/ })).toBeInTheDocument();
  });

  it("范围切换、搜索、置顶 / 静音 / 别名 / 新会话 / 详情 / 令牌 / 移除菜单、Alt+↑↓ 排序、拖拽排序、已移除里恢复", async () => {
    const user = userEvent.setup();
    const s = install();
    s.machines.removed = [{ ...s.machines.machines[0]!, id: "gone-box", display_name: "gone-box", removed_at: "x" }];
    const { router } = renderApp("/", s);
    const nav = (await screen.findAllByRole("complementary", { name: "导航" }))[0] as HTMLElement;
    await within(nav).findAllByRole("link", { name: /hatch|主力机/ });
    const lists = within(nav).getAllByLabelText("机器列表");
    const full = lists[lists.length - 1] as HTMLElement;
    await user.click(within(nav).getAllByRole("tab", { name: /全部/ })[0] as HTMLElement);
    await user.click(within(nav).getAllByRole("tab", { name: /可派发/ })[0] as HTMLElement);
    const search = within(nav).getAllByRole("textbox", { name: "搜机器" })[0] as HTMLElement;
    await user.type(search, "没有这台");
    expect(within(full).getByText("没有匹配的机器")).toBeInTheDocument();
    await user.clear(search);
    const ops = await within(full).findAllByRole("button", { name: /的操作$/ });
    for (const item of [/置顶/, /静音/, /^机器详情$/]) {
      await user.click(within(full).getAllByRole("button", { name: /的操作$/ })[0] as HTMLElement);
      await user.click(await screen.findByRole("menuitem", { name: item }));
    }
    await waitFor(() => expect(router.state.location.pathname).toMatch(/\/info$/));
    await user.click(within(full).getAllByRole("button", { name: /的操作$/ })[0] as HTMLElement);
    await user.click(await screen.findByRole("menuitem", { name: /别名/ }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "取消" }));
    await user.click(within(full).getAllByRole("button", { name: /的操作$/ })[0] as HTMLElement);
    await user.click(await screen.findByRole("menuitem", { name: /令牌/ }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "取消" }));
    await user.click(within(full).getAllByRole("button", { name: /的操作$/ })[0] as HTMLElement);
    await user.click(await screen.findByRole("menuitem", { name: "移除机器" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "取消" }));
    // 键盘排序
    const links = within(full).getAllByRole("link");
    fireEvent.keyDown(links[1] as HTMLElement, { key: "ArrowUp", altKey: true });
    fireEvent.keyDown(links[0] as HTMLElement, { key: "ArrowUp", altKey: true });
    fireEvent.keyDown(links[0] as HTMLElement, { key: "ArrowDown", altKey: true });
    fireEvent.keyDown(links[0] as HTMLElement, { key: "x" });
    // 拖拽
    const grips = within(full).getAllByRole("button", { name: /拖动排序/ });
    fireEvent.pointerDown(grips[0] as HTMLElement, { button: 0, pointerId: 1, clientY: 0 });
    fireEvent.pointerMove(full, { pointerId: 1, clientY: 500 });
    fireEvent.pointerUp(full, { pointerId: 1 });
    fireEvent.pointerDown(grips[0] as HTMLElement, { button: 2, pointerId: 1 });
    fireEvent.pointerDown(grips[1] as HTMLElement, { button: 0, pointerId: 1, clientY: 0 });
    fireEvent.pointerMove(full, { pointerId: 1, clientY: -10 });
    fireEvent.pointerCancel(full);
    fireEvent.pointerMove(full, { pointerId: 1, clientY: 5 });
    fireEvent.pointerUp(full, { pointerId: 1 });
    await waitFor(() => expect(s.posts(/\/order$/).length).toBeGreaterThan(0));
    // 已移除
    await user.click(within(full).getByRole("button", { name: /已移除 1/ }));
    await user.click(within(full).getByRole("button", { name: "恢复" }));
    await waitFor(() => expect(s.posts(/gone-box\/restore$/)).toHaveLength(1));
    void ops;
  });

  it("加载失败 → 重试；没有机器", async () => {
    const s = install();
    s.fail["dispatch/machines"] = { status: 500, body: { error: "机器列表炸了" }, times: 3 };
    renderApp("/", s);
    expect((await screen.findAllByText("机器列表加载失败")).length).toBeGreaterThan(0);
    await userEvent.click(screen.getAllByRole("button", { name: "重试" })[0] as HTMLElement);
    const s2 = install();
    s2.machines = { ...s2.machines, machines: [], removed: [] };
    renderApp("/", s2);
    expect((await screen.findAllByText("还没有机器接入")).length).toBeGreaterThan(0);
  });
});

describe("⌘K", () => {
  it("本地会话 + 全文 + 机器 + 操作；选中跳转；主题 / 刷新 / 新会话 / 快捷键 / 旧版", async () => {
    const user = userEvent.setup();
    const assign = vi.fn();
    Object.defineProperty(window, "location", { configurable: true, value: { ...window.location, assign, pathname: "/dispatch/", reload: vi.fn() } });
    const { router } = renderApp("/");
    await screen.findAllByText("总览");
    for (const [q, pick] of [["磁盘", /磁盘/], ["hatch", /hatch|主力机/], ["主题", /切换主题/], ["刷新", /刷新全部/], ["新会话", /新会话…/], ["快捷", /快捷键与接入协议/], ["旧版", /旧版界面/], ["总览", /^总览/]] as const) {
      act(() => useUI.getState().setPalette(true));
      const box = await screen.findByPlaceholderText("搜会话、消息、附件、机器…");
      await user.type(box, q);
      const opts = await screen.findAllByRole("option", { name: pick });
      await user.click(opts[0] as HTMLElement);
      await waitFor(() => expect(useUI.getState().paletteOpen).toBe(false));
      act(() => useUI.getState().setHelp(false));
    }
    expect(assign).toHaveBeenCalledWith("/dispatch/?ui=classic");
    act(() => useUI.getState().setPalette(true));
    await user.type(await screen.findByPlaceholderText("搜会话、消息、附件、机器…"), "zzzz没有");
    expect(await screen.findByText(/没有结果|搜索中/)).toBeInTheDocument();
    void router;
  });
});

describe("会话页", () => {
  it("菜单：改标题 / 置顶 / Markdown 原文 / 复制整段 / 导出 / 关闭 / 重开 / 删除 / 恢复；新消息提示", async () => {
    const user = userEvent.setup();
    (document as unknown as { execCommand: () => boolean }).execCommand = () => true;
    const s = install();
    const { es } = renderApp("/t/" + ids.rich, s);
    await screen.findByRole("region", { name: /待你决定/ });
    const more = () => user.click(screen.getByRole("button", { name: "更多操作" }));
    for (const it of ["置顶", "看原文", "Markdown 渲染", "复制整段会话", "导出 Markdown", "关闭会话"]) { await more(); await user.click(await screen.findByRole("menuitem", { name: it })); }
    await more();
    await user.click(await screen.findByRole("menuitem", { name: "改标题" }));
    const dlg = await screen.findByRole("dialog", { name: "改会话标题" });
    await user.type(within(dlg).getByRole("textbox"), "x");
    await user.click(within(dlg).getByRole("button", { name: "取消" }));
    await more();
    await user.click(await screen.findByRole("menuitem", { name: "改标题" }));
    await user.click(within(await screen.findByRole("dialog", { name: "改会话标题" })).getByRole("button", { name: "保存" }));
    await more();
    await user.click(await screen.findByRole("menuitem", { name: /给 .* 开新会话/ }));
    await waitFor(() => expect(s.posts(/\/archive$/)).toHaveLength(1));
    act(() => es().emit("hello", {}));
  });

  it("已删除的会话：横幅 + 恢复；已关闭：重开；复制按钮；新消息气泡", async () => {
    const user = userEvent.setup();
    const s = install();
    s.threads = s.threads.filter((r) => r.thread_id !== ids.done);
    s.threadsAll = [row({ thread_id: ids.done as string, machine_id: "studio", title: "删了", deleted: true }), ...s.threadsAll.filter((r) => r.thread_id !== ids.done)];
    renderApp("/t/" + ids.done, s);
    expect(await screen.findByText(/这个会话已删除/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "恢复" }));
    await waitFor(() => expect(s.posts(/\/restore$/)).toHaveLength(1));
    const s2 = install();
    s2.threads = s2.threads.map((r) => (r.thread_id === ids.done ? { ...r, archived: true } : r));
    renderApp("/t/" + ids.done, s2);
    expect(await screen.findByText(/这个会话已关闭/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "重开" }));
    await waitFor(() => expect(s2.posts(/\/reopen$/)).toHaveLength(1));
    await user.click(screen.getAllByRole("button", { name: "复制整段会话" })[0] as HTMLElement);
  });

  it("输入框：Shift+Enter 换行、超长禁用、输入法选词不发送、排队中的提示", async () => {
    const user = userEvent.setup();
    const s = install();
    renderApp("/t/" + ids.queued, s);
    const box = await screen.findByRole("textbox", { name: /在这个会话里继续/ });
    // 信箱词汇迁移：排队中的这一轮不再出排队卡（连带「该机器约每 N 秒来拉一次」的说明），改成「正在处理」气泡
    expect(await screen.findByRole("status", { name: /正在处理/ })).toBeInTheDocument();
    await user.type(box, "一行{Shift>}{Enter}{/Shift}二行");
    expect((box as HTMLTextAreaElement).value).toBe("一行\n二行");
    fireEvent.compositionStart(box);
    fireEvent.keyDown(box, { key: "Enter" });
    fireEvent.compositionEnd(box);
    fireEvent.keyDown(box, { key: "Enter", keyCode: 229 });
    expect(s.posts(/\/messages$/)).toHaveLength(0);
    fireEvent.change(box, { target: { value: "长".repeat(8001) } });
    expect(screen.getByText(/上限 8000/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "发送" })).toBeDisabled();
    expect(screen.getByText(/上一条仍在排队中/)).toBeInTheDocument();
  });

  it("附件预览：图片缩放 / 拖拽 / 双击；PDF 翻页缩放；文本高亮；键盘切换、Esc 关闭、拖宽", async () => {
    const user = userEvent.setup();
    renderApp("/t/" + ids.rich);
    await user.click((await screen.findAllByRole("button", { name: /查看图片/ }))[0] as HTMLElement);
    const pv = await screen.findByRole("complementary", { name: /^预览 / });
    await user.click(within(pv).getByRole("button", { name: "放大" }));
    await user.click(within(pv).getByRole("button", { name: "放大" }));
    const img = pv.querySelector("img") as HTMLImageElement;
    const area = img.parentElement as HTMLElement;
    fireEvent.pointerDown(area, { pointerId: 1, clientX: 0, clientY: 0 });
    fireEvent.pointerMove(area, { pointerId: 1, clientX: 20, clientY: 20 });
    fireEvent.pointerDown(area, { pointerId: 2, clientX: 100, clientY: 100 });
    fireEvent.pointerMove(area, { pointerId: 2, clientX: 200, clientY: 200 });
    fireEvent.pointerUp(area, { pointerId: 2 });
    fireEvent.pointerUp(area, { pointerId: 1 });
    fireEvent.pointerMove(area, { pointerId: 3, clientX: 1, clientY: 1 });
    fireEvent.wheel(area, { deltaY: -1 });
    fireEvent.wheel(area, { deltaY: 1 });
    fireEvent.doubleClick(area);
    fireEvent.doubleClick(area);
    await user.click(within(pv).getByRole("button", { name: "缩小" }));
    await user.click(within(pv).getByRole("button", { name: "重置缩放" }));
    fireEvent.error(img);
    expect(await within(pv).findByText("图片无法显示")).toBeInTheDocument();
    const sep = within(pv).getByRole("separator");
    fireEvent.keyDown(sep, { key: "ArrowLeft" });
    fireEvent.keyDown(sep, { key: "ArrowRight" });
    fireEvent.pointerDown(sep, { clientX: 100, pointerId: 1 });
    fireEvent.pointerMove(sep, { clientX: 50, pointerId: 1 });
    fireEvent.pointerUp(sep);
    fireEvent.pointerMove(sep, { clientX: 10 });
    // 切到各个附件
    const strip = within(pv).getByLabelText("附件列表");
    for (const b of within(strip).getAllByRole("button")) await user.click(b);
    fireEvent.keyDown(window, { key: "ArrowRight" });
    fireEvent.keyDown(window, { key: "ArrowLeft" });
    await user.click(within(strip).getByRole("button", { name: /\.pdf$/ }));
    const pg = await within(pv).findByRole("spinbutton", { name: "页码" });
    for (const n of ["下一页", "下一页", "上一页", "放大", "缩小"]) await user.click(within(pv).getByRole("button", { name: n }));
    fireEvent.change(pg, { target: { value: "3" } });
    fireEvent.change(pg, { target: { value: "9" } });
    expect(within(pv).getByRole("button", { name: "下一页" })).toBeDisabled();
    await user.click(within(strip).getByRole("button", { name: /\.json$/ }));
    await user.click(within(strip).getByRole("button", { name: /\.md$/ }));
    await user.click(within(strip).getByRole("button", { name: /\.py$/ }));
    await user.click(within(pv).getByRole("button", { name: /上一个/ }));
    await user.click(within(pv).getByRole("button", { name: /下一个/ }));
    fireEvent.keyDown(window, { key: "Escape" });
    await waitFor(() => expect(useUI.getState().preview).toBeNull());
    void files;
  });

  it("预览：不能预览的类型、读取失败、坏 PDF、手机抽屉下滑关闭", async () => {
    const s = install();
    s.routes.unshift(["GET", /\/files\/f_bad$/, () => new Response("x", { status: 200 })]);
    s.fail["/files/f_err"] = { status: 500, body: { error: "读不了" } };
    (globalThis as { __mobile?: boolean }).__mobile = true;
    renderApp("/t/" + ids.done, s);
    const F = (p: Partial<FileMeta> & { id: string }) => ({ turn_id: "t", name: "x", size: 1, mime: "", kind: "binary", ...p }) as FileMeta;
    act(() => useUI.getState().openPreview([F({ id: "f_zip", name: "a.zip" }), F({ id: "f_err", name: "b.txt", kind: "text" }), F({ id: "f_bad", name: "c.pdf", kind: "pdf" })], 0));
    const dlg = await screen.findByRole("dialog", { name: /预览 a\.zip/ });
    expect(within(dlg).getByText("这种文件不能预览")).toBeInTheDocument();
    act(() => useUI.getState().stepPreview(1));
    expect(await screen.findByText("读取失败")).toBeInTheDocument();
    act(() => useUI.getState().stepPreview(1));
    expect((await screen.findAllByText(/坏 PDF|无法/)).length).toBeGreaterThan(0);
    const head = screen.getByRole("dialog").querySelector("header") as HTMLElement;
    fireEvent.touchStart(head, { touches: [{ clientY: 10 }] });
    fireEvent.touchMove(head, { touches: [{ clientY: 200 }] });
    fireEvent.touchEnd(head);
    await waitFor(() => expect(useUI.getState().preview).toBeNull());
    (globalThis as { __mobile?: boolean }).__mobile = false;
  });
});

describe("新会话", () => {
  it("未接入的机器：生成令牌入口；不存在的机器；创建失败可重试 / 丢弃", async () => {
    const user = userEvent.setup();
    const s = install();
    s.machines.machines.push({ ...s.machines.machines[0]!, id: "raw-box", display_name: "raw-box", registered: false, heartbeat_live: false });
    const r1 = renderApp("/m/raw-box/new", s);
    expect(await screen.findByText("raw-box 还没接入")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "生成令牌" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "取消" }));
    r1.unmount();
    const r2 = renderApp("/m/nope-box/new", install());
    expect(await screen.findByText("机器不存在")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "回总览" }));
    r2.unmount();
    const s3 = install();
    let fails = 1;
    s3.routes.unshift(["POST", /\/threads$/, () => fails-- > 0
      ? new Response(JSON.stringify({ error: "建不了" }), { status: 500, headers: { "Content-Type": "application/json" } })
      : { thread_id: "thr_new000000001", turn_id: "tsk_new000000001", id: "tsk_new000000001", machine_id: "studio", title: "", status: "queued" }]);
    renderApp("/m/studio/new", s3);
    const box = await screen.findByRole("textbox", { name: /给 .* 发消息/ });
    await user.type(box, "做点事{Enter}");
    expect(await screen.findByText(/发送失败：建不了/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /重试/ }));
    await waitFor(() => expect(s3.posts(/\/threads$/)).toHaveLength(2));
  });
});

describe("手机单栏", () => {
  it("首页 / 全部会话 / 机器会话列表（新会话按钮）/ 会话页返回", async () => {
    (globalThis as { __mobile?: boolean }).__mobile = true;
    const user = userEvent.setup();
    const r1 = renderApp("/");
    expect(await screen.findByRole("heading", { name: "调度" })).toBeInTheDocument();
    r1.unmount();
    const r2 = renderApp("/all");
    expect(await screen.findByRole("heading", { name: "全部会话" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "返回" }));
    r2.unmount();
    const r3 = renderApp("/m/studio");
    await user.click((await screen.findAllByRole("button", { name: "新会话" }))[0] as HTMLElement);
    await waitFor(() => expect(r3.router.state.location.pathname).toBe("/m/studio/new"));
    await user.click(screen.getByRole("button", { name: "返回" }));
    r3.unmount();
    const r4 = renderApp("/t/" + ids.done);
    await user.click(await screen.findByRole("button", { name: "返回" }));
    await waitFor(() => expect(r4.router.state.location.pathname).toMatch(/^\/m\//));
    r4.unmount();
    (globalThis as { __mobile?: boolean }).__mobile = false;
  });
});

describe("入口 main.tsx", () => {
  it("旧链接映射、旧版页面替换版本号并加「切回新版」、start 走新版 / 旧版 / 旧版失败回退", async () => {
    expect(legacyHash("?task=t1", "")).toBe("#/t/t1");
    expect(legacyHash("?m=hatch", "#")).toBe("#/m/hatch");
    expect(legacyHash("", "")).toBeNull();
    expect(legacyHash("?task=t1", "#/x")).toBeNull();
    const meta = document.createElement("meta");
    meta.name = "dsp-classic"; meta.content = "dispatch.js?v=6a1b2cc";
    document.head.appendChild(meta);
    expect(classicHtml("<script src=\"dispatch.js?v=__V__\"></script><body></body>")).toContain("dispatch.js?v=6a1b2cc");
    expect(classicHtml("<body></body>")).toContain("切回新版");
    meta.content = "dispatch.js?v=__V__c";
    expect(classicHtml("v=__V__")).toBe("v=classic");
    meta.remove();
    // 旧版：整页替换
    const doc = document.implementation.createHTMLDocument("x");
    const w = window as unknown as { __DSP_CLASSIC?: Promise<string> };
    w.__DSP_CLASSIC = Promise.resolve("<html><body><div id=classic>旧版</div></body></html>");
    expect(await start(doc)).toBe("classic");
    expect(doc.getElementById("classic")).toBeTruthy();
    // 旧版拿不到 → 清掉选择，回新版
    localStorage.setItem("dispatch-ui", "classic");
    w.__DSP_CLASSIC = Promise.reject(new Error("404"));
    const d2 = document.implementation.createHTMLDocument("y");
    expect(await start(d2)).toBe("react");
    expect(localStorage.getItem("dispatch-ui")).toBeNull();
    delete w.__DSP_CLASSIC;
  });
});
