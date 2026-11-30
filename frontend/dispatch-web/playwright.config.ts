import { defineConfig, devices } from "@playwright/test";

// 沙盒：PLAYWRIGHT_BROWSERS_PATH=/workspace/.pw（chromium-headless-shell 1217），中文字体见 /workspace/.fonts/env.sh
export default defineConfig({
  testDir: "e2e",
  outputDir: "../results/pw-out",
  timeout: 45_000,
  expect: { timeout: 8_000, toHaveScreenshot: { maxDiffPixelRatio: 0.012, animations: "disabled", caret: "hide" } },
  fullyParallel: false,
  workers: 2,
  retries: 0,
  reporter: [["list"], ["json", { outputFile: "../results/playwright.json" }]],
  snapshotPathTemplate: "../e2e-baseline/{testFilePath}/{arg}-{projectName}{ext}",
  use: { timezoneId: "Asia/Shanghai", locale: "zh-CN", trace: "off", screenshot: "only-on-failure", actionTimeout: 8_000 },
  projects: [
    { name: "desktop", use: { ...devices["Desktop Chrome"], viewport: { width: 1440, height: 900 } }, testIgnore: /mobile\.spec/ },
    { name: "m390", use: { ...devices["Pixel 7"], viewport: { width: 390, height: 844 }, deviceScaleFactor: 2 }, testMatch: /(mobile|visual|a11y)\.spec/ },
    { name: "m360", use: { ...devices["Pixel 7"], viewport: { width: 360, height: 780 }, deviceScaleFactor: 2 }, testMatch: /(mobile|visual|a11y)\.spec/ },
  ],
});
