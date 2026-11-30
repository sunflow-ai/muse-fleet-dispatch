// 整个应用的组件测试：真实路由、查询、实时层，只替换网络（假服务端 + 假 EventSource）。
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { renderApp } from "@/test/render";
import { fx } from "@/test/data";
import { useUI } from "@/store/ui";

const ids = fx.ids as Record<string, string>;
const ev = (id: number, turn_id: string, kind: string, text: string, turn: Record<string, unknown> = {}) =>
  ({ id, turn_id, seq: id, kind, text, created_at: "Fri 2026-11-06 1:18 PM CST (UTC+08:00)", turn: { id: turn_id, machine_id: "hatch", title: "t", status: "running", thread_id: turn_id, created_at: "x", ...turn } });

describe("应用：总览 / 会话 / 机器", () => {
  it("总览：统计、待决策、实时 feed；连接状态随 SSE hello 变「实时」", async () => {
    const { es } = renderApp("/");
    expect(await screen.findAllByText("总览")).not.toHaveLength(0);
    await waitFor(() => expect(es()).toBeTruthy());
    act(() => es().emit("hello", { cursor: 1 }));
    await waitFor(() => expect(document.querySelector("[data-conn=sse]")).toBeTruthy());
    expect(await screen.findAllByText("待决策")).not.toHaveLength(0);
    // 新事件进 feed 和列表
    act(() => es().emit("ev", ev(99999, ids.rich as string, "output", "实时来的一条")));
    await waitFor(() => expect(screen.getAllByText(/实时来的一条/).length).toBeGreaterThan(0));
  });

  it("富会话：各类条目渲染、待答决策置顶、去作答聚焦、作答提交", async () => {
    const user = userEvent.setup();
    const { srv } = renderApp("/t/" + ids.rich);
    const pin = await screen.findByRole("region", { name: /待你决定/ });
    const cards = within(pin).getAllByRole("group");
    expect(cards.length).toBeGreaterThan(0);
    const refs = await screen.findAllByRole("button", { name: "去作答" });
    await user.click(refs[0] as HTMLElement);
    const first = within(cards[0] as HTMLElement).getAllByRole("button")[0] as HTMLElement;
    await user.click(first);
    await waitFor(() => expect(srv.posts(/\/decide$/)).toHaveLength(1));
    expect(document.title).toMatch(/待决策/);
  });

  it("需批准卡：明细字段、批准；409 冲突提示", async () => {
    const user = userEvent.setup();
    const { srv } = renderApp("/t/" + ids.approval);
    const card = await screen.findByRole("group", { name: /需要你批准/ });
    srv.fail["/decide"] = { status: 409, body: { error: "已经答过了" }, times: 1 };
    await user.click(within(card).getByRole("button", { name: "批准" }));
    expect(await screen.findByText("这张卡已经被答过了")).toBeInTheDocument();
  });

  it("续聊：发送 → 乐观气泡 → 服务端确认；失败可重试", async () => {
    const user = userEvent.setup();
    const { srv } = renderApp("/t/" + ids.done);
    const box = await screen.findByRole("textbox", { name: /在这个会话里继续/ });
    srv.fail["/messages"] = { status: 500, body: { error: "服务端炸了" }, times: 1 };
    await user.type(box, "第一条{Enter}");
    expect(await screen.findByText(/发送失败：服务端炸了/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /重试/ }));
    await waitFor(() => expect(srv.posts(/\/messages$/)).toHaveLength(2));
  });

  it("新会话：模板、发送建会话并跳转", async () => {
    const user = userEvent.setup();
    const { srv, router } = renderApp("/m/studio/new");
    await user.click(await screen.findByRole("button", { name: "例行巡检" }));
    await user.click(screen.getByRole("button", { name: "发送" }));
    await waitFor(() => expect(srv.posts(/\/threads$/)).toHaveLength(1));
    await waitFor(() => expect(router.state.location.pathname).toBe("/t/thr_new000000001"));
  });

  it("机器详情：协议、统计、最近会话", async () => {
    renderApp("/m/hatch/info");
    expect(await screen.findAllByText(/hatch|主力机/)).not.toHaveLength(0);
  });

  // 已删「排队会话：取消（确认框）」：信箱词汇迁移后会话页不再有取消入口（cancelTurn 在 ThreadView 里已无人调用），
  // 取消确认框仍由 src/data/data.test.tsx 直接调 cancelTurn 覆盖。
  it("失败会话：重试", async () => {
    const user = userEvent.setup();
    const { srv } = renderApp("/t/" + ids.failed);
    await user.click(await screen.findByRole("button", { name: "重试" }));
    await waitFor(() => expect(srv.posts(/\/retry$/)).toHaveLength(1));
  });

  it("会话不存在 → 404 空状态；重试", async () => {
    renderApp("/t/tsk_nope");
    expect(await screen.findByText("会话不存在")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /重试/ }));
  });

  it("快捷键：⌘K 打开搜索、? 打开帮助、g o 回总览", async () => {
    const user = userEvent.setup();
    const { router } = renderApp("/t/" + ids.done);
    await screen.findByRole("textbox", { name: /在这个会话里继续/ });
    await user.keyboard("{Control>}k{/Control}");
    expect(await screen.findByPlaceholderText("搜会话、消息、附件、机器…")).toBeInTheDocument();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(useUI.getState().paletteOpen).toBe(false));
    (document.activeElement as HTMLElement | null)?.blur();
    await user.keyboard("?");
    expect(await screen.findByRole("dialog", { name: "快捷键与接入协议" })).toBeInTheDocument();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(useUI.getState().helpOpen).toBe(false));
    (document.activeElement as HTMLElement | null)?.blur();
    await user.keyboard("go");
    await waitFor(() => expect(router.state.location.pathname).toBe("/"));
  });
});
