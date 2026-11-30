// decfix（14:45 线上热修）在 React 版必须保留的行为：决策卡置顶不折叠；关闭 / 过期后禁用并写明原因；
// 失败的任务不关未过期的决策；列表、机器、标签页标题都有待决策标记；60 秒版本检测并提示刷新；?ui=classic 旧版入口。
import { test, expect, open, freshThread, mkMachine, browserApi } from "./fx";

test.describe("decfix 行为", () => {
  test("长会话里待答卡固定在顶部：原位置只留指引行，「去作答」聚焦到置顶卡；机器列表 / 会话列表 / 标题都有待决策标记", async ({ page, srv, request, errs }) => {
    void errs;
    const a = await mkMachine(request, srv, "dfx-pin");
    const tid = await freshThread(request, srv, "dfx-pin", "[测试] 置顶决策");
    await a.claim();
    await a.ask(tid, "置顶的问题？", [{ id: "a", label: "甲" }, { id: "b", label: "乙" }]);
    for (let i = 0; i < 6; i++) await a.reply(tid, Array.from({ length: 25 }, (_, j) => `第 ${i}-${j} 行很长的输出`).join("\n"));
    await open(page, srv, "#/t/" + tid);
    const pin = page.getByRole("region", { name: "待你决定 1 项" });
    await expect(pin.getByRole("group", { name: /需要你决定：置顶的问题？/ })).toBeInViewport();
    await expect(page.getByRole("log").getByText("第 5-24 行很长的输出")).toBeInViewport();
    // 原位置：指引行
    const ref = page.getByRole("log").getByText(/卡片已固定在会话顶部/);
    await expect(ref).toHaveCount(1);
    await page.getByRole("log").getByRole("button", { name: "去作答" }).scrollIntoViewIfNeeded();
    await page.getByRole("log").getByRole("button", { name: "去作答" }).click();
    await expect(pin.getByRole("button", { name: "甲" })).toBeFocused();
    // 标记：机器列表、会话列表、标签页标题
    await expect(page.getByLabel("机器列表").last().locator('[data-mrow="dfx-pin"]').getByText("待决策 1")).toBeVisible();
    await expect(page.getByRole("link", { name: /\[测试\] 置顶决策/ }).getByLabel("1 个待决策")).toBeVisible();
    await expect(page).toHaveTitle(/^\(\d+ 待决策/);
    await pin.getByRole("button", { name: "乙" }).click();
    await expect(page.getByRole("region", { name: /待你决定/ })).toHaveCount(0);
    await expect(page.getByLabel("机器列表").last().locator('[data-mrow="dfx-pin"]').getByText(/待决策/)).toHaveCount(0);
  });

  test("任务失败：未过期的决策仍可作答（同会话开后续轮次）；任务取消：卡片关闭并写明原因", async ({ page, srv, request, errs }) => {
    void errs;
    const a = await mkMachine(request, srv, "dfx-fail");
    const tid = await freshThread(request, srv, "dfx-fail", "[测试] 失败后作答");
    await a.claim();
    await a.ask(tid, "失败后还能答吗？", [{ id: "y", label: "能" }]);
    await a.complete(tid, "failed", undefined, "单轮预算到了");
    await open(page, srv, "#/t/" + tid);
    const pin = page.getByRole("region", { name: /待你决定/ });
    await expect(pin.getByRole("button", { name: "能" })).toBeEnabled();
    await pin.getByRole("button", { name: "能" }).click();
    await expect(page.getByRole("log").getByText(/已答：能/)).toBeVisible();

    const c = await mkMachine(request, srv, "dfx-cx");
    const t2 = await freshThread(request, srv, "dfx-cx", "[测试] 取消后关闭");
    await c.claim();
    await c.ask(t2, "取消后还能答吗？", [{ id: "n", label: "不能" }]);
    const b = await browserApi(request, srv);
    expect((await b.post(`/tasks/${t2}/cancel`, {})).status).toBeLessThan(300);
    // 运行中取消：runner 看到 cancel_requested 后以 failed 收尾 → 服务端关闭决策，原因写「任务已取消」
    await c.complete(t2, "failed", undefined, "用户取消");
    await open(page, srv, "#/t/" + t2);
    const shut = page.getByRole("log").getByRole("group", { name: /已关闭：取消后还能答吗？/ });
    await expect(shut.getByText(/已关闭，不能再选：任务已取消/)).toBeVisible();
    await expect(shut.getByRole("button", { name: "不能" })).toBeDisabled();
    await expect(page.getByRole("region", { name: /待你决定/ })).toHaveCount(0);
  });

  test("版本检测：页面换了入口脚本 → 60 秒内提示刷新", async ({ page, srv, errs }) => {
    void errs;
    await page.clock.install();
    let n = 0;
    await page.route(srv.base + "/dispatch/", async (route) => {
      if (n++ === 0) return route.continue();
      const r = await route.fetch();
      const body = (await r.text()).replace(/assets\/index-[\w-]+\.js/, "assets/index-NEWBUILD1.js");
      return route.fulfill({ response: r, body });
    });
    await open(page, srv, "#/");
    await expect(page.getByText("调度面板已更新，刷新后生效")).toHaveCount(0);
    await page.clock.fastForward("01:05");
    await expect(page.getByText("调度面板已更新，刷新后生效")).toBeVisible();
    await expect(page.getByRole("button", { name: "刷新" }).last()).toBeVisible();
  });

  test("线上还开着的旧 ui3 标签页：部署 React 后被它自己的版本检测提示刷新", async ({ page, srv, errs }) => {
    void errs;
    await page.clock.install();
    let n = 0;
    await page.route(srv.base + "/dispatch/", async (route) => {
      if (n++ > 0) return route.continue();
      // 模拟部署前的页面：page() 下发的旧 index.html（__V__ 换成当时的 mtime）
      const r = await route.fetch({ url: srv.base + "/static/dispatch/classic.html" });
      return route.fulfill({ status: 200, contentType: "text/html; charset=utf-8", body: (await r.text()).replace(/__V__/g, "6a1b2c3d") });
    });
    await page.goto(srv.base + "/dispatch/");
    await expect(page.locator("#composer")).toBeVisible();
    await page.clock.fastForward("01:05");
    await expect(page.locator(".updbar")).toContainText("调度面板已更新");
  });

  test("?ui=classic 打开旧版 ui3（不被版本检测反复提示）；「切回新版」回到 React", async ({ page, srv, errs }) => {
    void errs;
    await page.clock.install();
    await page.goto(srv.base + "/dispatch/?ui=classic");
    await expect(page.locator("#composer")).toBeVisible();
    await expect(page.locator("#machList")).toBeVisible();
    await expect(page.getByRole("link", { name: "旧版 · 切回新版" })).toBeVisible();
    const v = await page.locator('script[src*="dispatch.js"]').getAttribute("src");
    expect(v).toMatch(/dispatch\.js\?v=[0-9a-z]+c$/);
    // 刷新仍是旧版（记住选择）
    await page.reload();
    await expect(page.locator("#composer")).toBeVisible();
    await page.clock.fastForward("01:05");
    await page.waitForTimeout(500);
    await expect(page.locator(".updbar")).toHaveCount(0);
    await page.getByRole("link", { name: "旧版 · 切回新版" }).click();
    await expect(page.locator("#boot")).toHaveCount(0);
    await expect(page.getByRole("complementary", { name: "导航" })).toBeVisible();
    await expect(page.locator("#composer")).toHaveCount(0);
  });
});
