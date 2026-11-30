// SOP 单一真相源同步（真后端，SOP §0）：新机器「SOP 未上报」→ 报旧版本「SOP 落后（醒目）」→ 报当前版本「SOP 已同步」，
// 全程不刷新（SSE 唤醒机器列表）；详情页落后提示条；桌面 1440 与手机 390 不横向溢出。
import { test, expect, open, mkMachine, http } from "./fx";

for (const vp of [{ name: "桌面", width: 1440, height: 900 }, { name: "手机", width: 390, height: 844 }]) {
  test(`${vp.name}：SOP 未上报 → 落后 → 已同步 实时显示`, async ({ page, srv, request, errs }) => {
    void errs;
    await page.setViewportSize({ width: vp.width, height: vp.height });
    const mid = "sop-" + vp.width;
    const a = await mkMachine(request, srv, mid);
    const cur = (await http("GET", srv.base + "/api/v1/dispatch/docs", undefined, { "X-Dispatch-Key": srv.ids.machines[mid]! })).json.sop_version as string;
    expect(cur).toMatch(/^[0-9a-f]{12}$/);
    await open(page, srv, "#/");
    const card = page.locator(`button[title^="${mid}"]`).first();
    await expect(card.getByTestId("sop-pill")).toHaveText("SOP 未上报");
    const r = await a.post("/heartbeat", { sop_version: "0123456789ab" });
    expect((r.sop_sync as { synced: boolean }).synced).toBe(false);
    await expect(card.getByTestId("sop-pill")).toHaveText(`SOP 落后（v0123456→v${cur.slice(0, 7)}）`, { timeout: 15000 });
    if (vp.width >= 1024) {
      const tag = page.locator(`[data-mrow="${mid}"]`).getByTestId("sop-tag");
      await expect(tag).toHaveText("SOP 落后");
      await expect(tag).toHaveAttribute("data-state", "behind");
      expect(await tag.evaluate((el) => el.getBoundingClientRect().height)).toBeLessThanOrEqual(18);
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
    await open(page, srv, `#/m/${mid}/info`);
    await expect(page.getByTestId("sop-banner")).toContainText("SOP 落后");
    await a.post("/heartbeat", { sop_version: cur });
    await expect(page.getByTestId("sop-banner")).toHaveCount(0, { timeout: 15000 });
    await expect(page.getByTestId("sop-pill").first()).toHaveText(`SOP 已同步（v${cur.slice(0, 7)}）`);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
  });
}
