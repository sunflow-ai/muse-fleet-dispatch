// 视觉回归基线 + 交付截图（深浅色 × 桌面 1440 / 手机 390×844 / 360×780）。时间、心跳这类会变的文字遮罩掉。
import { test, expect, open, startSrv, login, http, type Srv } from "./fx";

// 基线要确定：用独立的新 harness（全新灌数），不和同 worker 里其他用例共用（它们会加机器、加会话，总览就不同了）
let own: Srv;
test.beforeAll(async () => { test.setTimeout(90_000); own = await startSrv(); });
test.afterAll(() => { own?.stop(); });

const SHOTS = "/workspace/work/workbench/dispatch/fe2/shots";
const SCREENS = (ids: Record<string, unknown>) => [
  ["overview", "#/"], ["thread", "#/t/" + ids.rich], ["approval", "#/t/" + ids.approval], ["attach", "#/t/" + ids.attach],
  ["new", "#/m/studio/new"], ["machine", "#/m/hatch/info"], ["all", "#/all"],
] as const;

for (const theme of ["light", "dark"] as const) {
  test(`截图与视觉基线（${theme}）`, async ({ page, context, errs }, info) => {
    test.setTimeout(120_000);
    void errs;
    const srv = own;
    await login(context, srv);
    await page.emulateMedia({ colorScheme: theme, reducedMotion: "reduce" });
    await page.addInitScript((t) => localStorage.setItem("hark-theme", t), theme);
    for (const [name, hash] of SCREENS(srv.ids as unknown as Record<string, unknown>)) {
      // 状态文字随心跳年龄变（<90 秒「心跳 N 秒前」，之后「最近 N 分钟前在线」更长，360 宽会折行改变遮罩高度）→ 截图前让 hatch 刚心跳过，基线才确定
      await http("POST", srv.base + "/api/v1/dispatch/heartbeat", {}, { "X-Dispatch-Key": srv.ids.machines.hatch as string, "X-Dispatch-Protocol": "2" });
      await open(page, srv, hash);
      await page.waitForTimeout(900);
      const mask = [page.locator("time"), page.locator("[data-conn]"), page.locator(".tnum"), page.getByText(/心跳|分钟前|秒前|小时前|已跑|用时|后过期/),
        page.locator("dd").filter({ hasText: /识别|\d{2}:\d{2}:\d{2}/ })];  // 机器详情：协议「刚刚识别 / N 分钟前识别」、心跳与接入时间（秒级会变）
      await page.screenshot({ path: `${SHOTS}/${info.project.name}-${theme}-${name}.png`, mask });
      await expect(page).toHaveScreenshot(`${name}-${theme}.png`, { mask, fullPage: false });
    }
  });
}
