// 换机器时「新会话」页的发送中/失败气泡不能串到另一台机器（2026-11-06 用户反馈“建议串到其他机器会话”排查：数据层无串线，前端组件复用是潜在源头）。
import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { renderApp } from "@/test/render";
import { install } from "@/test/server";

describe("按路由参数重挂", () => {
  it("新会话页：muse-3 上发失败的气泡，切到 hatch 的新会话页后不出现", async () => {
    const user = userEvent.setup();
    const s = install();
    s.fail["/threads"] = { status: 500, body: { error: "炸了" }, times: 5 };
    const { router } = renderApp("/m/muse-3/new", s);
    const box = await screen.findByRole("textbox", { name: /给 .* 发消息/ });
    await user.type(box, "测试：只属于 muse-3 的会话{Enter}");
    await waitFor(() => expect(screen.getAllByText("测试：只属于 muse-3 的会话").length).toBeGreaterThan(0));
    await act(async () => { await router.navigate("/m/hatch/new"); });
    await screen.findByRole("heading", { name: /新会话 ·/ });
    expect(screen.queryByText("测试：只属于 muse-3 的会话")).toBeNull();
    await act(async () => { await router.navigate("/m/muse-3/new"); });
    await screen.findByRole("heading", { name: /新会话 ·/ });
    expect(screen.queryByText("测试：只属于 muse-3 的会话")).toBeNull();
  });
});
