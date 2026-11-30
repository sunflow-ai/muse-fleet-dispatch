import { test, expect, browserApi, open, freshThread, mkMachine } from "./fx";

test.describe("决策卡 / 需批准卡 / 委托与 Hark 中继", () => {
  test("选项作答 → 已答态；agent 秒级收到答案", async ({ page, srv, request, errs }) => {
    void errs;
    const a = await mkMachine(request, srv, "dec-box");
    const tid = await freshThread(request, srv, "dec-box", "[测试] 决策");
    await a.claim();
    await a.ask(tid, "选哪个？", [{ id: "a", label: "方案 A" }, { id: "b", label: "方案 B" }], { allow_text: true, expires_in_s: 3600 });
    await open(page, srv, "#/t/" + tid);
    const card = page.getByRole("region", { name: /待你决定/ }).getByRole("group", { name: "需要你决定" });
    await expect(card.getByText("选哪个？")).toBeVisible();
    await expect(card.getByText(/前有效（还剩/)).toBeVisible();
    await card.getByRole("button", { name: "方案 B" }).click();
    // 答完：置顶区消失，原位置变成已答卡（按钮禁用）
    const done = page.getByRole("log").getByRole("group", { name: /已作答：选哪个？/ });
    await expect(done.getByText(/已答：方案 B/)).toBeVisible();
    await expect(done.getByRole("button", { name: "方案 A" })).toBeDisabled();
    await expect(page.getByRole("region", { name: /待你决定/ })).toHaveCount(0);
    const w = await a.wait(tid);
    expect(JSON.stringify(w)).toContain("decision_answer");
  });

  test("自由输入作答", async ({ page, srv, request, errs }) => {
    void errs;
    const a = await mkMachine(request, srv, "dec-text");
    const tid = await freshThread(request, srv, "dec-text", "[测试] 自由输入");
    await a.claim();
    await a.ask(tid, "你说呢？", [{ id: "x", label: "随便" }], { allow_text: true });
    await open(page, srv, "#/t/" + tid);
    const card = page.getByRole("group", { name: "需要你决定" });
    await card.getByRole("textbox", { name: "自由输入你的决定" }).fill("先备份再清理 🧹");
    await card.getByRole("button", { name: "提交自由输入" }).click();
    await expect(page.getByRole("log").getByText(/已答：先备份再清理/)).toBeVisible();
  });

  test("多标签页：一个页签答了，另一个实时变已答；再点得到冲突提示，不会重复作答", async ({ page, context, srv, request, errs }) => {
    void errs;
    const a = await mkMachine(request, srv, "dec-tabs");
    const tid = await freshThread(request, srv, "dec-tabs", "[测试] 多标签");
    await a.claim();
    await a.ask(tid, "多标签问题", [{ id: "y", label: "是" }, { id: "n", label: "否" }]);
    const p2 = await context.newPage();
    await open(page, srv, "#/t/" + tid);
    await open(p2, srv, "#/t/" + tid);
    await page.getByRole("group", { name: "需要你决定" }).getByRole("button", { name: "是" }).click();
    await expect(p2.getByRole("log").getByRole("group", { name: /已作答/ }).getByText(/已答：是/)).toBeVisible();
    // 服务端：同答案幂等、不同答案 409
    const b = await browserApi(request, srv);
    const th = await b.get("/threads/" + tid);
    const qid = Object.keys(th.tasks[0].decisions)[0];
    const r = await b.post(`/tasks/${tid}/decide`, { qid, option_id: "n" });
    expect(r.status).toBe(409);
    await p2.close();
  });

  test("决策过期：倒计时到点显示已过期，按钮不可点", async ({ page, srv, request, errs }) => {
    void errs;
    const a = await mkMachine(request, srv, "dec-exp");
    const tid = await freshThread(request, srv, "dec-exp", "[测试] 过期");
    await a.claim();
    await a.ask(tid, "30 秒内回答", [{ id: "ok", label: "好" }], { expires_in_s: 30 });
    await page.clock.install();
    await open(page, srv, "#/t/" + tid);
    const card = page.getByRole("group", { name: "需要你决定" });
    await expect(card.getByText(/前有效（还剩/)).toBeVisible();
    await page.clock.fastForward("00:45");
    const gone = page.getByRole("log").getByRole("group", { name: /已过期：30 秒内回答/ });
    await expect(gone.getByText(/已过期（\d\d:\d\d 截止），不能再选/)).toBeVisible();
    await expect(gone.getByRole("button", { name: "好" })).toBeDisabled();
    await expect(page.getByRole("region", { name: /待你决定/ })).toHaveCount(0);
  });

  test("需批准卡：明细字段 + 批准", async ({ page, srv, errs }) => {
    void errs;
    await open(page, srv, "#/t/" + srv.ids.approval);
    const card = page.getByRole("group", { name: "需要你批准" });
    await expect(card.getByText("¥ 78.00")).toBeVisible();
    await card.getByRole("button", { name: "批准" }).click();
    await expect(page.getByRole("log").getByText(/已答：批准/)).toBeVisible();
  });

  test("委托子任务嵌套显示，在父会话里直接答子任务的决策；子任务失败显示失败", async ({ page, srv, request, errs }) => {
    void errs;
    const p = await mkMachine(request, srv, "dlg-parent");
    const c = await mkMachine(request, srv, "dlg-child");
    const tid = await freshThread(request, srv, "dlg-parent", "[测试] 委托");
    await p.claim();
    const d = await p.delegate(tid, "dlg-child", "[测试] 子任务", "子任务一号");
    const cid = d.child_task_id as string;
    await c.claim();
    await c.reply(cid, "子任务回复");
    await c.ask(cid, "子任务问你", [{ id: "go", label: "继续" }]);
    await open(page, srv, "#/t/" + tid);
    const child = page.getByRole("log").getByText("子任务一号");
    await expect(child).toBeVisible();
    await expect(page.getByRole("log").getByText("委托 → dlg-child")).toBeVisible();
    await expect(page.getByRole("log").getByText("子任务回复")).toBeVisible();
    await page.getByRole("group", { name: "需要你决定" }).getByRole("button", { name: "继续" }).click();
    await expect(page.getByRole("log").getByText(/已答：继续/)).toBeVisible();
    await c.complete(cid, "failed", undefined, "子任务炸了");
    await expect(page.getByRole("log").getByText(/子任务结束（failed）/)).toBeVisible();
    await expect(page.getByRole("log").getByText("子任务炸了")).toBeVisible();
  });

  test("取消子任务（级联）", async ({ page, srv, request, errs }) => {
    void errs;
    const p = await mkMachine(request, srv, "cx-parent");
    await mkMachine(request, srv, "cx-child");
    const tid = await freshThread(request, srv, "cx-parent", "[测试] 取消子任务");
    await p.claim();
    await p.delegate(tid, "cx-child", "[测试] 会被取消", "要取消的子任务");
    await open(page, srv, "#/t/" + tid);
    await page.getByRole("button", { name: "取消子任务" }).click();
    await page.getByRole("dialog").getByRole("button", { name: "取消任务" }).click();
    await expect(page.getByText("已请求取消")).toBeVisible();
    await expect(page.getByRole("log").getByText(/已取消/).first()).toBeVisible({ timeout: 10000 });
  });

  test("Hark 中继：回复去重合并、来源 Hark 的决策卡、出错显示", async ({ page, srv, request, errs }) => {
    void errs;
    const p = await mkMachine(request, srv, "hark-via");
    await p.post("/heartbeat", { hark_account: "hark-via@relay.test" }); // scen4：中继要求本机上报独立 Hark 账号（SOP §C.0）
    const tid = await freshThread(request, srv, "hark-via", "[测试] 让 Hark 回复 ok");
    await p.claim();
    const r = await p.hark(tid, "请回复 ok");
    const rid = r.child_task_id as string;
    await open(page, srv, "#/t/" + tid);
    await p.relay(rid, "progress", "已发给 Hark");
    await p.relay(rid, "reply", "ok（第一段）", { msg_id: "h1" });
    await p.relay(rid, "reply", "ok（第一段）", { msg_id: "h1" });
    await p.relay(rid, "question", "Hark 问：要截图吗？", { options: [{ id: "y", label: "要截图" }] });
    await expect(page.getByRole("log").getByText("Hark · 已发给 Hark")).toBeVisible();
    await expect(page.getByRole("log").getByText("ok（第一段）")).toHaveCount(1);
    // 待答卡置顶在会话顶部，标明来源 Hark；原位置留指引行
    await expect(page.getByRole("region", { name: /待你决定/ }).getByText(/来源 Hark/)).toBeVisible();
    await expect(page.getByRole("log").getByText(/卡片已固定在会话顶部/)).toBeVisible();
    await page.getByRole("button", { name: "要截图" }).click();
    await expect(page.getByRole("log").getByText(/来源 Hark/)).toBeVisible();
    await expect(page.getByRole("log").getByText(/已答：要截图/)).toBeVisible();
    await p.relay(rid, "error", "Hark 要求登录");
    await expect(page.getByRole("log").getByText(/Hark 要求登录/).first()).toBeVisible();
  });

  test("Hark 中继无响应：超时自动判失败，父会话收到子任务失败", async ({ page, srv, request, errs }) => {
    test.setTimeout(150_000);
    void errs;
    const p = await mkMachine(request, srv, "hark-slow");
    await p.post("/heartbeat", { hark_account: "hark-slow@relay.test" }); // scen4：中继要求本机上报独立 Hark 账号（SOP §C.0）
    const tid = await freshThread(request, srv, "hark-slow", "[测试] 让 Hark 回一句（它不会回）");
    await p.claim();
    await p.hark(tid, "不会有回应", 60);
    await open(page, srv, "#/t/" + tid);
    await expect(page.getByRole("log").getByText(/Hark · 经 hark-slow 浏览器中继/)).toBeVisible();
    // 父任务要保持在线（wait 是心跳），否则父任务租约过期
    const t0 = Date.now();
    while (Date.now() - t0 < 75_000) { await p.wait(tid); await page.waitForTimeout(5000); if (await page.getByRole("log").getByText(/子任务结束（failed）|子任务失败/).count()) break; }
    await expect(page.getByRole("log").getByText(/子任务结束（failed）/)).toBeVisible({ timeout: 30_000 });
  });
});
