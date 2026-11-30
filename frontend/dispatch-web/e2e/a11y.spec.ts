import AxeBuilder from "@axe-core/playwright";
import { test, expect, open } from "./fx";

const PAGES = (ids: Record<string, unknown>) => [
  ["总览", "#/"], ["全部会话", "#/all"], ["富会话", "#/t/" + ids.rich], ["需批准", "#/t/" + ids.approval], ["附件", "#/t/" + ids.attach],
  ["新会话", "#/m/studio/new"], ["机器详情", "#/m/hatch/info"],
] as const;

for (const theme of ["light", "dark"] as const) {
  test(`axe：无 critical / serious 问题（${theme}）`, async ({ page, srv, errs }) => {
    test.setTimeout(120_000);
    void errs;
    await page.emulateMedia({ colorScheme: theme });
    const bad: string[] = [];
    for (const [name, hash] of PAGES(srv.ids as unknown as Record<string, unknown>)) {
      await open(page, srv, hash);
      await page.waitForTimeout(600);
      const r = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "best-practice"]).analyze();
      for (const v of r.violations.filter((x) => x.impact === "critical" || x.impact === "serious")) {
        bad.push(`${name}: [${v.impact}] ${v.id} ×${v.nodes.length} ${v.nodes.slice(0, 2).map((n) => n.target.join(" ")).join(" | ")}`);
      }
    }
    expect(bad).toEqual([]);
  });
}
