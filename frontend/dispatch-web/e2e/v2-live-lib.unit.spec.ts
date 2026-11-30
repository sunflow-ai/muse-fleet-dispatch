// v2-live-lib.unit.spec.ts — v2-live-lib.ts 的自包含单元测试（不依赖 live 环境）。
//
// 本地 HTTP 服务器 + 假面板页，验证修复轮的两个 harness 决策：
//   (a) waitLiveReady：发送前等 live 分支就绪（pill / /history 响应），否则 fail loudly；
//   (b) sendProbe fallback：点击前先确认发送真的没出去（DOM 探针 + 精确按钮名），
//       确认不了就抛错，绝不盲点（盲点可能点中「打断并发送」）。
//
// 运行：npx playwright test e2e/v2-live-lib.unit.spec.ts
// 注意：本文件不碰任何真机器、真 daemon，任何时间都可跑。
import { test, expect, type Page } from "@playwright/test";
import { createServer, type Server } from "node:http";
import { openMachine, sendProbe, SSE_TAP_SCRIPT, probeReplyText, countUserBubblesWith, waitProbeConfirmed, fineSnapshot } from "./v2-live-lib";

const PROBE = "v2e2e-unit-probe-001 猫的思考";

/** 假面板页：只复现 sendProbe / waitLiveReady 依赖的最小行为（textbox、log、按钮、pill）。 */
function fakePage(mode: string): string {
  return `<!doctype html><html><head><meta charset="utf-8"><title>fake panel</title></head><body>
<div id="pill"></div>
<div role="log" aria-label="会话消息" id="log"></div>
<textarea aria-label="Enter 发送，Shift+Enter 换行" id="composer"></textarea>
<div id="btns"></div>
<script>
window.__clicked = undefined;
var mode = ${JSON.stringify(mode)};
var log = document.getElementById("log");
var box = document.getElementById("composer");
var btns = document.getElementById("btns");
var pill = document.getElementById("pill");
function bubble(text) {
  var d = document.createElement("div");
  d.setAttribute("data-sender", "me");
  d.textContent = text;
  log.appendChild(d);
}
function mkBtn(label, onClick) {
  var b = document.createElement("button");
  b.textContent = label;
  b.addEventListener("click", onClick);
  btns.appendChild(b);
  return b;
}
if (mode === "pill-late") {
  setTimeout(function () { pill.textContent = "全双工直通"; }, 2000);
} else if (mode === "history-only") {
  fetch("/api/v1/dispatch/live/m/history").catch(function () {});
} else if (mode === "enter-dead") {
  pill.textContent = "全双工直通";
  mkBtn("发送", function () { window.__clicked = "send"; bubble(box.value); });
} else if (mode === "bubble-no-fetch") {
  pill.textContent = "全双工直通";
  // Enter：气泡已渲染（发送已出去），但不走 /live fetch（tap 收不到 __input_start）。
  box.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); bubble(box.value); box.value = ""; }
  });
  // 按钮仍是精确的「发送」且可用（假页简化：只隔离“DOM 已有探针时不许点”这一决策）。
  mkBtn("发送", function () { window.__clicked = "send"; });
} else if (mode === "enter-dead-busy") {
  pill.textContent = "正在回复";
  mkBtn("打断并发送", function () { window.__clicked = "interrupt-send"; });
} else if (mode === "pill-never") {
  // 无 pill、无 history：waitLiveReady 必须超时抛错。
}
</script></body></html>`;
}

let server: Server;
let base = "";
let currentMode = "pill-late";

test.beforeAll(async () => {
  server = createServer((_req, res) => {
    res.writeHead(200, { "Content-Type": "text/html; charset=utf-8" });
    res.end(fakePage(currentMode));
  });
  await new Promise<void>((r) => server.listen(0, "127.0.0.1", r));
  const addr = server.address();
  base = `http://127.0.0.1:${typeof addr === "object" && addr ? addr.port : 0}`;
});

test.afterAll(async () => {
  await new Promise<void>((r) => server.close(() => r()));
});

/** waitLiveReady 是修复轮新增的导出：动态导入，修前代码上 typeof 断言即失败（反向验证）。 */
async function loadWaitLiveReady() {
  const mod = (await import("./v2-live-lib")) as unknown as {
    waitLiveReady?: (page: import("@playwright/test").Page, timeoutMs?: number) => Promise<void>;
  };
  expect(typeof mod.waitLiveReady).toBe("function");
  return mod.waitLiveReady as (page: import("@playwright/test").Page, timeoutMs?: number) => Promise<void>;
}

test("waitLiveReady：pill 晚到 2 秒时等到就绪才返回", async ({ page }) => {
  currentMode = "pill-late";
  await page.addInitScript(SSE_TAP_SCRIPT);
  await page.goto(`${base}/dispatch/#/t/tid-x`, { waitUntil: "domcontentloaded" });
  const waitLiveReady = await loadWaitLiveReady();
  const t0 = Date.now();
  await waitLiveReady(page);
  expect(Date.now() - t0).toBeGreaterThanOrEqual(1500);
});

test("waitLiveReady：无 pill 但有 /history 响应时也算就绪", async ({ page }) => {
  currentMode = "history-only";
  await page.addInitScript(SSE_TAP_SCRIPT);
  await page.route("**/live/*/history", (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ messages: [] }) }),
  );
  await page.goto(`${base}/dispatch/#/t/tid-x`, { waitUntil: "domcontentloaded" });
  const waitLiveReady = await loadWaitLiveReady();
  await waitLiveReady(page, 10000);
});

test("waitLiveReady：既无 pill 又无 history 时超时抛错", async ({ page }) => {
  currentMode = "pill-never";
  await page.addInitScript(SSE_TAP_SCRIPT);
  await page.goto(`${base}/dispatch/#/t/tid-x`, { waitUntil: "domcontentloaded" });
  const waitLiveReady = await loadWaitLiveReady();
  await expect(waitLiveReady(page, 3000)).rejects.toThrow(/未就绪/);
});

test("openMachine：pill 晚到时等就绪才返回", async ({ page }) => {
  currentMode = "pill-late";
  await page.addInitScript(SSE_TAP_SCRIPT);
  const t0 = Date.now();
  await openMachine(page, base, "tid-x");
  expect(Date.now() - t0).toBeGreaterThanOrEqual(1500);
});

test("openMachine：未就绪时超时抛错（不带病继续）", async ({ page }) => {
  currentMode = "pill-never";
  await page.addInitScript(SSE_TAP_SCRIPT);
  await expect(openMachine(page, base, "tid-x", { liveReadyTimeoutMs: 3000 })).rejects.toThrow(/未就绪/);
});

test("sendProbe fallback：Enter 没反应 + 精确「发送」按钮 → 点击发送（原有行为不回归）", async ({ page }) => {
  currentMode = "enter-dead";
  await page.addInitScript(SSE_TAP_SCRIPT);
  await page.goto(`${base}/dispatch/#/t/tid-x`, { waitUntil: "domcontentloaded" });
  await sendProbe(page, PROBE);
  expect(await page.evaluate(() => (window as unknown as { __clicked?: string }).__clicked)).toBe("send");
});

test("sendProbe fallback：探针已在 DOM 里（发送已出去）→ 不许再点", async ({ page }) => {
  currentMode = "bubble-no-fetch";
  await page.addInitScript(SSE_TAP_SCRIPT);
  await page.goto(`${base}/dispatch/#/t/tid-x`, { waitUntil: "domcontentloaded" });
  await sendProbe(page, PROBE);
  expect(await page.evaluate(() => (window as unknown as { __clicked?: string }).__clicked)).toBeUndefined();
});

test("sendProbe fallback：按钮是「打断并发送」→ 拒绝点击并抛错", async ({ page }) => {
  currentMode = "enter-dead-busy";
  await page.addInitScript(SSE_TAP_SCRIPT);
  await page.goto(`${base}/dispatch/#/t/tid-x`, { waitUntil: "domcontentloaded" });
  await expect(sendProbe(page, PROBE)).rejects.toThrow(/拒绝点击/);
  expect(await page.evaluate(() => (window as unknown as { __clicked?: string }).__clicked)).toBeUndefined();
});

const HARK_PROBE = "今天是11月17日，总结一下今天 AI 圈最重要的三条新闻，每条两三句话就行。";

/** 往假页日志里种气泡（不改 fakePage：hark helper 测试自带数据）。 */
async function seedLog(page: Page, items: Array<{ sender: string; text: string }>) {
  await page.evaluate((items) => {
    const log = document.getElementById("log") as HTMLElement;
    for (const it of items) {
      const d = document.createElement("div");
      d.setAttribute("data-sender", it.sender);
      d.textContent = it.text;
      log.appendChild(d);
    }
  }, items);
}

async function loadBlank(page: Page) {
  currentMode = "pill-never";
  await page.goto(`${base}/dispatch/#/t/tid-x`, { waitUntil: "domcontentloaded" });
}

test("probeReplyText：重复探针默认取首轮回复，fromLast=true 取最新一轮", async ({ page }) => {
  await loadBlank(page);
  await seedLog(page, [
    { sender: "me", text: HARK_PROBE },
    { sender: "machine", text: "旧回复：第一条是某某模型发布。" },
    { sender: "me", text: HARK_PROBE },
    { sender: "machine", text: "新回复：今天最重要的三条新闻是……" },
  ]);
  expect(await probeReplyText(page, HARK_PROBE)).toContain("旧回复");
  expect(await probeReplyText(page, HARK_PROBE, true)).toContain("新回复");
});

test("countUserBubblesWith：只计用户气泡，回复引用探针不计", async ({ page }) => {
  await loadBlank(page);
  await seedLog(page, [
    { sender: "me", text: HARK_PROBE },
    { sender: "machine", text: `你问的“${HARK_PROBE}”，我来回答：第一条……` },
    { sender: "me", text: HARK_PROBE },
  ]);
  expect(await countUserBubblesWith(page, HARK_PROBE)).toBe(2);
  expect(await countUserBubblesWith(page, "不存在的探针")).toBe(0);
});

test("waitProbeConfirmed：探针在且无“发送中…”时立即确认", async ({ page }) => {
  await loadBlank(page);
  await seedLog(page, [{ sender: "me", text: HARK_PROBE }]);
  expect(await waitProbeConfirmed(page, HARK_PROBE, 5000)).toBe(true);
});

test("waitProbeConfirmed：探针在但有“发送中…”时超时返回 false", async ({ page }) => {
  await loadBlank(page);
  await seedLog(page, [{ sender: "me", text: `${HARK_PROBE}\n\n发送中…` }]);
  expect(await waitProbeConfirmed(page, HARK_PROBE, 1200)).toBe(false);
});

test("fineSnapshot：fromLast=true 时标签落在最新一轮", async ({ page }) => {
  await loadBlank(page);
  await seedLog(page, [
    { sender: "me", text: HARK_PROBE },
    { sender: "machine", text: "旧回复正文" },
    { sender: "me", text: HARK_PROBE },
    { sender: "machine", text: "新回复正文" },
  ]);
  const cursor = { ev: 0, hist: 0 };
  const snap = await fineSnapshot(page, Date.now(), HARK_PROBE, cursor, true);
  const pu = snap.items.find((it) => it.tag === "probe-user");
  const pr = snap.items.find((it) => it.tag === "probe-reply");
  expect(pu?.i).toBe(2);
  expect(pr?.i).toBe(3);
  expect(pr?.head40).toContain("新回复正文");
});
