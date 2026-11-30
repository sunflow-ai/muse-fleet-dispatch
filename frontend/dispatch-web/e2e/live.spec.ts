import { test, expect, open, freshThread, mkMachine, browserApi } from "./fx";

test.describe("实时连接：SSE、降级、断线重连、离线补齐、重启恢复、多标签", () => {
  test("SSE 实时：agent 回复 1 秒内出现在页面，连接指示为「实时」", async ({ page, srv, request, errs }) => {
    void errs;
    const a = await mkMachine(request, srv, "rt-box");
    const tid = await freshThread(request, srv, "rt-box", "[测试] 实时");
    await a.claim();
    await open(page, srv, "#/t/" + tid);
    await expect(page.locator("[data-conn=sse]").first()).toBeVisible();
    const t0 = Date.now();
    await a.reply(tid, "实时到达的回复");
    await expect(page.getByRole("log").getByText("实时到达的回复")).toBeVisible();
    expect(Date.now() - t0).toBeLessThan(1500);
  });

  test("SSE 被拦 → 自动降级长轮询，事件照样到达", async ({ page, srv, request, errs }) => {
    void errs;
    await page.route("**/api/v1/dispatch/stream*", (r) => r.abort("failed"));
    const a = await mkMachine(request, srv, "poll-box");
    const tid = await freshThread(request, srv, "poll-box", "[测试] 降级");
    await a.claim();
    await open(page, srv, "#/t/" + tid);
    await expect(page.locator("[data-conn=poll]").first()).toBeVisible({ timeout: 15000 });
    await a.reply(tid, "长轮询送达");
    await expect(page.getByRole("log").getByText("长轮询送达")).toBeVisible({ timeout: 10000 });
  });

  test("SSE 不出 hello（被代理缓冲）→ 6 秒后降级", async ({ page, srv, errs }) => {
    void errs;
    await page.route("**/api/v1/dispatch/stream*", (r) => r.fulfill({ status: 200, headers: { "Content-Type": "text/event-stream" }, body: ": buffered\n\n" }));
    await open(page, srv, "#/");
    await expect(page.locator("[data-conn=poll]").first()).toBeVisible({ timeout: 15000 });
  });

  test("断网 → 离线/重连指示；恢复后补齐离线期间的事件（不丢不重）", async ({ page, context, srv, request, errs }) => {
    void errs;
    const a = await mkMachine(request, srv, "off-box");
    const tid = await freshThread(request, srv, "off-box", "[测试] 离线补齐");
    await a.claim();
    await open(page, srv, "#/t/" + tid);
    await expect(page.locator("[data-conn=sse]").first()).toBeVisible();
    await context.setOffline(true);
    await a.reply(tid, "离线期间 1");
    await a.reply(tid, "离线期间 2");
    await expect(page.locator("[data-conn=reconnecting], [data-conn=offline], [data-conn=poll]").first()).toBeVisible({ timeout: 20000 });
    await context.setOffline(false);
    await expect(page.getByRole("log").getByText("离线期间 1")).toHaveCount(1, { timeout: 30000 });
    await expect(page.getByRole("log").getByText("离线期间 2")).toHaveCount(1);
  });

  test("workbench 重启：连接自动恢复，重启后的新事件照常到达", async ({ page, srv, request, errs }) => {
    test.setTimeout(90_000);
    void errs;
    const a = await mkMachine(request, srv, "restart-box");
    const tid = await freshThread(request, srv, "restart-box", "[测试] 重启恢复");
    await a.claim();
    await open(page, srv, "#/t/" + tid);
    await expect(page.locator("[data-conn=sse]").first()).toBeVisible();
    await srv.restart();
    await a.reply(tid, "重启之后的回复");
    await expect(page.getByRole("log").getByText("重启之后的回复")).toBeVisible({ timeout: 40000 });
  });

  test("多标签页：两个页签同时打开同一会话，都实时更新；刷新后状态保持", async ({ page, context, srv, request, errs }) => {
    void errs;
    const a = await mkMachine(request, srv, "tabs-box");
    const tid = await freshThread(request, srv, "tabs-box", "[测试] 多标签");
    await a.claim();
    const p2 = await context.newPage();
    await open(page, srv, "#/t/" + tid);
    await open(p2, srv, "#/t/" + tid);
    await a.reply(tid, "两个页签都要看到");
    await expect(page.getByRole("log").getByText("两个页签都要看到")).toBeVisible();
    await expect(p2.getByRole("log").getByText("两个页签都要看到")).toBeVisible();
    await p2.reload();
    await expect(p2.getByRole("log").getByText("两个页签都要看到")).toBeVisible();
    await p2.close();
  });

  test("旧 runner（v1：append/complete，不调 wait）兼容：输出、决策（老格式）、完成都正常显示", async ({ page, srv, request, errs }) => {
    void errs;
    const a = await mkMachine(request, srv, "v1-box", false);
    const tid = await freshThread(request, srv, "v1-box", "[测试] 旧 runner");
    await a.claim();
    await a.append(tid, "v1 的输出");
    await a.append(tid, JSON.stringify({ qid: "v1q1", question: "v1 老格式决策", options: [{ id: "o1", label: "老选项" }] }), "decision");
    await open(page, srv, "#/t/" + tid);
    await expect(page.getByRole("log").getByText("v1 的输出")).toBeVisible();
    await page.getByRole("button", { name: "老选项" }).click();
    await expect(page.getByRole("log").getByText(/已答：老选项/)).toBeVisible();
    await a.complete(tid, "done", "v1 完成");
    await expect(page.getByText("v1 完成").first()).toBeVisible();
    const b = await browserApi(request, srv);
    const ms = await b.get("/machines");
    expect(ms.machines.find((m: { id: string }) => m.id === "v1-box").protocol).not.toBe(2);
  });

  test("旧版链接 ?task= 自动映射到新路由；未登录访问被 302 到登录页（不新增免登录入口）", async ({ page, browser, srv, errs }) => {
    void errs;
    await page.goto(srv.base + "/dispatch/?task=" + srv.ids.done + "&v=thread");
    await expect(page).toHaveURL(new RegExp("#/t/" + srv.ids.done));
    const ctx = await browser.newContext();
    const p = await ctx.newPage();
    const r = await p.goto(srv.base + "/dispatch/");
    expect(p.url()).toContain("/login?next=");
    expect(r?.status()).toBe(200);
    await ctx.close();
  });

  test("登录失效：API 401 → 重新请求本页拿 302；15 秒内重复 401 不再跳（防循环）", async ({ page, srv, errs }) => {
    void errs;
    await open(page, srv, "#/");
    let n = 0;
    await page.route("**/api/v1/dispatch/threads*", (r) => { n++; return r.fulfill({ status: 401, contentType: "application/json", body: '{"error":"login required"}' }); });
    const nav = page.waitForEvent("framenavigated");
    await page.getByRole("button", { name: "刷新" }).first().click();
    await nav;
    await page.waitForTimeout(2500);
    const at = await page.evaluate(() => sessionStorage.getItem("dsp-401-at"));
    expect(Number(at)).toBeGreaterThan(0);
    expect(n).toBeLessThan(12);
  });

  test("旧版本地别名一次性迁到服务端", async ({ page, srv, request, errs }) => {
    void errs;
    await mkMachine(request, srv, "mig-box");
    await page.addInitScript(() => { if (!localStorage.getItem("dispatch-aliases")) localStorage.setItem("dispatch-aliases", JSON.stringify({ "mig-box": "迁移来的别名" })); });
    await open(page, srv, "#/m/mig-box/info");
    await expect(page.getByRole("main").getByRole("heading", { name: /迁移来的别名/ })).toBeVisible();
    const b = await browserApi(request, srv);
    await expect.poll(async () => (await b.get("/machines")).machines.find((m: { id: string }) => m.id === "mig-box").alias).toBe("迁移来的别名");
  });
});
