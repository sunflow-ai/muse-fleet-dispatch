// v2-sync-live.spec.ts — E2E simulation driving the REAL dispatch panel as a
// real user (Phase 4, v2 sync rebuild).
//
// SAFETY: every test in this file SKIPS unless V2_E2E_LIVE=1 is set, so a plain
// `npx playwright test` run never touches the live panel. Injection scenarios
// additionally require V2_E2E_INJECT=1 + --box <one box> and pass the scheduler
// guard (no run 01:00-03:59 CST, no run during a rhythm-scheduler pause cycle
// or within 20 min of a box deadline, one box at a time).
//
// Run via the flag runner (do not call playwright directly):
//   node e2e/v2-run.mjs --machines agent-alpha,agent-beta --read-only --scenarios history
//   node e2e/v2-run.mjs                                   # all machines, all scenarios
//   node e2e/v2-run.mjs --inject daemon-kill --box edge-box-3    # injection (Phase 4 only)
//
// What it asserts (v2 contract, see v2-design.md §2.7/§2.8/§2.10):
//   history   — panel loads, history renders, time-to-first/full-history measured
//   send      — per-hop timings (gateway queued -> daemon sent -> first delta ->
//               done), trace_id logged, reply renders COMPLETE, state machine done
//   interrupt — mid-stream stop renders "已打断" + partial text, never as complete
//   click     — SAFE controls only (the `r` keyboard shortcut); never approval /
//               confirm / decision buttons; verifies no send was triggered.
//               NOTE: the overview "刷新" button (Overview.tsx:75) only calls
//               ov.refetch() and shows NO toast — the "已刷新" toast fires ONLY
//               on the `r` shortcut (App.tsx:440). The old button-click assertion
//               could never pass (E2E 1117-051719); the scenario presses `r` instead.
//               `r` is safe: useHotkeys ignores keys typed in inputs (hooks.ts:37).
//   esc       — ESC + close window mid-stream + reopen: re-syncs, no lost or
//               duplicated messages, no stuck "sending"
//   mount     — 双渲染修复（2026-11-17）：agent-alpha only。过期缓存不直接渲染
//               （先骨架，等首轮询只渲染一次）；新鲜缓存 0ms 渲染、首轮询
//               只追加不整列重建；未贴底时窗口滑动锚定滚动位置。路由拦截
//               只改面板看到的 history 响应，不碰 daemon 状态；合成消息
//               在取消拦截后的下一轮询即消失。
//   inject/*  — daemon-kill / tunnel-kill / workbench-restart / primary-block
//               (opt-in only; each has timed self-recovery built in)
//
// Logs: results/v2-e2e/<runId>/run.jsonl (per-step timings, trace ids, pass/fail)
//       + summary.json. Screenshots on failure only, in the same directory.
// NEVER logs message content or secrets.
//
// Location (controller): ~/tools/workbench/frontend/dispatch-web/e2e/v2-sync-live.spec.ts
// Local mirror:   ~/workspace/dispatch-sidechat/v2-e2e/v2-sync-live.spec.ts
// NEW file (Phase 4 prep, 2026-11-17). No production code modified.

import { test, expect, type BrowserContext, type Page } from "@playwright/test";
import {
  loadConfig,
  RunLog,
  gateToken,
  threadsByMachine,
  httpGetJson,
  SSE_TAP_SCRIPT,
  readTapEvents,
  readTapHistory,
  clearTap,
  logInnerText,
  countMarker,
  logItemCount,
  LOG_SEL,
  lastItemText,
  probeReplyText,
  countUserBubblesWith,
  waitProbeConfirmed,
  dumpListShape,
  dumpRawHistory,
  fineSnapshot,
  pillText,
  waitIdle,
  openMachine,
  sendProbe,
  waitTapEvent,
  traceOf,
  checkSchedulerClear,
  runCmd,
  scheduleDelayedStart,
  killDaemon,
  restartDaemon,
  daemonHealthUrl,
  daemonHealth,
  waitDaemonHealthy,
  readRoutesJson,
  portListening,
  BOX_OF_MACHINE,
  FIRST_MACHINE_OF_BOX,
  BOX_TUNNEL,
  BOX_TAILNET,
  WORKBENCH_DIR,
  type TapEvent,
} from "./v2-live-lib";

const cfg = loadConfig();
const LIVE = process.env.V2_E2E_LIVE === "1";
const INJECT = process.env.V2_E2E_INJECT === "1";

// 注入运行排除 hark 机型测试（与探针内容无关）：注入测的是失败处理，hark
// 的 SSE 状况会给失败判定加噪音；且教训 E2E 1117-105921：注入轮先跑全量
// 套件，hark/send 中断导致注入场景根本没执行。注入运行只测 6 台 muse.ai 机器。
if (INJECT) cfg.machines = cfg.machines.filter((m) => m !== "hark");

// hark 真请求探针（用户指令 2026-11-17）：hark 的测试保留，但探针必须是
// 真正的请求——像真人会问的、自然多变、有实际内容的问题；自动化格式的
// 测试探针（之前"写猫短文"那种）已被 hark 两次识破并原则拒绝，绝不再发。
// hark 是研究/总结型助手，问它今天的 AI/科技新闻是它的本职工作。
// 3 条轮换（按 runId 哈希 + 场景偏移），同一轮内 send/interrupt/esc 三项
// 探针各不相同；日期取 Asia/Shanghai 当天，自然锚定"今天"。
const HARK_PROBES = [
  "总结一下今天 AI 圈最重要的三条新闻，每条两三句话就行。",
  "AI 圈今天有什么值得关注的新模型、新产品或者大公司动态吗？简单说说。",
  "帮我看一下今天科技圈有什么大新闻，挑你觉得最重要的两三件讲讲。",
];
function harkProbeFor(scen: "send" | "interrupt" | "esc", runId: string): string {
  const off = scen === "send" ? 0 : scen === "interrupt" ? 1 : 2;
  let h = 5381;
  for (let i = 0; i < runId.length; i++) h = ((h << 5) + h + runId.charCodeAt(i)) | 0;
  const body = HARK_PROBES[(((h + off) % 3) + 3) % 3] as string;
  const date = new Date().toLocaleDateString("zh-CN", { timeZone: "Asia/Shanghai", month: "numeric", day: "numeric" });
  return `今天是${date}，${body}`;
}

test.describe.configure({ mode: "serial" });

let log: RunLog;
let ctx: BrowserContext;
let page: Page;
let threads: Record<string, string> = {};
let cookie = "";

async function shot(name: string): Promise<void> {
  try {
    await page.screenshot({ path: `${log.dir}/${name}.png` });
  } catch {
    /* best effort */
  }
}

async function failStep(mid: string, scen: string, step: string, detail: string): Promise<never> {
  log.step(mid, scen, step, "fail", { detail });
  await shot(`${mid}-${scen}-${step}`);
  throw new Error(`[${mid}/${scen}/${step}] ${detail}`);
}

// Playwright 的 test.skip() 在测试内抛 TestSkipError("Test is skipped: ...")，
// 只有抛到 runner 才算 skip（testInfo.js _runWithTimeout）；若被测试体的
// catch 吞掉再走 failStep，就会变成 FAIL。9 个测试体的 catch 须先放行它。
// （2026-11-17 实查 node_modules playwright 1.59 源码；此前 wait-idle /
// guardNow / sudo 检查里的 skip 若触发都会误报为失败，从未在实跑中触发过。）
function rethrowIfSkip(e: unknown): void {
  if ((e as Error).message.startsWith("Test is skipped")) throw e;
}

test.beforeAll(async ({ browser }) => {
  test.skip(!LIVE, "V2_E2E_LIVE=1 required — this spec drives the REAL panel");
  log = new RunLog(cfg.logDir);
  log.step("-", "-", "config", "info", {
    detail: `run=${cfg.runId} base=${cfg.base} machines=${cfg.machines.join(",")} scenarios=${cfg.scenarios.join(",")} readOnly=${cfg.readOnly} inject=${cfg.inject.join(",") || "none"} box=${cfg.injectBox || "-"}`,
  });
  const badMachines = cfg.machines.filter((m) => !(m in BOX_OF_MACHINE));
  if (badMachines.length) throw new Error(`unknown machines: ${badMachines.join(",")}`);
  cookie = "wb_gate=" + gateToken();
  threads = await threadsByMachine(cfg.base, cookie);
  const missing = cfg.machines.filter((m) => !threads[m]);
  if (missing.length) {
    log.step("-", "-", "threads", "fail", { detail: `no thread found for: ${missing.join(",")}` });
    throw new Error(`no thread found for machines: ${missing.join(",")}`);
  }
  log.step("-", "-", "threads", "pass", { detail: `${Object.keys(threads).length} machines have threads` });
  ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  await ctx.addInitScript(SSE_TAP_SCRIPT);
  await ctx.addCookies([{ name: "wb_gate", value: gateToken(), domain: "127.0.0.1", path: "/" }]);
  page = await ctx.newPage();
  page.on("pageerror", (e) => log.step("-", "-", "pageerror", "info", { detail: String(e.message).slice(0, 200) }));
});

test.afterAll(async () => {
  if (log) log.writeSummary();
  await ctx?.close().catch(() => undefined);
});

// ---------------------------------------------------------------- per-machine scenarios

for (const mid of cfg.machines) {
  test.describe(`machine ${mid}`, () => {
    const tid = () => threads[mid] as string;

    if (cfg.scenarios.includes("history")) {
      test("history: panel loads, history renders, timings measured", async () => {
        test.setTimeout(180_000);
        const scen = "history";
        try {
          const t0 = Date.now();
          const { gotoMs, composerMs } = await openMachine(page, cfg.base, tid());
          log.step(mid, scen, "page-load", "pass", { ms: gotoMs, detail: `composer visible at ${composerMs}ms` });
          // Time-to-first-history: first message item OR the empty state.
          let firstMs = -1;
          let firstCount = -1;
          const dl = Date.now() + 60000;
          while (Date.now() < dl) {
            const n = await logItemCount(page);
            if (n > 0) {
              firstMs = Date.now() - t0;
              firstCount = n;
              break;
            }
            const text = await logInnerText(page);
            if (text.includes("还没有消息")) {
              firstMs = Date.now() - t0;
              firstCount = 0;
              break;
            }
            if (text.includes("会话加载失败") || text.includes("网页历史拉不到")) {
              await failStep(mid, scen, "first-history", "history error state rendered");
            }
            await page.waitForTimeout(500);
          }
          if (firstMs < 0) await failStep(mid, scen, "first-history", "no message item or empty state in 60s");
          log.step(mid, scen, "first-history", "pass", { ms: firstMs, detail: `items=${firstCount}` });
          // Time-to-full-history: item count stable across two 1s-apart reads.
          let fullMs = firstMs;
          let prev = firstCount;
          let stable = 0;
          const dl2 = Date.now() + 20000;
          while (Date.now() < dl2 && stable < 2) {
            await page.waitForTimeout(1000);
            const n = await logItemCount(page);
            if (n === prev) stable++;
            else {
              stable = 0;
              prev = n;
            }
          }
          fullMs = Date.now() - t0;
          log.step(mid, scen, "full-history", "pass", { ms: fullMs, detail: `items=${prev} stable=${stable >= 2}` });
          // The SSE tap is load-bearing for Phase 4 send timings — prove it
          // captures /history responses here, while the run is still read-only.
          const tapHist = await readTapHistory(page);
          if (tapHist.length === 0) await failStep(mid, scen, "sse-tap", "fetch tap captured no /history responses (tap broken?)");
          const firstOk = tapHist.find((h) => h.count >= 0);
          if (!firstOk) await failStep(mid, scen, "sse-tap", `tap captured ${tapHist.length} history responses but none parsed (count=-1)`);
          log.step(mid, scen, "sse-tap", "pass", { ms: firstOk.ms, detail: `history responses captured=${tapHist.length} first_count=${firstOk.count}` });
          const pill = await pillText(page);
          log.step(mid, scen, "pill", "info", { detail: pill || "(no pill text found)" });
        } catch (e) {
          rethrowIfSkip(e);
          if ((e as Error).message.startsWith(`[${mid}/${scen}/`)) throw e;
          await failStep(mid, scen, "history", String((e as Error).message).slice(0, 300));
        }
      });
    }

    if (cfg.scenarios.includes("send")) {
      test("send: receipt, per-hop timings, complete reply, done state", async () => {
        test.setTimeout(cfg.sendTimeoutMs + 240_000);
        const scen = "send";
        try {
          await openMachine(page, cfg.base, tid());
          if (!(await waitIdle(page, 120000))) {
            log.step(mid, scen, "wait-idle", "skip", { detail: "machine still generating after 120s — not interrupting live traffic" });
            test.skip();
          }
          const isHark = mid === "hark";
          const marker = `[v2-e2e ${cfg.runId} ${mid}]`;
          // hark 探针是真请求（无 [v2-e2e] 标记前缀）；其余机器保持自动化探针。
          const probe = isHark ? harkProbeFor("send", cfg.runId) : `${marker} 请只回“收到”两个字，不要多说。`;
          const locator = isHark ? probe : marker;
          await clearTap(page);
          const tSend = await sendProbe(page, probe);
          log.step(mid, scen, "send-posted", "info", { detail: isHark ? `hark real-request probe: ${probe}` : `probe marker ${marker}` });
          const queued = await waitTapEvent(page, (e) => e.type === "status" && e.status === "queued", tSend, 20000);
          if (!queued) await failStep(mid, scen, "gateway-receipt", "no queued event in 20s — is the v2 gateway live?");
          log.step(mid, scen, "gateway-receipt", "pass", { ms: (queued as TapEvent).t - tSend });
          const sent = await waitTapEvent(page, (e) => e.type === "status" && e.status === "sent", tSend, 40000);
          if (!sent) await failStep(mid, scen, "dom-sent", "no sent (DOM delivery receipt) event in 40s");
          const sentEv = sent as TapEvent;
          log.step(mid, scen, "dom-sent", "pass", {
            ms: sentEv.t - tSend,
            trace_id: sentEv.trace_id,
            detail: `dom_msg_id=${sentEv.dom_msg_id ? "present" : "MISSING"} seq=${sentEv.seq ?? "absent"}`,
          });
          if (isHark) {
            // hark 送达校验（text 形态）：hark 恒无 dom_msg_id（client.py:140 设计内
            // 形态），不以此为据。两条送达证据：① sent 事件带 seq（daemon 在 sent
            // 时分配 turn seq 并盖章：_turn_apply_event 先分配、_turn_enrich 后
            // 盖章，故 sent 的 seq 恒 ≥1；部署实证 hark/send sent 事件 seq=1）；
            // ② 探针出现在正式历史里（乐观气泡被替换，"发送中…"消失）。DOM 证据
            // 走面板渲染的历史（即网关透传的 daemon 消息，不另开直连 daemon 的
            // 旁路——旁路会绕过网关的 failover）。
            if (sentEv.seq === undefined || sentEv.seq === null || sentEv.seq < 1) {
              await failStep(mid, scen, "dom-sent", `sent event seq missing or 0 (seq=${sentEv.seq ?? "absent"}; hark text-form delivery receipt incomplete)`);
            }
            const confirmed = await waitProbeConfirmed(page, probe, 30000);
            if (!confirmed) await failStep(mid, scen, "dom-sent", "probe not in formal history 30s after sent (hark text-form delivery unconfirmed)");
            log.step(mid, scen, "dom-sent", "pass", { detail: `hark text-form delivery: sent seq=${sentEv.seq} + probe in formal history` });
          } else if (!sentEv.dom_msg_id) {
            await failStep(mid, scen, "dom-sent", "sent event has no dom_msg_id (v2 receipt incomplete)");
          }
          if (sentEv.seq === undefined || sentEv.seq === null) {
            log.step(mid, scen, "dom-sent-seq", "info", { detail: "seq absent on sent event (pre-A1 daemon or non-turn path; A1 stamps seq>=1 on sent)" });
          }
          const firstDelta = await waitTapEvent(page, (e) => e.type === "delta", tSend, 120000);
          if (!firstDelta) await failStep(mid, scen, "first-token", "no delta in 120s");
          log.step(mid, scen, "first-token", "pass", { ms: (firstDelta as TapEvent).t - tSend });
          const done = await waitTapEvent(page, (e) => e.type === "done", tSend, cfg.sendTimeoutMs);
          if (!done) {
            const evs = await readTapEvents(page);
            const term = evs.filter((e) => e.t >= tSend - 1000 && ["error", "interrupted", "gateway_error"].includes(e.type));
            await failStep(mid, scen, "done", `no done event in ${cfg.sendTimeoutMs}ms; terminal-ish events: ${term.map((e) => e.type + "/" + (e.code || e.status || "")).join(",") || "none"}`);
          }
          const doneEv = done as TapEvent;
          const evs = await readTapEvents(page);
          const traceId = traceOf(evs.filter((e) => e.t >= tSend - 1000));
          log.step(mid, scen, "done", "pass", {
            ms: doneEv.t - tSend,
            trace_id: traceId,
            detail: `reply_len=${doneEv.text_len ?? "?"} truncated=${doneEv.truncated === true}`,
          });
          if (doneEv.truncated === true && !isHark) await failStep(mid, scen, "done", "done event has truncated=true for a 2-char probe reply");
          if (doneEv.truncated === true && isHark) log.step(mid, scen, "done", "info", { detail: "truncated=true on hark long-form reply (render check is the gate)" });
          // UI verification: reply renders complete, state machine reaches done.
          // Position rule (D3-isomorphic): the FIRST assistant bubble after
          // this turn's probe user message must contain the reply — NOT the
          // last bubble. Later live elements (e.g. a permission confirmation
          // card in the machine's real session, E2E 1117-082940) render after
          // the reply and must not break this check.
          let rendered = "";
          const dl = Date.now() + 30000;
          while (Date.now() < dl) {
            // hark：探针无标记前缀，以探针全文定位本轮（fromLast：3 条轮换，
            // 历史里可能有上一轮的同文探针）；只验有实质回复渲染，不验固定文案。
            rendered = await probeReplyText(page, locator, isHark);
            if (isHark ? rendered.trim().length >= 10 : rendered.includes("收到")) break;
            await page.waitForTimeout(1000);
          }
          if (isHark ? rendered.trim().length < 10 : !rendered.includes("收到"))
            await failStep(mid, scen, "render-complete", isHark ? `hark probe reply bubble too short/empty (len=${rendered.length})` : `probe reply bubble does not contain the reply (len=${rendered.length})`);
          await page.waitForTimeout(3000);
          const text = await logInnerText(page);
          if (text.includes("发送中…")) await failStep(mid, scen, "render-complete", 'stuck "发送中…" note after done');
          if (text.includes("正在确认是否送达")) await failStep(mid, scen, "render-complete", 'stuck "正在确认是否送达" note after done');
          const pill = await pillText(page);
          if (pill === "正在回复") await failStep(mid, scen, "render-complete", 'pill still "正在回复" 3s after done');
          log.step(mid, scen, "render-complete", "pass", { detail: `probe reply bubble len=${rendered.length}, pill=${pill || "-"}` });
        } catch (e) {
          rethrowIfSkip(e);
          if ((e as Error).message.startsWith(`[${mid}/${scen}/`)) throw e;
          await failStep(mid, scen, "send", String((e as Error).message).slice(0, 300));
        }
      });
    }

    if (cfg.scenarios.includes("interrupt")) {
      test("interrupt: mid-stream stop renders interrupted, not complete", async () => {
        test.setTimeout(300_000);
        const scen = "interrupt";
        try {
          await openMachine(page, cfg.base, tid());
          if (!(await waitIdle(page, 120000))) {
            log.step(mid, scen, "wait-idle", "skip", { detail: "machine still generating after 120s" });
            test.skip();
          }
          const isHark = mid === "hark";
          const marker = `[v2-e2e ${cfg.runId} ${mid}-long]`;
          const probe = isHark ? harkProbeFor("interrupt", cfg.runId) : `${marker} 请写一篇300字左右的短文，讲一只猫。`;
          const locator = isHark ? probe : marker;
          await clearTap(page);
          const tSend = await sendProbe(page, probe);
          const firstDelta = await waitTapEvent(page, (e) => e.type === "delta", tSend, 120000);
          if (!firstDelta) await failStep(mid, scen, "first-token", "no delta in 120s — nothing to interrupt");
          log.step(mid, scen, "first-token", "pass", { ms: (firstDelta as TapEvent).t - tSend });
          await page.waitForTimeout(1500); // let the stream run: genuinely mid-stream
          const stopBtn = page.getByRole("button", { name: "停止生成" });
          if (!(await stopBtn.isVisible().catch(() => false))) {
            await failStep(mid, scen, "stop-click", "停止生成 button not visible mid-stream");
          }
          const tStop = Date.now();
          await stopBtn.click();
          log.step(mid, scen, "stop-click", "pass", { ms: Date.now() - tStop });
          // The interrupted rendering: "已打断" note on the partial reply.
          // DIAGNOSTIC ROUND 2 (2026-11-17): dense ~150ms snapshots for the
          // first 3s after stop — the round-1 5s snapshots cannot see a 500ms
          // flash, and nothing logs whether onInterrupted set the flag. The
          // dense window decides:
          //   (A) note never appears in any snapshot  -> flag never set
          //   (B) note appears then vanishes          -> flag set, wiped by a reload
          // The dense window always runs its full 3s (no early break on first
          // sight: a flash that vanishes is (B), not a pass — the reload it
          // must survive lands at ~+1000ms, inside the window).
          const dumpDiag = async (timeline: string[]): Promise<void> => {
            const evs = await readTapEvents(page);
            const rel = evs.filter((e) => e.t >= tSend - 1000);
            const nonDelta = rel.filter((e) => e.type !== "delta" && e.type !== "ping");
            const deltas = rel.filter((e) => e.type === "delta");
            const evDump =
              `non-delta[${nonDelta.length}]: ` +
              nonDelta
                .map(
                  (e) =>
                    `t+${e.t - tStop}ms ${e.type}${e.status ? "/" + e.status : ""}${e.seq != null ? "#seq" + e.seq : ""}${e.dom_msg_id ? "#dom" : ""}${e.text_len != null ? " len" + e.text_len : ""}${e.code ? " code=" + e.code : ""}${e.trace_id ? " " + e.trace_id : ""}`,
                )
                .join(" | ") +
              ` ;; deltas=${deltas.length}` +
              (deltas.length > 0 ? ` first=t+${deltas[0]!.t - tStop}ms last=t+${deltas[deltas.length - 1]!.t - tStop}ms` : "");
            const hist = await readTapHistory(page);
            const histDump = hist
              .filter((h) => h.t >= tStop - 1000)
              .map((h) => `t+${h.t - tStop}ms count=${h.count} gen=${h.generating} ch=${h.changed} ${h.ms}ms`)
              .join(" | ");
            const shape = await dumpListShape(page);
            const raw = await dumpRawHistory(page, cfg.base, mid);
            log.step(mid, scen, "diag-timeline", "info", { detail: timeline.join(" ;; ") || "(no snapshots)" });
            log.step(mid, scen, "diag-tap", "info", { detail: evDump });
            log.step(mid, scen, "diag-history", "info", { detail: histDump || "(no history responses since stop)" });
            log.step(mid, scen, "diag-list", "info", { detail: JSON.stringify(shape) });
            log.step(mid, scen, "diag-raw-history", "info", { detail: JSON.stringify(raw) });
          };
          let interrupted = false;
          let firstSeenAt = -1;
          let vanishedAt = -1;
          const fineTimeline: string[] = [];
          const cursor = { ev: 0, hist: 0 };
          const fineEnd = tStop + 3000;
          while (Date.now() < fineEnd) {
            try {
              const snap = await fineSnapshot(page, tStop, locator, cursor, isHark);
              const tail = snap.items
                .slice(-4)
                .map(
                  (it) =>
                    `#${it.i}[${it.sender} len=${it.len} ${it.note}${it.tag ? " " + it.tag : ""}${it.head40 ? " «" + it.head40 + "»" : ""}]`,
                )
                .join(" ");
              fineTimeline.push(
                `t+${snap.dt}ms pill=${snap.pill} n=${snap.count} note=${snap.noteSeen ? "YES" : "-"} ${tail}` +
                  (snap.evs.length ? ` | ev: ${snap.evs.join("; ")}` : "") +
                  (snap.hist.length ? ` | ${snap.hist.join("; ")}` : ""),
              );
              if (snap.noteSeen) {
                if (firstSeenAt < 0) firstSeenAt = snap.dt;
              } else if (firstSeenAt >= 0 && vanishedAt < 0) {
                vanishedAt = snap.dt;
              }
            } catch {
              /* best effort — a missed snapshot must not fail the scenario */
            }
            await page.waitForTimeout(120);
          }
          // Raw history (id/seq/cid ground truth) at the end of the dense window.
          const rawFine = await dumpRawHistory(page, cfg.base, mid);
          log.step(mid, scen, "diag-fine-timeline", "info", { detail: fineTimeline.join(" ;; ") || "(no fine snapshots)" });
          log.step(mid, scen, "diag-raw-history-fine", "info", { detail: JSON.stringify(rawFine) });
          if (firstSeenAt >= 0 && vanishedAt >= 0) {
            // (B): the note flashed, then a reload wiped it.
            await dumpDiag(fineTimeline);
            await failStep(
              mid,
              scen,
              "render-interrupted",
              `(B) "已打断" flashed at +${firstSeenAt}ms then vanished at +${vanishedAt}ms — flag was set, wiped by a reload`,
            );
          }
          if (firstSeenAt >= 0) {
            // Note appeared and persisted through the whole dense window
            // (covers the +500ms reload and ~2 more polls).
            interrupted = true;
          } else {
            // (A) candidate: never appeared in the dense window. Keep the
            // original 30s coarse wait for completeness, then fail with the
            // dense evidence attached.
            const dl = tStop + 30000;
            const shapeTimeline: string[] = [];
            let lastSnap = 0;
            while (Date.now() < dl) {
              const text = await logInnerText(page);
              if (text.includes("已打断")) {
                interrupted = true;
                firstSeenAt = Date.now() - tStop;
                break;
              }
              const now = Date.now();
              if (now - lastSnap >= 5000) {
                lastSnap = now;
                try {
                  const s = await dumpListShape(page);
                  shapeTimeline.push(
                    `t+${now - tStop}ms pill=${s.pill} n=${s.count} ` +
                      s.items.map((it) => `#${it.i}[${it.sender} len=${it.len} ${it.note}]`).join(" "),
                  );
                } catch {
                  /* best effort */
                }
              }
              await page.waitForTimeout(1000);
            }
            if (!interrupted) {
              await dumpDiag(shapeTimeline);
              await failStep(mid, scen, "render-interrupted", '(A) no "已打断" note within 30s of stop (dense 3s window: never appeared once)');
            }
          }
          const evs = await readTapEvents(page);
          const traceId = traceOf(evs.filter((e) => e.t >= tSend - 1000));
          const hasInterruptedEv = evs.some((e) => e.t >= tSend - 1000 && e.type === "interrupted");
          const partial = await lastItemText(page);
          if (partial.length < 2) await failStep(mid, scen, "render-interrupted", "partial reply text missing after interrupt");
          log.step(mid, scen, "render-interrupted", "pass", {
            ms: Date.now() - tStop,
            trace_id: traceId,
            detail: `partial_len=${partial.length} interrupted_event=${hasInterruptedEv} note_first_seen=+${firstSeenAt}ms`,
          });
          // Must NOT be presented as complete: no done event for this turn.
          const hasDone = evs.some((e) => e.t >= tSend - 1000 && e.type === "done");
          if (hasDone) await failStep(mid, scen, "not-complete", "done event arrived for an interrupted turn");
          log.step(mid, scen, "not-complete", "pass", { detail: "no done event after interrupt" });
        } catch (e) {
          rethrowIfSkip(e);
          if ((e as Error).message.startsWith(`[${mid}/${scen}/`)) throw e;
          await failStep(mid, scen, "interrupt", String((e as Error).message).slice(0, 300));
        }
      });
    }

    if (cfg.scenarios.includes("click")) {
      test("click: SAFE control only (r shortcut refresh) — never approval/confirm", async () => {
        test.setTimeout(120_000);
        const scen = "click";
        try {
          // SAFE CONTROL (documented): press `r` — the refresh keyboard shortcut
          // (App.tsx:440: qc.invalidateQueries + toast "已刷新"). It sends nothing,
          // confirms nothing, and cannot act on any machine. No button is clicked
          // by this scenario — in particular never any approval / confirm /
          // decision button on a real action. (The overview "刷新" button only
          // calls ov.refetch() and shows no toast, so it cannot prove the refresh
          // happened; the old button-click assertion could never pass, E2E 1117-051719.)
          await page.goto(`${cfg.base}/dispatch/#/`, { waitUntil: "domcontentloaded" });
          const before = (await readTapEvents(page)).filter((e) => e.type === "__input_start").length;
          await page.keyboard.press("r");
          await expect(page.getByText("已刷新").first()).toBeVisible({ timeout: 10000 });
          log.step(mid, scen, "safe-refresh", "pass", { detail: 'pressed "r" shortcut; toast "已刷新" shown' });
          await page.waitForTimeout(2000);
          const after = (await readTapEvents(page)).filter((e) => e.type === "__input_start").length;
          if (after !== before) await failStep(mid, scen, "no-send", "a send was triggered by the safe click");
          log.step(mid, scen, "no-send", "pass", { detail: "no /input request fired" });
        } catch (e) {
          rethrowIfSkip(e);
          if ((e as Error).message.startsWith(`[${mid}/${scen}/`)) throw e;
          await failStep(mid, scen, "click", String((e as Error).message).slice(0, 300));
        }
      });
    }

    if (cfg.scenarios.includes("esc")) {
      test("esc: ESC + close window mid-stream + reopen re-syncs, no loss/dup", async () => {
        test.setTimeout(300_000);
        const scen = "esc";
        try {
          await openMachine(page, cfg.base, tid());
          if (!(await waitIdle(page, 120000))) {
            log.step(mid, scen, "wait-idle", "skip", { detail: "machine still generating after 120s" });
            test.skip();
          }
          const isHark = mid === "hark";
          const marker = `[v2-e2e ${cfg.runId} ${mid}-esc]`;
          const probe = isHark ? harkProbeFor("esc", cfg.runId) : `${marker} 请用一句话介绍长沙。`;
          const locator = isHark ? probe : marker;
          await clearTap(page);
          const tSend = await sendProbe(page, probe);
          const firstDelta = await waitTapEvent(page, (e) => e.type === "delta", tSend, 120000);
          if (!firstDelta) await failStep(mid, scen, "first-token", "no delta in 120s — nothing mid-stream to close on");
          log.step(mid, scen, "first-token", "pass", { ms: (firstDelta as TapEvent).t - tSend });
          // hark：记下关窗前含探针的用户气泡数（探针无标记前缀且会重复，
          // no-dup 改为"重开前后计数不变"；只计用户气泡，回复引用不计）。
          const harkBefore = isHark ? await countUserBubblesWith(page, probe) : -1;
          // ESC (closes layers; must not kill the stream) then close the window.
          await page.keyboard.press("Escape");
          await page.waitForTimeout(1000);
          const p2 = await ctx.newPage();
          await page.close();
          page = p2;
          log.step(mid, scen, "window-reopen", "pass", { detail: "closed page mid-stream, opened a fresh one" });
          await openMachine(page, cfg.base, tid());
          // Settle: history polls every 1-2s; the daemon keeps generating (C6).
          await page.waitForTimeout(15000);
          if (isHark) {
            const n1 = await countUserBubblesWith(page, probe);
            if (harkBefore < 1) await failStep(mid, scen, "no-dup", "hark probe not found in user bubbles before close");
            if (n1 !== harkBefore) await failStep(mid, scen, "no-dup", `hark probe user-bubble count changed after reopen: ${harkBefore} -> ${n1}`);
            log.step(mid, scen, "no-dup", "pass", { detail: `probe user bubbles stable at ${harkBefore} across reopen` });
          } else {
            const n = await countMarker(page, marker);
            if (n !== 1) await failStep(mid, scen, "no-dup", `user probe appears ${n} times after reopen (expected exactly 1)`);
            log.step(mid, scen, "no-dup", "pass", { detail: "probe message present exactly once" });
          }
          const text = await logInnerText(page);
          if (text.includes("发送中…")) await failStep(mid, scen, "no-stuck", 'stuck "发送中…" note after reopen');
          if (text.includes("正在确认是否送达")) {
            // Give the resume flow its 3x backoff (1s/2s/4s) + poll time, then re-check.
            await page.waitForTimeout(15000);
            const text2 = await logInnerText(page);
            if (text2.includes("正在确认是否送达")) await failStep(mid, scen, "no-stuck", 'stuck "正在确认是否送达" 30s after reopen');
          }
          const pill = await pillText(page);
          const last = await lastItemText(page);
          const replyPresent = last.length > 2 && !last.includes(locator);
          log.step(mid, scen, "no-stuck", "pass", { detail: `pill=${pill || "-"} reply_present=${replyPresent}` });
          if (!replyPresent && pill !== "正在回复") {
            await failStep(mid, scen, "resync", "neither a reply nor a generating state after reopen + 15s");
          }
          log.step(mid, scen, "resync", "pass", { detail: replyPresent ? "reply visible after reopen" : "still generating after reopen (live via poll)" });
        } catch (e) {
          rethrowIfSkip(e);
          if ((e as Error).message.startsWith(`[${mid}/${scen}/`)) throw e;
          await failStep(mid, scen, "esc", String((e as Error).message).slice(0, 300));
        }
      });
    }

    // --- mount（双渲染修复，agent-alpha only；注入运行排除：路由拦截 + 33 秒等待与失败注入互斥）
    if (mid === "agent-alpha" && cfg.scenarios.includes("mount") && !cfg.inject.length) {
      test("mount: stale cache never paints, fresh cache renders instantly, scroll anchored", async () => {
        test.setTimeout(240_000);
        const scen = "mount";
        const histPattern = "**/api/v1/dispatch/live/agent-alpha/history*";
        const awayMid = Object.keys(threads).find((m) => m !== "agent-alpha");
        if (!awayMid) await failStep(mid, scen, "setup", "no second machine thread to navigate away to");
        const SYN_A = { id: "e2e-mount-a1", role: "assistant", text: "E2E挂载合成A" };
        const SYN_B = [
          { id: "e2e-mount-b1", role: "assistant", text: "E2E挂载合成B1" },
          { id: "e2e-mount-b2", role: "user", text: "E2E挂载合成B2" },
          { id: "e2e-mount-b3", role: "assistant", text: "E2E挂载合成B3" },
        ];
        const scrollState = async () => page.evaluate((sel) => {
          const el = document.querySelector(sel) as HTMLElement;
          return { top: el.scrollTop, height: el.scrollHeight, client: el.clientHeight };
        }, LOG_SEL);
        const atBottom = async () => {
          const s = await scrollState();
          return s.top + s.client >= s.height - 8;
        };
        // 按 pickScrollAnchor 的定义读当前锚点（视口内最后一条可见行 + 相对偏移）。
        const readAnchor = async (): Promise<{ key: string; offset: number } | null> => page.evaluate((sel) => {
          const c = document.querySelector(sel) as HTMLElement;
          const viewTop = c.getBoundingClientRect().top;
          const viewBottom = viewTop + c.clientHeight;
          const rows = c.querySelectorAll("[data-row-key]");
          let a: { key: string; offset: number } | null = null;
          rows.forEach((r) => {
            const top = (r as HTMLElement).getBoundingClientRect().top;
            if (top < viewBottom) a = { key: (r as HTMLElement).dataset.rowKey ?? "", offset: top - viewTop };
          });
          return a;
        }, LOG_SEL);
        const rowOffset = async (key: string): Promise<number | null> => page.evaluate(({ sel, key }) => {
          const c = document.querySelector(sel) as HTMLElement;
          const viewTop = c.getBoundingClientRect().top;
          const rows = c.querySelectorAll("[data-row-key]");
          // NodeListOf 在项目 target/lib 下不可 for...of 迭代（TS2495），用 forEach（与 readAnchor 一致）。
          let found: number | null = null;
          rows.forEach((r) => {
            if (found === null && (r as HTMLElement).dataset.rowKey === key) found = (r as HTMLElement).getBoundingClientRect().top - viewTop;
          });
          return found;
        }, { sel: LOG_SEL, key });
        // 应用内导航（不刷新，内存缓存存活）：切走点左侧机器列表，切回用浏览器后退
        // （MachineList 回切走 pickThread，可能落在另一会话；后退落在精确的 tid 上）。
        const navAway = async () => {
          await page.locator(`a[href="#/m/${awayMid}"]:visible`).first().click();
          await page.waitForURL("**/dispatch/#/t/**", { timeout: 30000 });
        };
        const navBack = async () => {
          await page.goBack();
          await page.waitForURL(`**/dispatch/#/t/${tid()}`, { timeout: 30000 });
        };
        // 探针修正：50 -> 51 条越过虚拟化阈值后 DOM 只剩可见窗口，绝对计数
        // 无法回到基线。改验合成文本消失（取消拦截后下一轮真实轮询滑出尾窗）。
        const waitSynGone = async (text: string, label: string) => {
          const dl = Date.now() + 20000;
          while (Date.now() < dl) {
            if (!(await logInnerText(page)).includes(text)) return;
            await page.waitForTimeout(500);
          }
          await failStep(mid, scen, label, `synthetic text ${text} still present after 20s`);
        };
        try {
          // Phase 0：打开 agent-alpha，等真实历史渲染（给内存缓存播种），记基线。
          await openMachine(page, cfg.base, tid());
          if (!(await waitIdle(page, 120000))) {
            log.step(mid, scen, "wait-idle", "skip", { detail: "machine still generating after 120s" });
            test.skip();
          }
          const dl0 = Date.now() + 60000;
          let baseCount = 0;
          while (Date.now() < dl0) {
            baseCount = await logItemCount(page);
            if (baseCount > 0) break;
            await page.waitForTimeout(500);
          }
          if (baseCount === 0) await failStep(mid, scen, "baseline", "no message items in 60s");
          log.step(mid, scen, "baseline", "pass", { detail: `items=${baseCount}` });

          // Phase A：新鲜缓存 + 2 秒延迟的首轮询 → 0ms 瞬间渲染，首轮询只追加。
          await page.route(histPattern, async (route) => {
            await page.waitForTimeout(2000);
            // 探针修正：轮询带 since_version 时，无变化网关返回 changed:false +
            // 空 messages；直接在空数组上追加合成消息会伪造出"尾窗只剩 1 条"
            // 的不可能响应，面板按全量尾窗语义正确地只剩 1 条。此处去掉查询
            // 串重取完整尾窗，再追加合成消息。
            const fullUrl = route.request().url().split("?")[0];
            const res = await route.fetch({ url: fullUrl });
            const body = (await res.json()) as { messages?: unknown[] };
            const messages = [...(body.messages ?? []), SYN_A];
            await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ ...body, messages, version: "e2e-mount-a", changed: true }) });
          });
          await navAway();
          const tNav = Date.now();
          await navBack();
          // 瞬间渲染：1.5 秒内（远早于 2 秒延迟的首轮询）列表已出现 → 来自缓存。
          let instantMs = -1;
          while (Date.now() - tNav < 1500) {
            if ((await logItemCount(page)) > 0) { instantMs = Date.now() - tNav; break; }
            await page.waitForTimeout(100);
          }
          if (instantMs < 0) await failStep(mid, scen, "instant-render", "no items within 1500ms of navigating back (fresh cache did not render instantly)");
          if ((await page.locator('[aria-label="加载中"]').count()) > 0) await failStep(mid, scen, "instant-render", "skeleton visible despite fresh cache");
          log.step(mid, scen, "instant-render", "pass", { ms: instantMs, detail: `items rendered from fresh cache in ${instantMs}ms` });
          const dlA = Date.now() + 15000;
          while (Date.now() < dlA) {
            if ((await logInnerText(page)).includes("E2E挂载合成A")) break;
            await page.waitForTimeout(500);
          }
          if (!(await logInnerText(page)).includes("E2E挂载合成A")) await failStep(mid, scen, "append", "synthetic message A never appeared after delayed poll");
          // 探针修正：50 -> 51 条越过虚拟化阈值（vrows > 50），DOM 只保留可见
          // 窗口（约 16 行），精确计数断言在此不成立。改验：合成消息是最后
          // 一条、可见窗口仍有内容（未坍缩）、仍贴底。
          const afterA = await logItemCount(page);
          if (afterA < 10) await failStep(mid, scen, "append", `item count collapsed to ${afterA} (expected visible window ~16)`);
          const lastText = await lastItemText(page);
          if (!lastText.includes("E2E挂载合成A")) await failStep(mid, scen, "append", `synthetic A is not the last item (last=${lastText.slice(0, 40)})`);
          if (!(await atBottom())) await failStep(mid, scen, "append", "scroll did not stay at bottom after append");
          log.step(mid, scen, "append", "pass", { detail: `synthetic A appended last, visible window ${afterA} rows, stayed at bottom` });
          await page.unroute(histPattern);
          await waitSynGone("E2E挂载合成A", "cleanup-a");

          // Phase B：滚到中部，窗口滑动（顶部删 1 条、尾部加 3 条）→ 锚点行位置不变，未读角标出现。
          const st = await scrollState();
          if (st.height <= st.client + 200) await failStep(mid, scen, "anchor", `thread too short to scroll (scrollHeight=${st.height} clientHeight=${st.client})`);
          // 探针修正：scrollHeight 在虚拟化重测时会在读取与设置之间变化，用读取
          // 时的旧高度算目标会误判（v3：设定值与旧目标差约 200px，视口实际已
          // 在中部）。改为同一次 evaluate 里读高、设位并返回设定值，以设定值为准。
          const setTop = await page.evaluate((sel) => {
            const el = document.querySelector(sel) as HTMLElement;
            const target = Math.floor((el.scrollHeight - el.clientHeight) * 0.4);
            el.scrollTop = target;
            return target;
          }, LOG_SEL);
          // 探针修正：虚拟化用估计高度渲染，实测后上方内容收缩约 200px，浏览器
          // 原生滚动锚定会相应下调 scrollTop（v4：设定 2493 -> 实测 2287，视口内
          // 容不变）。绝对位置断言在此不成立；改为等 scrollTop 与 scrollHeight
          // 都稳定（连续两次读数差 <= 2px，最多 5 秒），再验"在中部、未贴底"。
          let st2 = await scrollState();
          const dlSettle = Date.now() + 5000;
          while (Date.now() < dlSettle) {
            await page.waitForTimeout(200);
            const cur = await scrollState();
            if (Math.abs(cur.top - st2.top) <= 2 && Math.abs(cur.height - st2.height) <= 2) { st2 = cur; break; }
            st2 = cur;
          }
          if (await atBottom()) await failStep(mid, scen, "anchor", "scroll-up ended at bottom (stick did not release?)");
          if (st2.top < 100) await failStep(mid, scen, "anchor", `scroll-up too close to top (top=${st2.top})`);
          log.step(mid, scen, "anchor-settle", "pass", { detail: `settled top=${st2.top} (set=${setTop}) height=${st2.height}` });
          const anchor = await readAnchor();
          if (!anchor) await failStep(mid, scen, "anchor", "no [data-row-key] row visible (anchor attributes missing?)");
          // failStep 抛错不返回；TS 不从 Promise<never> 做收窄（与 239 行 firstOk 的既有报错同因），这里显式取非空值。
          const anchorKey = anchor!.key;
          const anchorOffset = anchor!.offset;
          await page.route(histPattern, async (route) => {
            // 探针修正：轮询带 since_version 时，无变化网关返回 changed:false +
            // 空 messages；直接在空数组上追加合成消息会伪造出"尾窗只剩 1 条"
            // 的不可能响应，面板按全量尾窗语义正确地只剩 1 条。此处去掉查询
            // 串重取完整尾窗，再追加合成消息。
            const fullUrl = route.request().url().split("?")[0];
            const res = await route.fetch({ url: fullUrl });
            const body = (await res.json()) as { messages?: unknown[] };
            const messages = [...(body.messages ?? []).slice(1), ...SYN_B];
            await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ ...body, messages, version: "e2e-mount-b", changed: true }) });
          });
          // 探针修正：B3 在视口下方，虚拟化下不在 DOM 里，读 DOM 文本永远等不到
          // （v5 截图证实合并已发生、角标"2 条新消息"已出现）。改等角标出现即证
          // 明合并，再验锚点；点角标跳到底部后，再验 B3 已在 DOM 中。
          const badge = page.getByRole("button", { name: /条新消息/ });
          const dlB = Date.now() + 20000;
          while (Date.now() < dlB) {
            if (await badge.isVisible().catch(() => false)) break;
            await page.waitForTimeout(500);
          }
          if (!(await badge.isVisible().catch(() => false))) await failStep(mid, scen, "anchor", "unseen badge never appeared after slid-window poll");
          const badgeText = (await badge.textContent())?.trim() ?? "";
          const offAfter = await rowOffset(anchorKey);
          if (offAfter === null) await failStep(mid, scen, "anchor", `anchor row ${anchorKey} disappeared after slide`);
          const moved = offAfter! - anchorOffset;
          if (Math.abs(moved) > 6) await failStep(mid, scen, "anchor", `anchor row moved ${moved}px (tolerance ±6px)`);
          if (badgeText !== "2 条新消息") await failStep(mid, scen, "anchor", `unseen badge text "${badgeText}", expected "2 条新消息"`);
          log.step(mid, scen, "anchor", "pass", { detail: `anchor row ${anchorKey} moved ${moved}px, badge "${badgeText}"` });
          await badge.click();
          await page.waitForTimeout(800);
          if (!(await logInnerText(page)).includes("E2E挂载合成B3")) await failStep(mid, scen, "anchor", "synthetic B3 not in DOM after jumping to bottom via badge");
          await page.unroute(histPattern);
          await waitSynGone("E2E挂载合成B3", "cleanup-b");

          // Phase C：切走 33 秒（TTL 30 秒过期），回来时首轮询延迟 2.5 秒 → 骨架，不刷旧内容，之后一次稳定渲染。
          await page.route(histPattern, async (route) => {
            await page.waitForTimeout(2500);
            await route.continue();
          });
          await navAway();
          await page.waitForTimeout(33000);
          await navBack();
          await page.locator('[aria-label="加载中"]').first().waitFor({ state: "visible", timeout: 5000 });
          if ((await page.locator(LOG_SEL).count()) > 0) await failStep(mid, scen, "stale-skeleton", "stale message list rendered while skeleton should show");
          log.step(mid, scen, "stale-skeleton", "pass", { detail: "skeleton shown, stale list absent" });
          const dlC = Date.now() + 15000;
          while (Date.now() < dlC) {
            if ((await logItemCount(page)) > 0) break;
            await page.waitForTimeout(500);
          }
          const c1 = await logItemCount(page);
          if (c1 === 0) await failStep(mid, scen, "stable-render", "no items 15s after delayed poll");
          await page.waitForTimeout(1000);
          const c2 = await logItemCount(page);
          if (c1 !== c2) await failStep(mid, scen, "stable-render", `item count flipped ${c1} -> ${c2} (double render)`);
          log.step(mid, scen, "stable-render", "pass", { detail: `items=${c1} stable across 1s` });
          await page.unroute(histPattern);
        } catch (e) {
          rethrowIfSkip(e);
          await page.unroute(histPattern).catch(() => undefined);
          if ((e as Error).message.startsWith(`[${mid}/${scen}/`)) throw e;
          await failStep(mid, scen, "mount", String((e as Error).message).slice(0, 300));
        }
      });
    }
  });
}

// ---------------------------------------------------------------- failure injection (opt-in only)
//
// Guards (all enforced here, not just in the runner):
//   * V2_E2E_INJECT=1 + --inject <names> + --box <exactly one box>
//   * refuse 01:00-03:59 CST (hard window — the script only runs in Phase 4,
//     04:00+, but the guard is baked in anyway)
//   * refuse when the rhythm scheduler is mid-cycle or a pause is imminent
//     for the target box (re-checked immediately before EACH injection)
//   * daemon-kill: systemd auto-restart (Restart=always on controller,
//     Restart=on-failure on boxes) is the timed self-recovery; the test
//     additionally restarts explicitly if health does not return in 120s
//   * tunnel-kill: auto-restart is SCHEDULED (20s) BEFORE the stop, so the
//     tunnel comes back even if this process dies mid-scenario
//   * workbench-restart: ./restart-workbench.sh waits for running turns
//   * primary-block: SKIPs without passwordless sudo (controller has none) — see
//     the runbook for the manual alternative
//
// NOTE: there is no socat in the tunnel path — the fallback route is an SSH
// tunnel (systemd unit instabox-daemon-tunnel*.service). "tunnel-kill" stops
// that unit. The only socat on controller (port 17891) belongs to the mihomo proxy
// setup and is never touched.

test.describe("failure injection", () => {
  test.beforeAll(async () => {
    test.skip(!INJECT, "V2_E2E_INJECT=1 required for injection scenarios");
    test.skip(cfg.inject.length === 0, "no --inject scenarios selected");
    if (!cfg.injectBox) throw new Error("--inject requires --box <one box: controller|edge-box-3|edge-box-2|edge-box-1>");
    if (cfg.injectBox.includes(",")) throw new Error("injection refuses more than one box at a time");
    if (!(cfg.injectBox in FIRST_MACHINE_OF_BOX)) throw new Error(`unknown box: ${cfg.injectBox}`);
    // 注入目标为 hark（--box edge-box-2）时，daemon-kill/tunnel-kill/primary-block
    // 三项跳过：注入测的是失败处理，hark 的 SSE 状况会给失败判定加噪音
    // （首 token 计时、sent/dom 事件形态都与 muse.ai 机器不同）。
    // workbench-restart 固定走 agent-alpha，不受影响；但若与上述三项混选，
    // 整个 describe 一并跳过。
    const HARK_NOISE_SCENS = ["daemon-kill", "tunnel-kill", "primary-block"];
    if (FIRST_MACHINE_OF_BOX[cfg.injectBox] === "hark" && cfg.inject.some((s) => HARK_NOISE_SCENS.includes(s))) {
      log.step(cfg.injectBox, "inject", "hark-guard", "skip", { detail: "injection target is hark: SSE noise corrupts failure-handling measurement" });
      test.skip("injection target is hark — excluded (SSE noise)");
    }
    const g = checkSchedulerClear(cfg.injectBox);
    log.step(cfg.injectBox, "inject", "scheduler-guard", g.ok ? "pass" : "fail", { detail: g.reason });
    test.skip(!g.ok, "scheduler guard refused: " + g.reason);
  });

  function guardNow(box: string, scen: string): void {
    const g = checkSchedulerClear(box);
    if (!g.ok) {
      log.step(box, scen, "scheduler-guard", "skip", { detail: g.reason });
      test.skip("scheduler guard refused at injection time: " + g.reason);
    }
  }

  if (cfg.inject.includes("daemon-kill")) {
    test("inject daemon-kill: daemon SIGKILL mid-stream -> unknown -> recover", async () => {
      test.setTimeout(900_000);
      const scen = "inject-daemon-kill";
      const box = cfg.injectBox;
      const mid = FIRST_MACHINE_OF_BOX[box] as string;
      try {
        guardNow(box, scen);
        await openMachine(page, cfg.base, threads[mid] as string);
        if (!(await waitIdle(page, 120000))) {
          log.step(mid, scen, "wait-idle", "skip", { detail: "machine still generating after 120s" });
          test.skip();
        }
        const healthUrl = daemonHealthUrl(box);
        const before = await daemonHealth(healthUrl);
        if (!before) await failStep(mid, scen, "pre-health", `daemon on ${box} not healthy before injection`);
        log.step(mid, scen, "pre-health", "pass", { detail: `epoch=${(before as { epoch?: string }).epoch?.slice(0, 8)} uptime_s=${before?.uptime_s}` });
        const marker = `[v2-e2e ${cfg.runId} ${mid}-kill]`;
        const probe = `${marker} 请写一篇400字左右的短文，讲一场雨。`;
        await clearTap(page);
        const tSend = await sendProbe(page, probe);
        const firstDelta = await waitTapEvent(page, (e) => e.type === "delta", tSend, 120000);
        if (!firstDelta) await failStep(mid, scen, "first-token", "no delta in 120s — nothing mid-stream to kill");
        guardNow(box, scen); // re-check immediately before the kill
        const tKill = Date.now();
        const kill = killDaemon(box);
        if (kill.code !== 0) await failStep(mid, scen, "kill", `kill failed rc=${kill.code}: ${kill.stderr.slice(0, 200)}`);
        log.step(mid, scen, "kill", "pass", { ms: Date.now() - tKill, detail: `SIGKILL sent to ${box} daemon; systemd auto-restart expected` });
        // The stream must break visibly (gateway_error / EOF) within the 60s watchdog + margin.
        const brk = await waitTapEvent(
          page,
          (e) => e.type === "gateway_error" || e.type === "__eof" || e.type === "__read_error",
          tKill,
          65000,
        );
        if (!brk) await failStep(mid, scen, "stream-break", "stream did not break within 65s of daemon kill");
        log.step(mid, scen, "stream-break", "pass", { ms: (brk as TapEvent).t - tKill, detail: `type=${(brk as TapEvent).type} code=${(brk as TapEvent).code || "-"}` });
        // The panel must show the unknown state (never a silent partial-as-done).
        let unknownSeen = false;
        const dlU = Date.now() + 100000;
        while (Date.now() < dlU) {
          const text = await logInnerText(page);
          if (text.includes("正在确认是否送达")) {
            unknownSeen = true;
            break;
          }
          await page.waitForTimeout(500);
        }
        if (!unknownSeen) await failStep(mid, scen, "unknown-shown", 'no "正在确认是否送达" within 100s of the break');
        log.step(mid, scen, "unknown-shown", "pass", { ms: Date.now() - tKill });
        // Daemon must come back with a NEW epoch (systemd auto-restart).
        let after = await waitDaemonHealthy(healthUrl, (before as { epoch?: string }).epoch ?? null, 120000);
        if (!after) {
          log.step(mid, scen, "daemon-recovery", "info", { detail: "systemd auto-restart did not restore health in 120s — explicit restart fallback" });
          const r = restartDaemon(box);
          log.step(mid, scen, "daemon-recovery", r.code === 0 ? "pass" : "fail", { detail: `explicit restart rc=${r.code}` });
          after = await waitDaemonHealthy(healthUrl, (before as { epoch?: string }).epoch ?? null, 60000);
          if (!after) await failStep(mid, scen, "daemon-recovery", "daemon not healthy 60s after explicit restart");
        }
        log.step(mid, scen, "daemon-recovery", "pass", {
          ms: Date.now() - tKill,
          detail: `new epoch=${after?.epoch?.slice(0, 8)} logged_in=${JSON.stringify(after?.account_status?.[mid]?.logged_in ?? null)}`,
        });
        // The panel must resolve the unknown turn within 90s of the break (§2.8).
        let resolved = false;
        const dlR = tKill + 90000 + 60000; // 90s budget + slack for the kill/detect lag
        while (Date.now() < dlR) {
          const text = await logInnerText(page);
          if (!text.includes("正在确认是否送达") && !text.includes("发送中…")) {
            resolved = true;
            break;
          }
          await page.waitForTimeout(2000);
        }
        if (!resolved) await failStep(mid, scen, "panel-resolve", "unknown/stuck state still shown 150s after the kill");
        log.step(mid, scen, "panel-resolve", "pass", { ms: Date.now() - tKill });
        const n = await countMarker(page, marker);
        if (n !== 1) await failStep(mid, scen, "no-dup", `probe appears ${n} times after recovery (expected 1)`);
        log.step(mid, scen, "no-dup", "pass", { detail: "no duplicate user message after kill + recovery" });
      } catch (e) {
        rethrowIfSkip(e);
        if ((e as Error).message.startsWith(`[${mid}/${scen}/`)) throw e;
        await failStep(mid, scen, "daemon-kill", String((e as Error).message).slice(0, 300));
      }
    });
  }

  if (cfg.inject.includes("tunnel-kill")) {
    test("inject tunnel-kill: fallback tunnel stops mid-stream, primary carries on", async () => {
      test.setTimeout(900_000);
      const scen = "inject-tunnel-kill";
      const box = cfg.injectBox;
      try {
        if (box === "controller") {
          log.step(box, scen, "tunnel-kill", "skip", { detail: "controller has no tunnel (local daemon); tunnel-kill needs a box" });
          test.skip();
        }
        const tun = BOX_TUNNEL[box] as { unit: string; port: number };
        const mid = FIRST_MACHINE_OF_BOX[box] as string;
        guardNow(box, scen);
        await openMachine(page, cfg.base, threads[mid] as string);
        if (!(await waitIdle(page, 120000))) {
          log.step(mid, scen, "wait-idle", "skip", { detail: "machine still generating after 120s" });
          test.skip();
        }
        const marker = `[v2-e2e ${cfg.runId} ${mid}-tun]`;
        const probe = `${marker} 请写一篇200字左右的短文，讲一盏灯。`;
        await clearTap(page);
        const tSend = await sendProbe(page, probe);
        const firstDelta = await waitTapEvent(page, (e) => e.type === "delta", tSend, 120000);
        if (!firstDelta) await failStep(mid, scen, "first-token", "no delta in 120s — nothing mid-stream to cut");
        guardNow(box, scen);
        // Timed self-recovery FIRST: restart the tunnel in 20s even if we die.
        scheduleDelayedStart(tun.unit, 20);
        const tStop = Date.now();
        const st = runCmd(`systemctl --user stop ${tun.unit}`, 30000);
        if (st.code !== 0) await failStep(mid, scen, "tunnel-stop", `stop failed rc=${st.code}: ${st.stderr.slice(0, 200)}`);
        log.step(mid, scen, "tunnel-stop", "pass", { ms: Date.now() - tStop, detail: `${tun.unit} stopped; auto-restart scheduled at +20s` });
        let down = false;
        const dlD = Date.now() + 10000;
        while (Date.now() < dlD) {
          if (!portListening(tun.port)) {
            down = true;
            break;
          }
          await page.waitForTimeout(500);
        }
        if (!down) await failStep(mid, scen, "tunnel-down", `port ${tun.port} still listening 10s after stop`);
        log.step(mid, scen, "tunnel-down", "pass", { ms: Date.now() - tStop });
        // The in-flight stream must complete on the healthy PRIMARY route.
        const done = await waitTapEvent(page, (e) => e.type === "done", tSend, cfg.sendTimeoutMs);
        if (!done) await failStep(mid, scen, "reply-on-primary", "in-flight reply did not complete after the tunnel died (primary should carry it)");
        log.step(mid, scen, "reply-on-primary", "pass", { ms: (done as TapEvent).t - tSend });
        const routes = readRoutesJson();
        log.step(mid, scen, "routes", "info", {
          detail: routes ? `current=${routes[mid]?.current || "?"} flapping=${routes[mid]?.flapping ?? "?"}` : "routes.json absent (old gateway?)",
        });
        // The tunnel must come back by itself (scheduled restart at +20s).
        let back = false;
        const dlB = tStop + 45000;
        while (Date.now() < dlB) {
          if (portListening(tun.port)) {
            back = true;
            break;
          }
          await page.waitForTimeout(1000);
        }
        if (!back) {
          const r2 = runCmd(`systemctl --user start ${tun.unit}`, 30000);
          log.step(mid, scen, "tunnel-auto-restart", "info", { detail: `scheduled restart missed; explicit start rc=${r2.code}` });
          await page.waitForTimeout(5000);
          back = portListening(tun.port);
          if (!back) await failStep(mid, scen, "tunnel-auto-restart", "tunnel did not come back after scheduled + explicit restart");
        }
        log.step(mid, scen, "tunnel-auto-restart", "pass", { ms: Date.now() - tStop });
        const text = await logInnerText(page);
        if (text.includes("正在确认是否送达") || text.includes("发送中…")) {
          await failStep(mid, scen, "render-complete", "stuck unknown/sending note after tunnel kill + recovery");
        }
        log.step(mid, scen, "render-complete", "pass", { detail: "reply complete, no stuck state" });
      } catch (e) {
        rethrowIfSkip(e);
        if ((e as Error).message.startsWith(`[`) && (e as Error).message.includes(`/${scen}/`)) throw e;
        await failStep(cfg.injectBox, scen, "tunnel-kill", String((e as Error).message).slice(0, 300));
      }
    });
  }

  if (cfg.inject.includes("workbench-restart")) {
    test("inject workbench-restart: restart mid-stream, panel re-syncs", async () => {
      test.setTimeout(900_000);
      const scen = "inject-workbench-restart";
      const mid = FIRST_MACHINE_OF_BOX["controller"] as string;
      try {
        guardNow(cfg.injectBox, scen);
        await openMachine(page, cfg.base, threads[mid] as string);
        if (!(await waitIdle(page, 120000))) {
          log.step(mid, scen, "wait-idle", "skip", { detail: "machine still generating after 120s" });
          test.skip();
        }
        const marker = `[v2-e2e ${cfg.runId} ${mid}-wb]`;
        const probe = `${marker} 请写一篇300字左右的短文，讲一座桥。`;
        await clearTap(page);
        const tSend = await sendProbe(page, probe);
        const firstDelta = await waitTapEvent(page, (e) => e.type === "delta", tSend, 120000);
        if (!firstDelta) await failStep(mid, scen, "first-token", "no delta in 120s — nothing mid-stream to restart on");
        guardNow(cfg.injectBox, scen);
        const tRb = Date.now();
        const r = runCmd(`cd ${WORKBENCH_DIR} && ./restart-workbench.sh`, 400000);
        if (r.code !== 0) await failStep(mid, scen, "restart", `restart-workbench.sh rc=${r.code}: ${(r.stdout + r.stderr).slice(-300)}`);
        log.step(mid, scen, "restart", "pass", { ms: Date.now() - tRb });
        // Panel back within 60s.
        let back = false;
        const dlB = Date.now() + 60000;
        while (Date.now() < dlB) {
          try {
            const res = await httpGetJson(cfg.base + "/dispatch/", {}, 5000);
            if ([200, 301, 302].includes(res.status)) {
              back = true;
              break;
            }
          } catch {
            /* still down */
          }
          await page.waitForTimeout(2000);
        }
        if (!back) await failStep(mid, scen, "panel-back", "panel did not respond within 60s of restart");
        log.step(mid, scen, "panel-back", "pass", { ms: Date.now() - tRb });
        await page.reload({ waitUntil: "domcontentloaded" });
        await page.getByRole("textbox", { name: /Enter 发送/ }).first().waitFor({ state: "visible", timeout: 60000 });
        await page.waitForTimeout(15000);
        const n = await countMarker(page, marker);
        if (n !== 1) await failStep(mid, scen, "no-dup", `probe appears ${n} times after restart (expected 1)`);
        log.step(mid, scen, "no-dup", "pass", { detail: "probe present exactly once after restart" });
        const text = await logInnerText(page);
        if (text.includes("发送中…")) await failStep(mid, scen, "no-stuck", 'stuck "发送中…" after restart + 15s');
        const pill = await pillText(page);
        const last = await lastItemText(page);
        const replyPresent = last.length > 2 && !last.includes(marker);
        log.step(mid, scen, "resync", "pass", { detail: `pill=${pill || "-"} reply_present=${replyPresent}` });
        if (!replyPresent && pill !== "正在回复") {
          await failStep(mid, scen, "resync", "neither a reply nor a generating state after restart + 15s");
        }
        // Gateway v2 surfaces must be present after the restart.
        const routes = readRoutesJson();
        if (!routes) await failStep(mid, scen, "routes-json", "routes.json missing after workbench restart (gateway v2 not live?)");
        log.step(mid, scen, "routes-json", "pass", { detail: `${Object.keys(routes as object).length} machines in routes.json` });
        const st = await httpGetJson(cfg.base + "/api/v1/dispatch/daemon/status", { Cookie: cookie }, 15000);
        const sj = st.json as { route_health?: unknown; poll_state?: unknown } | null;
        if (st.status !== 200 || !sj || sj.route_health === undefined || sj.poll_state === undefined) {
          await failStep(mid, scen, "daemon-status", `daemon/status ${st.status} without route_health/poll_state`);
        }
        log.step(mid, scen, "daemon-status", "pass", { detail: "route_health + poll_state present" });
      } catch (e) {
        rethrowIfSkip(e);
        if ((e as Error).message.startsWith(`[${mid}/${scen}/`)) throw e;
        await failStep(mid, scen, "workbench-restart", String((e as Error).message).slice(0, 300));
      }
    });
  }

  if (cfg.inject.includes("primary-block")) {
    test("inject primary-block: Tailscale route blocked -> gateway fails over to tunnel", async () => {
      test.setTimeout(900_000);
      const scen = "inject-primary-block";
      const box = cfg.injectBox;
      try {
        if (box === "controller") {
          log.step(box, scen, "primary-block", "skip", { detail: "controller has no Tailscale primary route" });
          test.skip();
        }
        // Privileged network control is required. controller's operator has NO
        // passwordless sudo (verified 2026-11-17), so this scenario SKIPs
        // here by design — see the Phase 4 runbook for the manual alternative
        // (a privileged shell, or a temporary machines.json route edit).
        const sudo = runCmd("sudo -n true", 10000);
        if (sudo.code !== 0) {
          log.step(box, scen, "primary-block", "skip", { detail: "no passwordless sudo on controller — cannot block the Tailscale route from this shell" });
          test.skip();
        }
        const mid = FIRST_MACHINE_OF_BOX[box] as string;
        const ip = BOX_TAILNET[box] as string;
        guardNow(box, scen);
        await openMachine(page, cfg.base, threads[mid] as string);
        if (!(await waitIdle(page, 120000))) {
          log.step(mid, scen, "wait-idle", "skip", { detail: "machine still generating after 120s" });
          test.skip();
        }
        const marker = `[v2-e2e ${cfg.runId} ${mid}-pb]`;
        const probe = `${marker} 请写一篇200字左右的短文，讲一扇窗。`;
        await clearTap(page);
        const tSend = await sendProbe(page, probe);
        const firstDelta = await waitTapEvent(page, (e) => e.type === "delta", tSend, 120000);
        if (!firstDelta) await failStep(mid, scen, "first-token", "no delta in 120s — nothing mid-stream to fail over");
        guardNow(box, scen);
        // Timed self-recovery FIRST: remove the DROP rule in 30s no matter what.
        runCmd(
          `setsid nohup bash -c 'sleep 30; sudo iptables -D OUTPUT -d ${ip} -p tcp --dport 8920 -j DROP' >/dev/null 2>&1 < /dev/null & disown; echo scheduled`,
          15000,
        );
        const tBlock = Date.now();
        const add = runCmd(`sudo iptables -A OUTPUT -d ${ip} -p tcp --dport 8920 -j DROP`, 15000);
        if (add.code !== 0) await failStep(mid, scen, "block", `iptables DROP failed rc=${add.code}`);
        log.step(mid, scen, "block", "pass", { ms: Date.now() - tBlock, detail: `OUTPUT DROP ${ip}:8920; auto-remove at +30s` });
        // Gateway must switch to the fallback route within 25s (§2.8).
        let switched = false;
        const dlS = Date.now() + 25000;
        while (Date.now() < dlS) {
          const routes = readRoutesJson();
          if (routes && routes[mid]?.current === "fallback") {
            switched = true;
            break;
          }
          await page.waitForTimeout(1000);
        }
        if (!switched) await failStep(mid, scen, "failover", "gateway did not switch to fallback within 25s");
        log.step(mid, scen, "failover", "pass", { ms: Date.now() - tBlock, detail: "routes.json current=fallback" });
        // The in-flight reply must still complete (re-attach through the gateway).
        const done = await waitTapEvent(page, (e) => e.type === "done", tSend, cfg.sendTimeoutMs);
        if (!done) await failStep(mid, scen, "reply-after-failover", "in-flight reply did not complete after failover");
        log.step(mid, scen, "reply-after-failover", "pass", { ms: (done as TapEvent).t - tSend });
        // The DROP rule must be gone (scheduled removal at +30s).
        let removed = false;
        const dlR = tBlock + 45000;
        while (Date.now() < dlR) {
          const chk = runCmd(`sudo iptables -C OUTPUT -d ${ip} -p tcp --dport 8920 -j DROP`, 15000);
          if (chk.code !== 0) {
            removed = true;
            break;
          }
          await page.waitForTimeout(2000);
        }
        if (!removed) {
          runCmd(`sudo iptables -D OUTPUT -d ${ip} -p tcp --dport 8920 -j DROP`, 15000);
          await failStep(mid, scen, "rule-removed", "DROP rule still present 45s after block (removed explicitly as fallback)");
        }
        log.step(mid, scen, "rule-removed", "pass", { ms: Date.now() - tBlock });
      } catch (e) {
        rethrowIfSkip(e);
        if ((e as Error).message.startsWith(`[`) && (e as Error).message.includes(`/${scen}/`)) throw e;
        await failStep(cfg.injectBox, scen, "primary-block", String((e as Error).message).slice(0, 300));
      }
    });
  }
});
