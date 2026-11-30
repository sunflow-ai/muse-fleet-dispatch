import { test, expect, open } from "./fx";

test.describe("附件与预览面板", () => {
  test("多图网格（+N）、大图、PDF/文本/不支持类型的文件卡、损坏图片降级", async ({ page, srv, errs }) => {
    void errs;
    const id = (srv.ids as unknown as { attach: string }).attach;
    await open(page, srv, "#/t/" + id);
    const log = page.getByRole("log");
    await expect(log.getByRole("group", { name: /张图片/ }).first()).toBeVisible();
    await expect(log.getByText(/^\+\d+$/).first()).toBeVisible();
    await expect(log.getByText("big.pdf")).toBeVisible();
    await expect(log.getByText(/200 页/).first()).toBeVisible();
    await expect(log.getByText("bundle.zip")).toBeVisible();
    await expect(log.getByRole("button", { name: "预览 bundle.zip" })).toBeDisabled();
    await expect(log.getByRole("link", { name: "下载 bundle.zip" })).toHaveAttribute("href", /download=1/);
    await expect(log.getByText("图片无法显示").first()).toBeVisible({ timeout: 10000 });
  });

  test("图片预览：缩放、左右切换、拖宽、Esc 关闭", async ({ page, srv, errs }) => {
    void errs;
    const id = (srv.ids as unknown as { attach: string }).attach;
    await open(page, srv, "#/t/" + id);
    await page.getByRole("button", { name: /查看图片 huge\.png/ }).click();
    const pv = page.getByRole("complementary", { name: /预览 huge\.png/ });
    await expect(pv).toBeVisible();
    await expect(pv.getByText("4000×3000")).toBeVisible();
    await pv.getByRole("button", { name: "放大" }).click();
    await expect(pv.getByRole("button", { name: "重置缩放" })).toHaveText("125%");
    await page.keyboard.press("ArrowRight");
    await expect(page.getByRole("complementary", { name: /预览 grid0\.png/ })).toBeVisible();
    const w0 = (await page.getByRole("complementary", { name: /预览/ }).boundingBox())!.width;
    const sep = page.getByRole("separator", { name: "拖动调整预览宽度" });
    const b = (await sep.boundingBox())!;
    await page.mouse.move(b.x + 2, b.y + 200);
    await page.mouse.down();
    await page.mouse.move(b.x - 150, b.y + 200, { steps: 6 });
    await page.mouse.up();
    const w1 = (await page.getByRole("complementary", { name: /预览/ }).boundingBox())!.width;
    expect(w1).toBeGreaterThan(w0 + 100);
    await page.keyboard.press("Escape");
    await expect(page.getByRole("complementary", { name: /预览/ })).toHaveCount(0);
  });

  test("PDF 预览：pdf.js 分页（200 页大文件只渲染当前页）", async ({ page, srv, errs }) => {
    void errs;
    const id = (srv.ids as unknown as { attach: string }).attach;
    await open(page, srv, "#/t/" + id);
    await page.getByRole("button", { name: "预览 big.pdf" }).click();
    const pv = page.getByRole("complementary", { name: /预览 big\.pdf/ });
    await expect(pv.getByText("/ 200 页")).toBeVisible({ timeout: 15000 });
    await pv.getByRole("button", { name: "下一页" }).click();
    await expect(pv.getByRole("spinbutton", { name: "页码" })).toHaveValue("2");
    await pv.getByRole("spinbutton", { name: "页码" }).fill("150");
    await expect(pv.getByLabel("第 150 页")).toBeVisible();
    const painted = await pv.locator("canvas").evaluate((c: HTMLCanvasElement) => c.width > 0 && c.height > 0);
    expect(painted).toBe(true);
  });

  test("文本 / 代码 / Markdown / JSON 预览高亮", async ({ page, srv, errs }) => {
    void errs;
    await open(page, srv, "#/t/" + srv.ids.rich);
    await page.getByRole("button", { name: "预览 data.json" }).click();
    const pv = page.getByRole("complementary", { name: /预览 data\.json/ });
    await expect(pv.locator(".hljs-attr").first()).toBeVisible({ timeout: 10000 });
    await page.keyboard.press("ArrowRight");
    await expect(page.getByRole("complementary", { name: /预览 run\.py/ }).locator(".hljs-keyword").first()).toBeVisible();
    await page.keyboard.press("ArrowLeft");
    await page.keyboard.press("ArrowLeft");
    await expect(page.getByRole("complementary", { name: /预览 notes\.md/ }).getByRole("heading", { name: "笔记" })).toBeVisible();
  });
});
