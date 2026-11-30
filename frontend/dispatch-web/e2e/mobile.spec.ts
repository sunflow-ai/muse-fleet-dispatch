import { test, expect, open } from "./fx";

const noOverflow = async (page: import("@playwright/test").Page) => {
  const d = await page.evaluate(() => ({ sw: document.documentElement.scrollWidth, w: window.innerWidth, bw: document.body.scrollWidth }));
  expect(Math.max(d.sw, d.bw), "无横向溢出").toBeLessThanOrEqual(d.w);
};

test.describe("手机：单栏层级导航", () => {
  test("首页 → 机器会话列表 → 会话 → 返回；各层无横向溢出", async ({ page, srv, errs }) => {
    void errs;
    await open(page, srv, "#/");
    await expect(page.getByRole("heading", { name: "调度" })).toBeVisible();
    await noOverflow(page);
    await page.getByLabel("机器列表").getByRole("link", { name: /athena/ }).first().click();
    await expect(page).toHaveURL(/#\/m\/athena$/);
    await expect(page.locator("h1", { hasText: "athena" })).toBeVisible();
    await noOverflow(page);
    await page.getByRole("link", { name: /续费域名/ }).click();
    await expect(page.getByRole("main").or(page.locator("body")).getByRole("heading", { name: "续费域名" })).toBeVisible();
    await noOverflow(page);
    await page.getByRole("button", { name: "返回" }).first().click();
    await expect(page).toHaveURL(/#\/m\/athena$/);
  });

  test("富会话 / 附件 / 新会话 在窄屏无溢出，触控目标 ≥ 44px，输入框可见", async ({ page, srv, errs }) => {
    void errs;
    await open(page, srv, "#/t/" + srv.ids.rich);
    await expect(page.getByRole("log")).toBeVisible();
    await noOverflow(page);
    const small = await page.evaluate(() => [...document.querySelectorAll<HTMLElement>("button, a[href]")].filter((e) => {
      const r = e.getBoundingClientRect();
      return r.width > 0 && r.height > 0 && getComputedStyle(e).visibility !== "hidden" && e.closest("[aria-hidden=true]") == null && (r.width < 44 || r.height < 44)
        && !e.closest(".md") && !e.closest("table");
    }).map((e) => (e.getAttribute("aria-label") || e.textContent || e.tagName).slice(0, 30)));
    expect(small, "触控目标 ≥ 44px").toEqual([]);
    const box = page.getByRole("textbox", { name: /继续和/ });
    await box.focus();
    await expect(box).toBeInViewport();
    await open(page, srv, "#/t/" + (srv.ids as unknown as { attach: string }).attach);
    await noOverflow(page);
    await open(page, srv, "#/m/studio/new");
    await noOverflow(page);
  });

  test("左滑会话行露出操作；长按消息复制；预览抽屉下滑关闭", async ({ page, srv, errs, context }) => {
    void errs;
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
    await open(page, srv, "#/m/hark-cloud-1");
    const row = page.locator("[data-row]").first();
    const b = (await row.boundingBox())!;
    const cdp = await context.newCDPSession(page);
    const touch = async (pts: [number, number][], hold = 0) => {
      await cdp.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [{ x: pts[0]![0], y: pts[0]![1] }] });
      for (const [x, y] of pts.slice(1)) await cdp.send("Input.dispatchTouchEvent", { type: "touchMove", touchPoints: [{ x, y }] });
      if (hold) await page.waitForTimeout(hold);
      await cdp.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
    };
    await touch([[b.x + b.width - 20, b.y + b.height / 2], [b.x + b.width - 80, b.y + b.height / 2], [b.x + b.width - 160, b.y + b.height / 2], [b.x + b.width - 230, b.y + b.height / 2]]);
    await expect(row.getByRole("button", { name: /删除/ })).toBeInViewport();
    await open(page, srv, "#/t/" + srv.ids.done);
    const bubble = page.getByRole("log").getByText("ok", { exact: true }).first();
    const bb = (await bubble.boundingBox())!;
    await touch([[bb.x + 5, bb.y + 5]], 650);
    await expect(page.getByText(/已复制|浏览器不允许自动复制/).first()).toBeVisible();
    await open(page, srv, "#/t/" + (srv.ids as unknown as { attach: string }).attach);
    await page.getByRole("button", { name: /查看图片 huge\.png/ }).click();
    const dlg = page.getByRole("dialog", { name: /预览 huge\.png/ });
    await expect(dlg).toBeVisible();
    await touch([[200, 30], [200, 90], [200, 160], [200, 240]]);
    await expect(dlg).toHaveCount(0);
  });

  test("下拉刷新", async ({ page, srv, errs, context }) => {
    void errs;
    await open(page, srv, "#/all");
    const list = page.locator("[data-row]").first();
    const b = (await list.boundingBox())!;
    const cdp = await context.newCDPSession(page);
    let hit = 0;
    page.on("request", (r) => { if (/\/threads(\?|$)/.test(r.url())) hit++; });
    await cdp.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [{ x: b.x + 50, y: b.y + 5 }] });
    for (let i = 1; i <= 8; i++) await cdp.send("Input.dispatchTouchEvent", { type: "touchMove", touchPoints: [{ x: b.x + 50, y: b.y + 5 + i * 25 }] });
    await expect(page.getByText("松开刷新")).toBeVisible();
    await cdp.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
    await expect.poll(() => hit).toBeGreaterThan(0);
  });
});
