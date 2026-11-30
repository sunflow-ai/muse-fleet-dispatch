// v2-live-lib.ts — helpers for the v2 dispatch-panel E2E simulation (Phase 4).
//
// Runs ON controller (same host as the workbench + daemon). Two halves:
//   (a) read-only panel helpers (auth, history, SSE tap, timings) — safe any time;
//   (b) failure-injection helpers (kill daemon / stop tunnel / restart workbench)
//       — guarded: refuse 01:00-03:59 CST, refuse during rhythm-scheduler cycles,
//       one box at a time, every destructive action has a timed self-recovery.
//
// NEVER logs secrets (gate token / daemon token) or message content — only
// lengths, counts, ids (trace_id / client_msg_id / dom_msg_id) and timings.
//
// Location (controller): ~/tools/workbench/frontend/dispatch-web/e2e/v2-live-lib.ts
// Local mirror:   ~/workspace/dispatch-sidechat/v2-e2e/v2-live-lib.ts
// This file is NEW (Phase 4 prep, 2026-11-17). It does not modify production code.

import { createHmac } from "node:crypto";
import { readFileSync, existsSync, mkdirSync, appendFileSync, writeFileSync } from "node:fs";
import { execSync } from "node:child_process";
import { homedir } from "node:os";
import { join } from "node:path";
import http from "node:http";
import type { Page } from "@playwright/test";

// ---------------------------------------------------------------- constants

export const MACHINES_ALL = [
  "agent-alpha",
  "agent-beta",
  "agent-zeta",
  "agent-epsilon",
  "hark",
  "agent-gamma",
  "agent-delta",
] as const;
export type MachineId = (typeof MACHINES_ALL)[number];

/** Which box serves each machine. "controller" = the local daemon (:8920). */
export const BOX_OF_MACHINE: Record<string, string> = {
  agent-alpha: "controller",
  agent-beta: "controller",
  agent-zeta: "edge-box-3",
  agent-epsilon: "edge-box-3",
  hark: "edge-box-2",
  agent-gamma: "edge-box-1",
  agent-delta: "edge-box-1",
};

/** All daemons run A1 (v2 turn store + receipts) since the 2026-11-17 deploy
 *  (edge-box-3/edge-box-2 landed A1 then). The send receipt assertion is strict for all
 *  machines; the old A1_BOXES scoping was deleted with that landing. */

/** First machine on each box (used by injection scenarios). */
export const FIRST_MACHINE_OF_BOX: Record<string, string> = {
  "controller": "agent-alpha",
  edge-box-3: "agent-zeta",
  edge-box-2: "hark",
  "edge-box-1": "agent-gamma",
};

/** SSH-tunnel systemd unit + local port per box (the FALLBACK route). */
export const BOX_TUNNEL: Record<string, { unit: string; port: number }> = {
  "edge-box-1": { unit: "instabox-daemon-tunnel.service", port: 8921 },
  edge-box-2: { unit: "instabox-daemon-tunnel-hark.service", port: 8922 },
  edge-box-3: { unit: "instabox-daemon-tunnel-edge-box-3.service", port: 8923 },
};

/** Tailscale IP per box (the PRIMARY route). */
export const BOX_TAILNET: Record<string, string> = {
  "edge-box-1": "198.51.100.11",
  edge-box-2: "198.51.100.12",
  edge-box-3: "198.51.100.13",
};

export const SCENARIOS_ALL = ["history", "send", "interrupt", "click", "esc", "mount"] as const;
export const INJECT_ALL = ["daemon-kill", "tunnel-kill", "workbench-restart", "primary-block"] as const;

const HOME = homedir();
const HUB_DIR = join(HOME, "tools", "muse-mcp-hub");
const KA_DIR = "~/instabox-keepalive";
const RHYTHM_STATE = join(KA_DIR, "rhythm-state.json");
const RHYTHM_LOG = join(KA_DIR, "rhythm-scheduler.log");
const RHYTHM_LOCK = join(KA_DIR, "rhythm-scheduler.lock");
const ROUTES_JSON = join(HOME, "tools", "workbench", "dispatch", "routes.json");
const WORKBENCH_DIR = join(HOME, "tools", "workbench");

// ---------------------------------------------------------------- config

export interface V2Config {
  base: string;
  machines: string[];
  scenarios: string[];
  readOnly: boolean;
  inject: string[];
  injectBox: string;
  logDir: string;
  runId: string;
  sendTimeoutMs: number;
}

function splitList(v: string | undefined, dflt: string[]): string[] {
  if (!v) return dflt;
  return v.split(",").map((s) => s.trim().toLowerCase()).filter(Boolean);
}

function runIdNow(): string {
  const d = new Date(Date.now() + 8 * 3600 * 1000); // CST
  const p = (n: number) => String(n).padStart(2, "0");
  // Seconds included: two runs in the same minute must not share probe
  // markers (the no-dup assertions count marker occurrences).
  return `${p(d.getUTCMonth() + 1)}${p(d.getUTCDate())}-${p(d.getUTCHours())}${p(d.getUTCMinutes())}${p(d.getUTCSeconds())}`;
}

export function loadConfig(): V2Config {
  const runId = runIdNow();
  const defLog = join(HOME, "tools", "workbench", "frontend", "dispatch-web", "results", "v2-e2e", runId);
  const readOnly = process.env.V2_READ_ONLY === "1";
  let scenarios = splitList(process.env.V2_SCENARIOS, [...SCENARIOS_ALL]);
  if (readOnly) scenarios = scenarios.filter((s) => s === "history");
  return {
    base: process.env.V2_BASE || "http://127.0.0.1:8080",
    machines: splitList(process.env.V2_MACHINES, [...MACHINES_ALL]),
    scenarios,
    readOnly,
    inject: splitList(process.env.V2_INJECT, []),
    injectBox: (process.env.V2_INJECT_BOX || "").trim().toLowerCase(),
    logDir: process.env.V2_LOG_DIR || defLog,
    runId,
    sendTimeoutMs: Number(process.env.V2_SEND_TIMEOUT_MS || 240000),
  };
}

// ---------------------------------------------------------------- logging (JSONL, no content, no secrets)

export interface StepRecord {
  ts: string;
  machine: string;
  scenario: string;
  step: string;
  status: "pass" | "fail" | "skip" | "info";
  ms?: number;
  trace_id?: string;
  detail?: string;
}

export class RunLog {
  readonly dir: string;
  readonly jsonlPath: string;
  readonly summaryPath: string;
  private records: StepRecord[] = [];

  constructor(dir: string) {
    this.dir = dir;
    mkdirSync(dir, { recursive: true });
    this.jsonlPath = join(dir, "run.jsonl");
    this.summaryPath = join(dir, "summary.json");
    writeFileSync(this.jsonlPath, "");
  }

  step(machine: string, scenario: string, step: string, status: StepRecord["status"], extra: Partial<StepRecord> = {}): StepRecord {
    const rec: StepRecord = {
      ts: new Date().toISOString(),
      machine,
      scenario,
      step,
      status,
      ...extra,
    };
    this.records.push(rec);
    appendFileSync(this.jsonlPath, JSON.stringify(rec) + "\n");
    const ms = rec.ms !== undefined ? ` ${rec.ms}ms` : "";
    const tr = rec.trace_id ? ` ${rec.trace_id}` : "";
    // eslint-disable-next-line no-console
    console.log(`[v2-e2e] ${rec.machine}/${rec.scenario}/${rec.step}: ${rec.status}${ms}${tr}${rec.detail ? " — " + rec.detail : ""}`);
    return rec;
  }

  writeSummary(): void {
    const byKey = new Map<string, { pass: number; fail: number; skip: number }>();
    for (const r of this.records) {
      const k = `${r.machine}/${r.scenario}`;
      const e = byKey.get(k) || { pass: 0, fail: 0, skip: 0 };
      if (r.status === "pass") e.pass++;
      else if (r.status === "fail") e.fail++;
      else if (r.status === "skip") e.skip++;
      byKey.set(k, e);
    }
    const summary = {
      generated_at: new Date().toISOString(),
      total: this.records.length,
      passed: this.records.filter((r) => r.status === "pass").length,
      failed: this.records.filter((r) => r.status === "fail").length,
      skipped: this.records.filter((r) => r.status === "skip").length,
      by_scenario: Object.fromEntries(byKey),
      failures: this.records.filter((r) => r.status === "fail"),
    };
    writeFileSync(this.summaryPath, JSON.stringify(summary, null, 2));
  }
}

// ---------------------------------------------------------------- auth (tokens computed locally, never printed)

export function gateToken(): string {
  const sec = readFileSync(join(HUB_DIR, ".review_secret"));
  const ph = readFileSync(join(HUB_DIR, ".review_pass"), "utf8").trim();
  return createHmac("sha256", sec).update("ok:" + ph).digest("hex");
}

export function daemonToken(): string {
  return readFileSync(join(HOME, ".config", "web-auto", "token"), "utf8").trim();
}

// ---------------------------------------------------------------- small HTTP helper (node, no deps)

export function httpGetJson(
  url: string,
  headers: Record<string, string> = {},
  timeoutMs = 10000,
): Promise<{ status: number; json: unknown; text: string }> {
  return new Promise((resolve, reject) => {
    const req = http.get(url, { headers, timeout: timeoutMs }, (res) => {
      const chunks: Buffer[] = [];
      res.on("data", (c: Buffer) => chunks.push(c));
      res.on("end", () => {
        const text = Buffer.concat(chunks).toString("utf8");
        let json: unknown = null;
        try {
          json = JSON.parse(text);
        } catch {
          /* not JSON */
        }
        resolve({ status: res.statusCode ?? 0, json, text });
      });
    });
    req.on("timeout", () => req.destroy(new Error("timeout")));
    req.on("error", reject);
  });
}

/** Map machine_id -> most recent thread_id (read-only GET, cookie auth). */
export async function threadsByMachine(base: string, cookie: string): Promise<Record<string, string>> {
  const r = await httpGetJson(base + "/api/v1/dispatch/threads", { Cookie: cookie }, 15000);
  if (r.status !== 200) throw new Error(`threads API ${r.status}`);
  const j = r.json as { threads?: Array<{ thread_id: string; machine_id: string }> };
  const out: Record<string, string> = {};
  for (const t of j.threads || []) {
    if (t.machine_id && t.thread_id && !out[t.machine_id]) out[t.machine_id] = t.thread_id;
  }
  return out;
}

// ---------------------------------------------------------------- SSE tap (injected via addInitScript)
//
// Wraps window.fetch for /live/* responses only. Tees the body stream so the
// panel sees an untouched copy; the tap branch parses SSE lines (send stream)
// and history JSON (counts only) and records timestamped events on
// window.__v2e2e. No message CONTENT is recorded — delta/done events keep
// text length only. This is what makes per-hop timings measurable:
//   input-start (panel send) -> queued (gateway receipt) -> sent (daemon DOM
//   delivery receipt, with dom_msg_id + seq) -> first delta (first reply
//   token) -> done / error / interrupted / gateway_error.

export interface TapEvent {
  t: number;
  url: string;
  type: string;
  status?: string;
  code?: string;
  trace_id?: string;
  seq?: number | null;
  dom_msg_id?: string | null;
  text_len?: number;
  truncated?: boolean;
}

export const SSE_TAP_SCRIPT = `
(() => {
  if (window.__v2e2e) return;
  window.__v2e2e = { events: [], history: [] };
  var store = window.__v2e2e;
  function pushEvent(ev) {
    store.events.push(ev);
    if (store.events.length > 5000) store.events.splice(0, store.events.length - 5000);
  }
  function pushHist(h) {
    store.history.push(h);
    if (store.history.length > 200) store.history.splice(0, store.history.length - 200);
  }
  function recSseLine(line, url) {
    if (line.indexOf('data:') === 0) {
      var raw = line.slice(5).trim();
      if (!raw) return;
      try {
        var j = JSON.parse(raw);
        var ev = { t: Date.now(), url: url, type: String(j.type || 'data') };
        if (j.status) ev.status = String(j.status);
        if (j.code) ev.code = String(j.code);
        if (j.trace_id) ev.trace_id = String(j.trace_id);
        if (j.seq !== undefined) ev.seq = j.seq;
        if (j.dom_msg_id) ev.dom_msg_id = String(j.dom_msg_id);
        if (typeof j.text === 'string') ev.text_len = j.text.length;
        if (typeof j.full_text === 'string') ev.text_len = j.full_text.length;
        if (j.truncated !== undefined) ev.truncated = !!j.truncated;
        pushEvent(ev);
      } catch (e) { /* non-JSON data line: ignore */ }
    } else if (line.indexOf(':') === 0) {
      pushEvent({ t: Date.now(), url: url, type: 'ping' });
    }
  }
  function tapSse(branch, url) {
    var reader = branch.getReader();
    var dec = new TextDecoder();
    var buf = '';
    function pump() {
      return reader.read().then(function (r) {
        if (r.done) {
          if (buf) recSseLine(buf, url);
          pushEvent({ t: Date.now(), url: url, type: '__eof' });
          return;
        }
        buf += dec.decode(r.value, { stream: true });
        var idx;
        while ((idx = buf.indexOf('\\n')) !== -1) {
          var line = buf.slice(0, idx).replace(/\\r$/, '');
          buf = buf.slice(idx + 1);
          if (line) recSseLine(line, url);
        }
        return pump();
      }).catch(function () {
        pushEvent({ t: Date.now(), url: url, type: '__read_error' });
      });
    }
    pump();
  }
  function tapHistory(branch, url, tReq) {
    var reader = branch.getReader();
    var chunks = [];
    function pump() {
      return reader.read().then(function (r) {
        if (r.done) {
          try {
            // NOTE: no Buffer in the browser — merge Uint8Array chunks by hand.
            var total = 0;
            for (var i = 0; i < chunks.length; i++) total += chunks[i].length;
            var merged = new Uint8Array(total);
            var off = 0;
            for (var i = 0; i < chunks.length; i++) { merged.set(chunks[i], off); off += chunks[i].length; }
            var text = new TextDecoder().decode(merged);
            var j = JSON.parse(text);
            var count = Array.isArray(j.messages) ? j.messages.length : (j.changed === false ? 0 : -1);
            pushHist({ t: Date.now(), url: url, ms: Date.now() - tReq,
              count: count, generating: !!j.generating, changed: !!j.changed });
          } catch (e) {
            pushHist({ t: Date.now(), url: url, ms: Date.now() - tReq, count: -1, parse: 'fail' });
          }
          return;
        }
        chunks.push(r.value);
        return pump();
      }).catch(function () {
        pushHist({ t: Date.now(), url: url, ms: Date.now() - tReq, count: -1, parse: 'error' });
      });
    }
    pump();
  }
  var origFetch = window.fetch.bind(window);
  window.fetch = async function () {
    var args = Array.prototype.slice.call(arguments);
    var url = '';
    try { url = typeof args[0] === 'string' ? args[0] : (args[0] && args[0].url) || ''; } catch (e) {}
    var isLive = url.indexOf('/live/') !== -1;
    var isInput = isLive && url.indexOf('/input') !== -1;
    var tReq = Date.now();
    if (isInput) pushEvent({ t: tReq, url: url, type: '__input_start' });
    var res = await origFetch.apply(null, args);
    if (!isLive || !res.body || res.status !== 200) return res;
    try {
      var tee = res.body.tee();
      if (url.indexOf('/history') !== -1) tapHistory(tee[1], url, tReq);
      else tapSse(tee[1], url);
      return new Response(tee[0], { status: res.status, statusText: res.statusText, headers: res.headers });
    } catch (e) {
      return res;
    }
  };
})();
`;

export async function readTapEvents(page: Page): Promise<TapEvent[]> {
  return (await page.evaluate(() => (window as unknown as { __v2e2e?: { events: TapEvent[] } }).__v2e2e?.events ?? [])) as TapEvent[];
}

export async function readTapHistory(
  page: Page,
): Promise<Array<{ t: number; ms: number; count: number; generating?: boolean; changed?: boolean }>> {
  return (await page.evaluate(
    () =>
      (window as unknown as { __v2e2e?: { history: Array<{ t: number; ms: number; count: number; generating?: boolean; changed?: boolean }> } })
        .__v2e2e?.history ?? [],
  )) as Array<{ t: number; ms: number; count: number; generating?: boolean; changed?: boolean }>;
}

export async function clearTap(page: Page): Promise<void> {
  await page.evaluate(() => {
    const w = window as unknown as { __v2e2e?: { events: unknown[]; history: unknown[] } };
    if (w.__v2e2e) {
      w.__v2e2e.events = [];
      w.__v2e2e.history = [];
    }
  });
}

// ---------------------------------------------------------------- page helpers (read-only DOM inspection)

export const LOG_SEL = '[role="log"][aria-label="会话消息"]';

/** Rendered text of the message log (used for counts/presence, never logged). */
export async function logInnerText(page: Page): Promise<string> {
  return await page.evaluate((sel) => {
    const el = document.querySelector(sel);
    return el ? (el as HTMLElement).innerText || "" : "";
  }, LOG_SEL);
}

export async function countMarker(page: Page, marker: string): Promise<number> {
  const text = await logInnerText(page);
  if (!marker) return 0;
  return text.split(marker).length - 1;
}

export async function logItemCount(page: Page): Promise<number> {
  // Message bubbles carry data-sender (me / machine id). The log's direct
  // child is a single layout wrapper, so counting children is meaningless.
  return await page.locator(`${LOG_SEL} [data-sender]`).count();
}

export async function lastItemText(page: Page): Promise<string> {
  return await page.evaluate((sel) => {
    const items = document.querySelectorAll(sel + " [data-sender]");
    const last = items[items.length - 1] as HTMLElement | undefined;
    return last ? last.innerText || "" : "";
  }, LOG_SEL);
}

/**
 * Text of the first assistant bubble after the probe user message (position
 * rule, D3-isomorphic): locate this turn's user bubble by its marker, take
 * the first non-me bubble after it, truncated at the next user bubble.
 * Returns "" when the probe user bubble or a following assistant bubble is
 * not (yet) present.
 *
 * Unlike lastItemText, later live elements (permission cards, system notes)
 * cannot break this check — they render AFTER the reply. Added 2026-11-17
 * after E2E 1117-082940: agent-zeta/send render-complete failed because a real
 * permission confirmation card in agent-zeta's live session became the last
 * bubble, while the "收到" reply was correctly rendered right under the
 * probe message.
 *
 * fromLast=true 时匹配最后一个含 marker 的用户气泡：hark 真请求探针在多轮
 * 运行里会重复出现（3 条轮换），默认的首个匹配会取到上一轮的旧回复。
 */
export async function probeReplyText(page: Page, marker: string, fromLast = false): Promise<string> {
  return await page.evaluate(
    ({ sel, marker, fromLast }: { sel: string; marker: string; fromLast: boolean }) => {
      const els = Array.from(document.querySelectorAll(sel + " [data-sender]"));
      let pu = -1;
      const n = els.length;
      for (let j = 0; j < n; j++) {
        const k = fromLast ? n - 1 - j : j;
        const t = (els[k] as HTMLElement).innerText || "";
        if ((els[k] as HTMLElement).getAttribute("data-sender") === "me" && t.includes(marker)) {
          pu = k;
          break;
        }
      }
      if (pu < 0) return "";
      for (let k = pu + 1; k < els.length; k++) {
        if ((els[k] as HTMLElement).getAttribute("data-sender") === "me") break;
        return (els[k] as HTMLElement).innerText || "";
      }
      return "";
    },
    { sel: LOG_SEL, marker, fromLast },
  );
}

/**
 * Count USER bubbles containing the marker (quote-proof: an assistant reply
 * quoting the probe does not inflate the count). Used by the hark esc
 * no-dup check — hark probes are natural sentences a reply might quote,
 * and the same probe text can repeat across runs (3-request rotation).
 */
export async function countUserBubblesWith(page: Page, marker: string): Promise<number> {
  return await page.evaluate(
    ({ sel, marker }: { sel: string; marker: string }) => {
      if (!marker) return 0;
      const els = Array.from(document.querySelectorAll(sel + ' [data-sender="me"]'));
      let n = 0;
      for (const el of els) {
        if (((el as HTMLElement).innerText || "").includes(marker)) n++;
      }
      return n;
    },
    { sel: LOG_SEL, marker },
  );
}

/**
 * Wait until the probe text is present in the rendered log AND no
 * "发送中…" note remains — i.e. the formal history message (not just the
 * optimistic bubble) confirms the send. Used by the hark send delivery
 * check: hark never produces dom_msg_id (text-form delivery), so the
 * formal-history presence is the second delivery leg next to the sent event.
 * Returns true when confirmed within timeoutMs, false on timeout.
 */
export async function waitProbeConfirmed(page: Page, probe: string, timeoutMs: number): Promise<boolean> {
  const dl = Date.now() + timeoutMs;
  while (Date.now() < dl) {
    const text = await logInnerText(page);
    if (text.includes(probe) && !text.includes("发送中…")) return true;
    await page.waitForTimeout(1000);
  }
  return false;
}

// ---------------------------------------------------------------- DIAGNOSTIC ONLY (2026-11-17 D2 diagnostic, agent-alpha interrupt)
// Temporary instrumentation for one diagnostic run. Shapes only, no content.

export interface ListShapeItem {
  i: number;
  sender: string;
  len: number;
  note: string;
}

/** Shape of the rendered message list: per bubble sender, text length, markers. */
export async function dumpListShape(page: Page): Promise<{ pill: string; count: number; items: ListShapeItem[] }> {
  const items = (await page.evaluate((sel) => {
    const els = Array.from(document.querySelectorAll(sel + " [data-sender]"));
    return els.map((el, i) => {
      const t = (el as HTMLElement).innerText || "";
      const notes: string[] = [];
      if (t.includes("已打断")) notes.push("interrupted-note");
      if (t.includes("发送中")) notes.push("sending");
      if (t.includes("正在确认是否送达")) notes.push("confirming");
      if (t.includes("⚠️")) notes.push("warn");
      if (t.includes("连接中断")) notes.push("conn-broken");
      return {
        i,
        sender: (el as HTMLElement).getAttribute("data-sender") || "?",
        len: t.length,
        note: notes.join("+") || "-",
      };
    });
  }, LOG_SEL)) as ListShapeItem[];
  return { pill: await pillText(page), count: items.length, items };
}

/** Raw history payload from the panel's own history endpoint (same-origin fetch). */
export async function dumpRawHistory(
  page: Page,
  base: string,
  machine: string,
): Promise<{
  status: number;
  generating: boolean;
  changed: boolean | null;
  version: unknown;
  seq: unknown;
  items: Array<{ id: string; seq: number | null; cid: string; role: string; len: number; prov: boolean }>;
}> {
  return (await page.evaluate(
    async ({ base, machine }: { base: string; machine: string }) => {
      const r = await fetch(`${base}/api/v1/dispatch/live/${encodeURIComponent(machine)}/history`);
      const j = (await r.json().catch(() => ({}))) as Record<string, unknown>;
      const msgs = Array.isArray(j.messages) ? (j.messages as Array<Record<string, unknown>>) : [];
      return {
        status: r.status,
        generating: !!j.generating,
        changed: typeof j.changed === "boolean" ? (j.changed as boolean) : null,
        version: j.version ?? null,
        seq: j.seq ?? null,
        items: msgs.map((m) => ({
          id: String(m.id ?? m.dom_msg_id ?? "?").slice(0, 24),
          seq: typeof m.seq === "number" ? (m.seq as number) : null,
          cid: typeof m.client_msg_id === "string" ? "Y" : "N",
          role: String(m.role ?? "?"),
          len: typeof m.text === "string" ? (m.text as string).length : 0,
          prov: !!m.provisional,
        })),
      };
    },
    { base, machine },
  )) as {
    status: number;
    generating: boolean;
    changed: boolean | null;
    version: unknown;
    seq: unknown;
    items: Array<{ id: string; seq: number | null; cid: string; role: string; len: number; prov: boolean }>;
  };
}

export async function pillText(page: Page): Promise<string> {
  // Header pill shows one of: 全双工直通 / 正在回复 / 连接不稳定 / 已断开 / 连接网页中…
  const pills = ["全双工直通", "正在回复", "连接不稳定", "已断开", "连接网页中…"];
  for (const p of pills) {
    const n = await page.getByText(p, { exact: true }).count();
    if (n > 0) return p;
  }
  return "";
}

// ---------------------------------------------------------------- DIAGNOSTIC ROUND 2 (2026-11-17 D3 diagnostic, agent-alpha interrupt)
// Fine-grained post-stop snapshots: ~150ms cadence for >=3s after the stop
// click, to decide between (A) the interrupted flag was never set and (B) it
// was set and then wiped by the +500ms reload. The 5s snapshots from round 1
// cannot see a 500ms flash, and nothing logs whether onInterrupted ran.
// One page.evaluate per snapshot (DOM list + tap events + tap history in a
// single round trip) so the cadence stays tight. Shapes only, except the
// probe-reply bubble's first 40 chars (explicitly requested for the
// stale-content side anomaly: is the reply text the probe's cat essay or a
// stale copy of an older reply?).
//
// DOM limits (grounded 2026-11-17): bubbles carry ONLY data-sender (Items.tsx
// renders no id / client_msg_id / interrupted attribute), so per-item id, seq
// and client_msg_id are NOT observable from the DOM — they come from
// dumpRawHistory (raw history payload, captured at the end of the dense
// window). The `interrupted` flag IS observable: liveMessageNote returns
// "已打断" iff m.interrupted (liveItems.ts), so note presence ⟺ flag set.

export interface FineSnapItem {
  i: number;
  sender: string;
  len: number;
  note: string;
  tag: string; // "probe-user" | "probe-reply" | ""
  head40: string; // first 40 chars, probe-reply bubble only
}

export interface FineSnap {
  dt: number;
  pill: string;
  count: number;
  noteSeen: boolean;
  items: FineSnapItem[];
  evs: string[]; // tap events since the last snapshot (deltas counted, not listed)
  hist: string[]; // history responses since the last snapshot
  evCount: number;
  histCount: number;
}

/** One dense snapshot. `cursor` tracks tap positions between calls. */
export async function fineSnapshot(
  page: Page,
  tStop: number,
  marker: string,
  cursor: { ev: number; hist: number },
  fromLast = false,
): Promise<FineSnap> {
  const snap = (await page.evaluate(
    ({ sel, tStop, marker, evFrom, histFrom, fromLast }: { sel: string; tStop: number; marker: string; evFrom: number; histFrom: number; fromLast: boolean }) => {
      const log = document.querySelector(sel);
      const logText = log ? (log as HTMLElement).innerText || "" : "";
      const bodyText = document.body ? document.body.innerText || "" : "";
      const pills = ["全双工直通", "正在回复", "连接不稳定", "已断开", "连接网页中…"];
      let pill = "";
      for (const p of pills) {
        if (bodyText.includes(p)) {
          pill = p;
          break;
        }
      }
      const els = Array.from(document.querySelectorAll(sel + " [data-sender]"));
      const raw = els.map((el, i) => {
        const t = (el as HTMLElement).innerText || "";
        const notes: string[] = [];
        if (t.includes("已打断")) notes.push("interrupted-note");
        if (t.includes("发送中")) notes.push("sending");
        if (t.includes("正在确认是否送达")) notes.push("confirming");
        if (t.includes("⚠️")) notes.push("warn");
        if (t.includes("连接中断")) notes.push("conn-broken");
        return {
          i,
          sender: (el as HTMLElement).getAttribute("data-sender") || "?",
          len: t.length,
          note: notes.join("+") || "-",
          tag: "",
          head40: "",
          _text: t,
        };
      });
      // Tag the probe user bubble (its text contains the run marker) and the
      // first assistant bubble after it (the probe reply). The D3 fix marks
      // exactly that reply, so the tags show whether its target exists.
      let pu = -1;
      // fromLast：与 probeReplyText 同理，hark 探针重复时标签落在最新一轮。
      const n = raw.length;
      for (let j = 0; j < n; j++) {
        const k = fromLast ? n - 1 - j : j;
        if (raw[k].sender === "me" && raw[k]._text.includes(marker)) {
          pu = k;
          break;
        }
      }
      if (pu >= 0) {
        raw[pu].tag = "probe-user";
        for (let k = pu + 1; k < raw.length; k++) {
          if (raw[k].sender === "me") break;
          raw[k].tag = "probe-reply";
          raw[k].head40 = raw[k]._text.slice(0, 40).replace(/\n/g, " ");
          break;
        }
      }
      const w = window as unknown as { __v2e2e?: { events: Array<Record<string, unknown>>; history: Array<Record<string, unknown>> } };
      const allEvs = w.__v2e2e?.events ?? [];
      const allHist = w.__v2e2e?.history ?? [];
      const evs = allEvs.slice(evFrom);
      const hist = allHist.slice(histFrom);
      const evLines: string[] = [];
      let deltaCount = 0;
      let lastDeltaT = 0;
      for (const e of evs) {
        const ty = String(e.type);
        if (ty === "ping") continue;
        if (ty === "delta") {
          deltaCount++;
          lastDeltaT = e.t as number;
          continue;
        }
        evLines.push(
          `+${(e.t as number) - tStop}ms ${ty}${e.status ? "/" + e.status : ""}${e.seq != null ? "#seq" + e.seq : ""}${e.dom_msg_id ? "#dom" : ""}${e.text_len != null ? " len" + e.text_len : ""}${e.code ? " code=" + e.code : ""}${e.trace_id ? " " + String(e.trace_id).slice(0, 12) : ""}`,
        );
      }
      if (deltaCount > 0) evLines.push(`+${lastDeltaT - tStop}ms ${deltaCount} deltas`);
      const histLines = hist.map(
        (h) => `+${(h.t as number) - tStop}ms hist n=${h.count} gen=${h.generating} ch=${h.changed} ${h.ms}ms`,
      );
      return {
        dt: Date.now() - tStop,
        pill,
        count: raw.length,
        noteSeen: logText.includes("已打断"),
        items: raw.map(({ _text, ...rest }) => rest),
        evs: evLines,
        hist: histLines,
        evCount: allEvs.length,
        histCount: allHist.length,
      };
    },
    { sel: LOG_SEL, tStop, marker, evFrom: cursor.ev, histFrom: cursor.hist, fromLast },
  )) as FineSnap;
  cursor.ev = snap.evCount;
  cursor.hist = snap.histCount;
  return snap;
}

/** Wait until the machine is idle (not generating). Returns false on timeout. */
export async function waitIdle(page: Page, timeoutMs = 120000): Promise<boolean> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const pill = await pillText(page);
    if (pill !== "正在回复") return true;
    await page.waitForTimeout(2000);
  }
  return (await pillText(page)) !== "正在回复";
}

/**
 * 等待 live 分支就绪（修复轮 P1-2 / 外部打断报告 P0-2）：冷启动 page 在 names
 * store 加载完成前 isLive=false，此时发送会走 turn 路径、first-token 注定超时。
 * 就绪信号（二选一）：tap 收到过一次 /history 响应，或头 pill 显示
 * 全双工直通 / 正在回复。超时则抛错（fail loudly），绝不带着未就绪的状态继续发送。
 */
export async function waitLiveReady(page: Page, timeoutMs = 30000): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const hist = await readTapHistory(page).catch(() => []);
    if (hist.length > 0) return;
    const pill = await pillText(page).catch(() => "");
    if (pill === "全双工直通" || pill === "正在回复") return;
    await page.waitForTimeout(250);
  }
  throw new Error(`live 分支 ${timeoutMs}ms 内未就绪（无 /history 响应，pill 也不是 全双工直通/正在回复）`);
}

export async function openMachine(
  page: Page,
  base: string,
  tid: string,
  opts?: { liveReadyTimeoutMs?: number },
): Promise<{ gotoMs: number; composerMs: number }> {
  const t0 = Date.now();
  await page.goto(`${base}/dispatch/#/t/${tid}`, { waitUntil: "domcontentloaded" });
  const gotoMs = Date.now() - t0;
  await page.getByRole("textbox", { name: /Enter 发送/ }).first().waitFor({ state: "visible", timeout: 60000 });
  // 修复轮：等 live 分支就绪再返回，否则调用方立即发送会走 turn 路径。
  await waitLiveReady(page, opts?.liveReadyTimeoutMs ?? 30000);
  return { gotoMs, composerMs: Date.now() - t0 };
}

/** Fill the composer and press Enter; fall back to the 发送 button if no send starts. */
export async function sendProbe(page: Page, text: string): Promise<number> {
  // 修复轮：发送前确认 live 分支就绪（经 openMachine 进来的 page 这里立刻返回；
  // 直接调用 sendProbe 时这道网兜住冷启动的 turn 路径发送）。
  await waitLiveReady(page, 10000);
  const box = page.getByRole("textbox", { name: /Enter 发送/ }).first();
  // FORCE-CLICK the composer. While a permission card is pending in the
  // machine's live session, the panel auto-shows an explanatory tooltip
  // ("对方需要你确认：允许…？") that floats over the composer and blocks a
  // normal click (E2E 1117-083548 + 1117-083908 + repro 1117-084414 all
  // failed at agent-beta/interrupt with the identical click timeout).
  // Dismissing the tooltip is not an option (probe-tooltip3, 2026-11-17):
  // its × is an SVG icon button with EMPTY innerText (no text "×" element
  // exists anywhere on the page), and Escape does not dismiss it. A
  // force-click dispatches directly to the textarea (focus only, no side
  // effect) and was verified to work with the tooltip present; fill + Enter
  // then proceed normally. The permission itself is untouched — it stays
  // pending for the user to allow/deny.
  await box.click({ timeout: 15000, force: true });
  await box.fill(text);
  const tSend = Date.now();
  await box.press("Enter");
  await page.waitForTimeout(5000);
  const evs = await readTapEvents(page);
  const started = evs.some((e) => e.type === "__input_start" && e.t >= tSend - 1000);
  if (!started) {
    // 修复轮：fallback 点击前必须先确认发送真的没出去——盲点是颗上膛的子弹：
    // busy 时按钮文案是「打断并发送」，getByRole name:"发送" 默认子串匹配会命中它，
    // 一点就打断在途生成（还可能重发）。三道关，缺一不可：
    // 1) 探针文本已在 DOM 里 = 乐观气泡已渲染，发送已出去，不要点；
    // 2) 按钮必须精确是「发送」（exact），不是「打断并发送」；
    // 3) 确认不了就直接抛错，绝不盲点。
    const logText = await logInnerText(page).catch(() => "");
    if (text && logText.includes(text)) return tSend;
    const btn = page.getByRole("button", { name: "发送", exact: true }).first();
    if (await btn.isVisible().catch(() => false)) {
      await btn.click();
      return Date.now();
    }
    throw new Error("sendProbe fallback 拒绝点击：5 秒内无 __input_start，DOM 里也没有探针文本，且没有精确的「发送」按钮");
  }
  return tSend;
}

/** Wait for a tap event matching pred, starting from events after tFrom. */
export async function waitTapEvent(
  page: Page,
  pred: (e: TapEvent) => boolean,
  tFrom: number,
  timeoutMs: number,
): Promise<TapEvent | null> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const evs = await readTapEvents(page);
    const hit = evs.find((e) => e.t >= tFrom - 1000 && pred(e));
    if (hit) return hit;
    await page.waitForTimeout(500);
  }
  return null;
}

export function traceOf(evs: TapEvent[]): string | undefined {
  for (const e of evs) {
    if (e.trace_id && e.trace_id.startsWith("tr_")) return e.trace_id;
  }
  return undefined;
}

// ---------------------------------------------------------------- scheduler guard (injection only)

/** Current hour in Asia/Shanghai (0-23). */
export function cstHourNow(): number {
  return Number(new Date(Date.now() + 8 * 3600 * 1000).toISOString().slice(11, 13));
}

/** Hard window: injection scenarios refuse to run 01:00-03:59 CST. */
export function inForbiddenWindow(): boolean {
  const h = cstHourNow();
  return h >= 1 && h < 4;
}

export function runCmd(cmd: string, timeoutMs = 30000): { code: number; stdout: string; stderr: string } {
  try {
    const out = execSync(cmd, { timeout: timeoutMs, encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] });
    return { code: 0, stdout: out, stderr: "" };
  } catch (e) {
    const err = e as { status?: number; stdout?: string; stderr?: string; message?: string };
    return {
      code: err.status ?? 1,
      stdout: typeof err.stdout === "string" ? err.stdout : "",
      stderr: typeof err.stderr === "string" ? err.stderr : String(err.message || e),
    };
  }
}

/**
 * Refuse injection when the rhythm scheduler is mid-cycle or a pause is
 * imminent for the target box. Checks (all read-only):
 *   1. flock on rhythm-scheduler.lock — free within 90s (a run holds it
 *      briefly; a pause cycle holds it for minutes);
 *   2. rhythm-scheduler.log tail — a "pause cycle START" with no matching
 *      verdict line in the last 20 min means a cycle is in flight;
 *   3. rhythm-state.json — target box "deadline" within 20 min means a
 *      pause is imminent.
 * Returns {ok:false, reason} on any refusal.
 */
export function checkSchedulerClear(targetBox: string): { ok: boolean; reason: string } {
  if (inForbiddenWindow()) return { ok: false, reason: `forbidden window 01:00-03:59 CST (now ${cstHourNow()}:xx)` };
  if (targetBox === "controller") return { ok: true, reason: "controller target: rhythm scheduler only pauses boxes" };

  // 1. flock probe (up to 90s — a normal 2-min cron run holds it briefly).
  let flockFree = false;
  for (let i = 0; i < 9; i++) {
    const r = runCmd(`flock -n ${RHYTHM_LOCK} -c true`, 15000);
    if (r.code === 0) {
      flockFree = true;
      break;
    }
    execSync("sleep 10", { timeout: 15000 });
  }
  if (!flockFree) return { ok: false, reason: "rhythm-scheduler.lock held >90s (cycle likely in progress)" };

  // 2. log tail: START without verdict in the last 20 min.
  try {
    const log = readFileSync(RHYTHM_LOG, "utf8");
    const lines = log.split("\n").filter(Boolean).slice(-300);
    let lastStart = -1;
    let lastVerdict = -1;
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i] as string;
      if (line.includes("=== pause cycle START")) lastStart = i;
      if (/=== pause cycle \S+: (success|failed|aborted)/.test(line)) lastVerdict = i;
    }
    if (lastStart > lastVerdict && lastStart >= 0) {
      const m = (lines[lastStart] as string).match(/^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) UTC\]/);
      if (m) {
        const startedAt = Date.parse(m[1] + "Z");
        if (Date.now() - startedAt < 20 * 60 * 1000) {
          return { ok: false, reason: `pause cycle in flight (START at ${m[1]} UTC, no verdict yet)` };
        }
      } else {
        return { ok: false, reason: "pause cycle START without verdict in recent log tail" };
      }
    }
  } catch {
    return { ok: false, reason: "cannot read rhythm-scheduler.log — refusing to inject blind" };
  }

  // 3. deadline check for the target box.
  try {
    const st = JSON.parse(readFileSync(RHYTHM_STATE, "utf8")) as Record<string, { deadline?: string }>;
    const dl = st[targetBox]?.deadline;
    if (dl) {
      const m = dl.match(/^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2}) CST$/);
      if (m) {
        const epoch = Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4] - 8, +m[5], +m[6]);
        const leftMs = epoch - Date.now();
        if (leftMs < 20 * 60 * 1000) {
          return { ok: false, reason: `box ${targetBox} scheduler deadline in ${Math.max(0, Math.round(leftMs / 60000))} min (pause imminent)` };
        }
      }
    }
  } catch {
    return { ok: false, reason: "cannot read rhythm-state.json — refusing to inject blind" };
  }
  return { ok: true, reason: "scheduler clear" };
}

// ---------------------------------------------------------------- injection helpers (destructive; guarded by caller)

/** Schedule `systemctl --user start <unit>` in N seconds, detached (survives us). */
export function scheduleDelayedStart(unit: string, delayS: number): void {
  runCmd(
    `setsid nohup bash -c 'sleep ${delayS}; systemctl --user start ${unit}' >/dev/null 2>&1 < /dev/null & disown; echo scheduled`,
    15000,
  );
}

/** SSH user@host for a box, parsed from its tunnel unit (no hardcoded users). */
export function sshBoxUser(box: string): string | null {
  const tun = BOX_TUNNEL[box];
  if (!tun) return null;
  try {
    const unit = readFileSync(join(HOME, ".config", "systemd", "user", tun.unit), "utf8");
    const m = unit.match(/(ibssh_[a-z0-9]+@ssh\.instabox\.sh)/);
    return m ? m[1] : null;
  } catch {
    return null;
  }
}

export function killDaemon(box: string): { code: number; stdout: string; stderr: string } {
  if (box === "controller") {
    return runCmd("systemctl --user kill --signal=SIGKILL web-auto.service", 30000);
  }
  const user = sshBoxUser(box);
  if (!user) return { code: 1, stdout: "", stderr: `no ssh user found for box ${box}` };
  return runCmd(
    `ssh -p 2222 -o BatchMode=yes -o ConnectTimeout=15 ${user} 'systemctl --user kill --signal=SIGKILL web-auto.service'`,
    60000,
  );
}

export function restartDaemon(box: string): { code: number; stdout: string; stderr: string } {
  if (box === "controller") {
    return runCmd("systemctl --user restart web-auto.service", 60000);
  }
  const user = sshBoxUser(box);
  if (!user) return { code: 1, stdout: "", stderr: `no ssh user found for box ${box}` };
  return runCmd(
    `ssh -p 2222 -o BatchMode=yes -o ConnectTimeout=15 ${user} 'systemctl --user restart web-auto.service'`,
    60000,
  );
}

/** Daemon base URL for health probes. Boxes: prefer the tunnel port (survives daemon kill). */
export function daemonHealthUrl(box: string, via: "tunnel" | "tailscale" = "tunnel"): string {
  if (box === "controller") return "http://127.0.0.1:8920/api/health";
  if (via === "tailscale") return `http://${BOX_TAILNET[box]}:8920/api/health`;
  return `http://127.0.0.1:${BOX_TUNNEL[box]?.port}/api/health`;
}

export interface HealthInfo {
  ok: boolean;
  epoch?: string;
  build?: string;
  uptime_s?: number;
  accounts?: number;
  account_status?: Record<string, { logged_in?: boolean | null; busy?: boolean }>;
}

export async function daemonHealth(url: string): Promise<HealthInfo | null> {
  try {
    const tok = daemonToken();
    const r = await httpGetJson(url, { Authorization: "Bearer " + tok }, 8000);
    if (r.status !== 200) return null;
    const j = r.json as HealthInfo;
    return j && j.ok === true ? j : null;
  } catch {
    return null;
  }
}

/** Poll until healthy (and, if oldEpoch given, until the epoch changes = restarted). */
export async function waitDaemonHealthy(
  url: string,
  oldEpoch: string | null,
  timeoutMs: number,
): Promise<HealthInfo | null> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const h = await daemonHealth(url);
    if (h && (!oldEpoch || h.epoch !== oldEpoch)) return h;
    await new Promise((r) => setTimeout(r, 2000));
  }
  return null;
}

/** Current gateway route table (exists only after lane-B gateway lands). */
export function readRoutesJson(): Record<string, { current?: string; flapping?: boolean }> | null {
  try {
    if (!existsSync(ROUTES_JSON)) return null;
    return JSON.parse(readFileSync(ROUTES_JSON, "utf8")) as Record<string, { current?: string; flapping?: boolean }>;
  } catch {
    return null;
  }
}

export function portListening(port: number): boolean {
  // ss is the reliable check ( /dev/tcp is bash-only; execSync uses /bin/sh ).
  const r = runCmd(`ss -ltn | grep -q '127.0.0.1:${port} ' && echo open`, 10000);
  return r.stdout.includes("open");
}

export { WORKBENCH_DIR, ROUTES_JSON };
