import { test, expect, browserApi, open, freshThread, mkMachine } from "./fx";

test.describe("会话管理 / 机器管理", () => {
  test("会话列表：按状态分区、按机器分组、搜索、筛选", async ({ page, srv, errs }) => {
    void errs;
    await open(page, srv, "#/all");
    const list = page.locator("div").filter({ has: page.getByRole("heading", { name: "全部会话" }) }).first();
    await expect(page.getByRole("heading", { name: "待决策" }).first()).toBeVisible();
    await expect(page.getByRole("heading", { name: "进行中" }).first()).toBeVisible();
    await expect(page.getByRole("heading", { name: "已完成" }).first()).toBeVisible();
    const sl = page.getByRole("region", { name: "会话列表" });
    await sl.getByRole("textbox", { name: "搜会话" }).fill("续费");
    await expect(sl.getByRole("link", { name: /续费域名/ })).toBeVisible();
    await expect(sl.getByRole("link", { name: /会失败的检查/ })).toHaveCount(0);
    await sl.getByRole("textbox", { name: "搜会话" }).fill("");
    await sl.getByRole("tab", { name: "失败" }).click();
    await expect(sl.getByRole("link", { name: /会失败的检查/ })).toBeVisible();
    await expect(sl.getByRole("link", { name: /续费域名/ })).toHaveCount(0);
    await sl.getByRole("tab", { name: "全部" }).click();
    await sl.getByRole("button", { name: "按机器分组" }).click();
    await expect(sl.getByRole("heading", { name: /athena/ })).toBeVisible();
    void list;
  });

  test("置顶 / 改标题 / 关闭+撤销 / 删除+撤销 / 已删除里恢复", async ({ page, srv, request, errs }) => {
    void errs;
    await mkMachine(request, srv, "mg-box");
    const tid = await freshThread(request, srv, "mg-box", "[测试] 管理会话");
    await open(page, srv, "#/t/" + tid);
    const more = () => page.getByRole("main").getByRole("button", { name: "更多操作" });
    await more().click();
    await page.getByRole("menuitem", { name: "置顶" }).click();
    await expect(page.getByText("已置顶")).toBeVisible();
    await expect(page.getByRole("heading", { name: "置顶" })).toBeVisible();
    await more().click();
    await page.getByRole("menuitem", { name: "改标题" }).click();
    await page.getByRole("textbox", { name: "会话标题" }).fill("改过的标题 ✏️");
    await page.getByRole("button", { name: "保存" }).click();
    await expect(page.getByRole("main").getByRole("heading", { name: "改过的标题 ✏️" })).toBeVisible();
    // 关闭（排队中的任务也能关闭）+ 撤销
    await more().click();
    await page.getByRole("menuitem", { name: "关闭会话" }).click();
    await expect(page.getByText("这个会话已关闭", { exact: false })).toBeVisible();
    await page.getByRole("button", { name: "撤销" }).click();
    await expect(page.getByText("这个会话已关闭", { exact: false })).toHaveCount(0);
    // 删除：进行中 → 409 → 二次确认取消任务并删除
    await more().click();
    await page.getByRole("menuitem", { name: "删除会话" }).click();
    await page.getByRole("dialog").getByRole("button", { name: "删除" }).click();
    await page.getByRole("dialog").getByRole("button", { name: "取消任务并删除" }).click();
    await expect(page.getByText("会话已删除", { exact: true })).toBeVisible();
    await expect(page.getByText(/这个会话已删除/)).toBeVisible();
    const b = await browserApi(request, srv);
    const del = await b.get("/threads?include=deleted");
    expect(del.threads.some((r: { thread_id: string }) => r.thread_id === tid)).toBe(true);
    await page.getByRole("button", { name: "撤销" }).click();
    await expect(page.getByText("会话已恢复")).toBeVisible();
  });

  test("机器：别名（服务端持久化，换个浏览器上下文也在）、置顶、静音", async ({ page, srv, request, browser, errs }) => {
    void errs;
    await mkMachine(request, srv, "alias-box");
    await open(page, srv, "#/m/alias-box/info");
    await page.getByRole("button", { name: "设置别名" }).click();
    await page.getByRole("textbox", { name: "别名" }).fill("测试别名机");
    await page.getByRole("button", { name: "保存" }).click();
    await expect(page.getByRole("heading", { level: 1, name: /测试别名机/ })).toBeVisible();
    await page.getByRole("button", { name: "置顶" }).click();
    await page.getByRole("button", { name: "静音" }).click();
    await expect(page.getByLabel("已静音").first()).toBeVisible();
    const ctx2 = await browser.newContext();
    await ctx2.addCookies([{ name: "wb_gate", value: "gate-test-token", url: srv.base }]);
    const p2 = await ctx2.newPage();
    await p2.goto(srv.base + "/dispatch/#/m/alias-box/info");
    await expect(p2.getByRole("heading", { level: 1, name: /测试别名机/ })).toBeVisible();
    await ctx2.close();
  });

  test("机器：拖拽排序 + Alt+↑ 键盘排序（服务端持久化；置顶的始终在前）", async ({ page, srv, request, errs }) => {
    void errs;
    await open(page, srv, "#/");
    const nav = page.getByLabel("机器列表").last();
    const rows = nav.locator("[data-mrow]");
    const order = () => rows.evaluateAll((els) => els.map((e) => e.getAttribute("data-mrow") as string));
    const pinned = async () => rows.evaluateAll((els) => els.map((e) => !!e.querySelector('[aria-label="已置顶"]')));
    const pins = await pinned();
    const u = pins.indexOf(false); // 第一台非置顶
    expect(u).toBeGreaterThanOrEqual(0);
    const before = await order();
    const second = before[u + 1] as string;
    const b = await browserApi(request, srv);
    // 置顶机器上方不能插：对第一台非置顶按 Alt+↑ 不变
    await nav.locator(`[data-mrow="${before[u]}"] a`).focus();
    await page.keyboard.press("Alt+ArrowUp");
    await page.waitForTimeout(400);
    expect(await order()).toEqual(before);
    // 组内 Alt+↑：第二台非置顶升到第一台非置顶的位置，并写到服务端
    await nav.locator(`[data-mrow="${second}"] a`).focus();
    await page.keyboard.press("Alt+ArrowUp");
    await expect.poll(async () => (await order())[u]).toBe(second);
    await expect.poll(async () => (await b.get("/machines")).machines.filter((m: { pinned: boolean }) => !m.pinned)[0]?.id).toBe(second);
    // 拖拽：把非置顶的第 3 台拖到非置顶的第 1 位
    const third = (await order())[u + 2] as string;
    await nav.locator(`[data-mrow="${third}"]`).hover();
    const grip = nav.locator(`[data-mrow="${third}"]`).getByRole("button", { name: /拖动排序/ });
    const g = await grip.boundingBox();
    const top = await rows.nth(u).boundingBox();
    await page.mouse.move(g!.x + 5, g!.y + 5);
    await page.mouse.down();
    await page.mouse.move(g!.x + 5, top!.y + 2, { steps: 8 });
    await page.mouse.up();
    await expect.poll(async () => (await order())[u]).toBe(third);
    await expect.poll(async () => (await b.get("/machines")).machines.filter((m: { pinned: boolean }) => !m.pinned)[0]?.id).toBe(third);
    // 刷新后顺序保持
    await page.reload();
    await expect.poll(async () => (await order())[u]).toBe(third);
  });

  test("机器：移除（输入名确认、吊销）→ 已移除里恢复", async ({ page, srv, request, errs }) => {
    void errs;
    await mkMachine(request, srv, "rm-box");
    await open(page, srv, "#/m/rm-box/info");
    await page.getByRole("button", { name: "移除" }).click();
    const dlg = page.getByRole("dialog");
    await expect(dlg.getByRole("button", { name: "移除" })).toBeDisabled();
    await dlg.getByRole("textbox").fill("rm-box");
    await dlg.getByRole("button", { name: "移除" }).click();
    await expect(page.getByText(/已移除/).first()).toBeVisible();
    await page.getByRole("button", { name: /已移除/ }).click();
    await page.getByRole("button", { name: "恢复" }).first().click();
    await expect(page.getByText("已恢复到列表")).toBeVisible();
  });

  test("切机器聊天跟随：点机器 → 打开它最该看的会话（待决策优先）；j/k 切会话、[ ] 切机器", async ({ page, srv, errs }) => {
    void errs;
    await open(page, srv, "#/");
    await page.getByLabel("机器列表").last().getByRole("link", { name: /athena/ }).click();
    await expect(page).toHaveURL(new RegExp("#/t/" + srv.ids.approval));
    await expect(page.getByRole("main").getByRole("heading", { name: "续费域名" })).toBeVisible();
    await page.keyboard.press("]");
    await expect(page).not.toHaveURL(new RegExp("#/t/" + srv.ids.approval));
    await expect(page).toHaveURL(/#\/(t\/|m\/[^/]+\/new)/);
    await page.keyboard.press("g");
    await page.keyboard.press("o");
    await expect(page).toHaveURL(/#\/$/);
  });

  test("⌘K 全局搜索：本地会话 + 服务端全文 → 跳转；? 打开快捷键与协议", async ({ page, srv, errs }) => {
    void errs;
    await open(page, srv, "#/");
    await page.keyboard.press("Control+k");
    const box = page.getByPlaceholder("搜会话、消息、附件、机器…");
    await box.fill("线性增长");
    await expect(page.getByRole("option").filter({ hasText: "线性增长" }).first()).toBeVisible();
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/#\/t\//);
    await page.keyboard.press("?");
    await expect(page.getByRole("dialog", { name: "快捷键与接入协议" })).toBeVisible();
    await expect(page.getByRole("dialog", { name: "快捷键与接入协议" }).getByText(/v2 实时|v1 轮询/).first()).toBeVisible();
  });

  test("未读：新事件到达 → 列表未读点 + 标签页标题计数；打开后清除", async ({ page, srv, request, errs }) => {
    void errs;
    const a = await mkMachine(request, srv, "unread-box");
    const tid = await freshThread(request, srv, "unread-box", "[测试] 未读");
    await a.claim();
    await open(page, srv, "#/");
    await expect(page.getByText("[测试] 未读").first()).toBeVisible();
    await a.reply(tid, "有新回复");
    // 有待决策时标题是「(N 待决策 · M 未读)」，否则「(M)」
    await expect(page).toHaveTitle(/^\((\d+ 待决策 · )?\d+( 未读)?\) /);
    await expect(page.getByRole("link", { name: /\[测试\] 未读/ }).getByLabel("未读")).toBeVisible();
    await page.getByRole("link", { name: /\[测试\] 未读/ }).first().click();
    await expect(page.getByRole("link", { name: /\[测试\] 未读/ }).getByLabel("未读")).toHaveCount(0);
  });
});
