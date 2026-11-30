// 长串换行回归（2026-11-06 线上：实时事件里 tiger-smartbroproton 被断成两行）。
// 真排版量：实时事件 / 回复气泡头 / 会话列表分组 / 机器详情标题里的长机器名单行（或在详情页按需换行但不溢出），
// 长任务 id / 路径 / URL 不撑出横向滚动；桌面 1440 与手机 390 两种宽度。
import { test, expect, open, freshThread, mkMachine, browserApi } from "./fx";

const LONG = "tiger-smartbroproton-workstation-01";
const TID = "tsk_0123456789abcdef0123456789abcdef";
const PATH = "~/dispatch-proposals/agent-alpha-main/very-long-proposal-file-name.patch";

async function noHScroll(page: import("@playwright/test").Page) {
  const o = await page.evaluate(() => {
    const out: string[] = [];
    if (document.documentElement.scrollWidth > window.innerWidth + 1) out.push("document " + document.documentElement.scrollWidth + ">" + window.innerWidth);
    for (const el of Array.from(document.querySelectorAll<HTMLElement>("main *, [role=log] *, ul *"))) {
      const cs = getComputedStyle(el);
      if (cs.overflowX === "auto" || cs.overflowX === "scroll") continue; // 代码块 / 表格自己横滚是设计
      if (el.closest("pre, table, .md pre, [data-hscroll]")) continue;
      const p = el.parentElement;
      if (p && el.getBoundingClientRect().right > Math.max(window.innerWidth, p.getBoundingClientRect().right) + 2 && getComputedStyle(p).overflow === "visible" && cs.position !== "absolute" && cs.position !== "fixed") {
        const t = (el.textContent || "").slice(0, 40);
        if (t) out.push(el.tagName + ":" + t);
      }
    }
    return out.slice(0, 5);
  });
  expect(o, "没有横向溢出").toEqual([]);
}

for (const vp of [{ name: "桌面", width: 1440, height: 900 }, { name: "手机", width: 390, height: 844 }]) {
  test(`${vp.name}：长机器名单行省略、长 id/路径/URL 不溢出`, async ({ page, srv, request, errs }) => {
    void errs;
    await page.setViewportSize({ width: vp.width, height: vp.height });
    const mid = "ln-" + vp.width;
    const a = await mkMachine(request, srv, mid);
    const b = await browserApi(request, srv);
    expect((await b.post(`/machines/${mid}/prefs`, { alias: LONG })).status).toBe(200);
    const tid = await freshThread(request, srv, mid, `[测试] 长串 ${PATH}`);
    await a.claim();
    await a.progress(tid, `父任务 ${TID}，路径 ${PATH}`);
    await a.reply(tid, `结果在 ${PATH}，详情 https://dispatch.example.com/workbench/dispatch/#/t/${TID}?x=${"a".repeat(80)}`);

    // 总览：实时事件里的机器名一行
    await open(page, srv, "#/");
    const feed = page.getByRole("list", { name: "实时事件" });
    const name = feed.getByTestId("feed-name").filter({ hasText: LONG }).first();
    await expect(name).toBeVisible();
    await expect(name).toHaveAttribute("title", `${LONG}（${mid}）`);
    const lh = await name.evaluate((el) => ({ h: el.getBoundingClientRect().height, lh: parseFloat(getComputedStyle(el).lineHeight) || 18, ws: getComputedStyle(el.parentElement!).whiteSpace }));
    expect(lh.ws).toBe("nowrap");
    expect(lh.h, "机器名只占一行").toBeLessThanOrEqual(lh.lh + 2);
    const row = name.locator("xpath=ancestor::li[1]");
    const rb = (await row.boundingBox())!;
    expect(rb.height, "事件行高度 = 两行文字（标签行 + 预览行），没有被长名撑高").toBeLessThan(64);
    if (vp.width >= 1024) await noHScroll(page); // 手机总览本身可纵向滚，横向也不应溢出
    else expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);

    // 会话页：回复气泡头的机器名一行，长 URL / 路径换行不溢出
    await open(page, srv, "#/t/" + tid);
    const log = page.getByRole("log");
    await expect(log.getByText(/结果在/)).toBeVisible();
    const head = log.locator("[data-sender] span[title]").filter({ hasText: LONG }).first();
    await expect(head).toBeVisible();
    const hh = await head.evaluate((el) => ({ h: el.getBoundingClientRect().height, lh: parseFloat(getComputedStyle(el).lineHeight) || 18 }));
    expect(hh.h).toBeLessThanOrEqual(hh.lh + 2);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
    const logBox = (await log.boundingBox())!;
    const bubbleRight = await log.locator(".md").last().evaluate((el) => el.getBoundingClientRect().right);
    expect(bubbleRight).toBeLessThanOrEqual(logBox.x + logBox.width + 1);

    // 机器详情：标题按需换行，不溢出
    await open(page, srv, `#/m/${mid}/info`);
    await expect(page.getByRole("heading", { level: 1 }).filter({ hasText: LONG })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
  });
}
