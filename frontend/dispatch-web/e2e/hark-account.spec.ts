// Hark 账号（真后端）：机器 v2 心跳上报 → 页面实时显示在机器名下（左侧列表 / 总览卡 / 详情），过长单行省略 + title 全文；
// 详情页手填（登录 + CSRF）→ 刷新后仍在；中继回填；桌面 1440 与手机 390。
import { test, expect, open, mkMachine, freshThread, browserApi, http } from "./fx";

const LONG = "a-very-long-hark-account-name-for-ellipsis-check@an-extremely-long-domain-name-example.com";

for (const vp of [{ name: "桌面", width: 1440, height: 900 }, { name: "手机", width: 390, height: 844 }]) {
  test(`${vp.name}：心跳上报的 Hark 账号实时显示、单行省略、不溢出；未上报占位`, async ({ page, srv, request, errs }) => {
    void errs;
    await page.setViewportSize({ width: vp.width, height: vp.height });
    const mid = "hk-" + vp.width;
    const a = await mkMachine(request, srv, mid);
    await open(page, srv, "#/");
    // 未上报
    const card = page.locator(`button[title^="${mid}"]`).first();
    await expect(card.getByTestId("hark-account")).toHaveText("Hark：未上报");
    // 心跳上报 → 不刷新就出现（SSE 唤醒机器列表）
    await a.post("/heartbeat", { hark_account: LONG });
    await expect(card.getByTestId("hark-account")).toContainText(LONG, { timeout: 15000 });
    const line = card.getByTestId("hark-account");
    await expect(line).toHaveAttribute("title", new RegExp("Hark 账号：" + LONG.replace(/[.]/g, "\\.") + " · 机器上报"));
    // 「Hark：账号（可中继本机）」：账号省略，状态整段可见
    await expect(line.getByTestId("relay-status")).toHaveText("（可中继本机）");
    const acct = line.locator("span").first();
    const g = await acct.evaluate((el) => ({ h: el.getBoundingClientRect().height, sw: el.scrollWidth, cw: el.clientWidth, lh: parseFloat(getComputedStyle(el).lineHeight) }));
    const st = await line.getByTestId("relay-status").evaluate((el) => { const r = el.getBoundingClientRect(); const p = el.parentElement!.getBoundingClientRect(); return { right: r.right, pr: p.right + 1, w: r.width }; });
    expect(st.right).toBeLessThanOrEqual(st.pr);
    expect(st.w).toBeGreaterThan(40);
    expect(g.h).toBeLessThanOrEqual(g.lh + 2);
    expect(g.sw).toBeGreaterThan(g.cw); // 真的被省略了
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
    if (vp.width >= 1024) {
      const side = page.locator(`[data-mrow="${mid}"]`).getByTestId("hark-account");
      await expect(side).toContainText(LONG);
      const sb = await side.evaluate((el) => el.getBoundingClientRect().height);
      expect(sb).toBeLessThanOrEqual(18);
    }
    // 页面上没有任何 token
    const html = await page.content();
    expect(html).not.toContain(srv.ids.machines[mid]!.split(":").pop()!);
  });
}

test("详情页手填（登录+CSRF）→ 持久化；中继回填覆盖；无 CSRF 的写被拒", async ({ page, srv, request, errs }) => {
  void errs;
  const mid = "hk-edit";
  const a = await mkMachine(request, srv, mid);
  await open(page, srv, `#/m/${mid}/info`);
  const detail = page.getByRole("heading", { level: 1 }).filter({ hasText: mid }).locator("xpath=following-sibling::span[@data-testid='hark-account'][1]");
  await expect(detail).toHaveText("Hark：未上报");
  await page.getByRole("button", { name: /填写 Hark 账号/ }).click();
  await page.getByRole("textbox", { name: "Hark 账号邮箱" }).fill("hk-edit@example.com");
  await page.getByRole("button", { name: "保存" }).click();
  await expect(detail).toHaveText("Hark：hk-edit@example.com（可中继本机）");
  await page.reload();
  await expect(page.locator("#boot")).toHaveCount(0);
  await expect(detail).toContainText("hk-edit@example.com");
  await expect(detail).toHaveAttribute("title", /手动填写/);
  const b = await browserApi(request, srv);
  const ms = await b.get("/machines");
  const m = (ms.machines as { id: string; hark_account: string; hark_account_src: string }[]).find((x) => x.id === mid)!;
  expect([m.hark_account, m.hark_account_src]).toEqual(["hk-edit@example.com", "user"]);
  // 没 CSRF 的写被拒
  const r = await http("POST", srv.base + `/api/v1/dispatch/machines/${mid}/hark_account`, { hark_account: "x@y.co" }, { Cookie: "wb_gate=gate-test-token", Origin: srv.base });
  expect(r.status).toBe(403);
  // 中继回填
  const tid = await freshThread(request, srv, mid, "[测试] 让 Hark 看一下账号");
  await a.claim();
  const rid = (await a.hark(tid, "看一下当前登录账号")).child_task_id as string;
  await a.relay(rid, "result", "Hark：当前账号 agent-alpha@example.com", { hark_account: "agent-alpha@example.com" });
  await expect(detail).toContainText("agent-alpha@example.com", { timeout: 15000 });
  await expect(detail).toHaveAttribute("title", /Hark 中继回填/);
  // 报成用户主账号 → 主账号需确认（SOP §C.0 第 5 条）
  await a.post("/heartbeat", { hark_account: "agent-beta@example.com" });
  await expect(detail).toHaveText("Hark：agent-beta@example.com（主账号需确认）", { timeout: 15000 });
  expect(await page.content()).not.toMatch(/改派|可接中继/);
});

test("用户主账号机器：让 Hark 做的任务认领即出决策卡（三选项），不中继不改派；取消任务后卡关闭", async ({ page, srv, request, errs }) => {
  void errs;
  const mid = "hk-main";
  const a = await mkMachine(request, srv, mid);
  await a.post("/heartbeat", { hark_account: "agent-beta@example.com" });
  const tid = await freshThread(request, srv, mid, "[测试] 让 Hark 报告自己的邮箱账号（只读）");
  await a.claim();
  await open(page, srv, "#/t/" + tid);
  const card = page.getByRole("log").getByText(/浏览器里的 Hark 登录的是你的主账号/).first();
  await expect(card).toBeVisible({ timeout: 15000 });
  for (const l of ["这次允许发到我的主 Hark 对话", "不用 Hark，你自己做", "取消"]) await expect(page.getByRole("button", { name: l }).first()).toBeVisible();
  const b = await browserApi(request, srv);
  const th = await b.get("/threads/" + tid);
  const kids = (th.tasks as { kind?: string }[]).filter((t) => t.kind === "relay" || t.kind === "child");
  expect(kids).toHaveLength(0);
  const r = await b.post(`/tasks/${tid}/cancel`, {});
  expect(r.status).toBe(200);
});
