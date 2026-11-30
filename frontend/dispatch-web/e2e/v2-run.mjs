// v2-run.mjs — flag runner for the v2 dispatch-panel E2E simulation.
//
// Translates CLI flags into the env vars v2-sync-live.spec.ts reads, then
// spawns Playwright (desktop project, 1 worker — machines run sequentially,
// one live send at a time).
//
// Usage (run on controller, from ~/tools/workbench/frontend/dispatch-web):
//   node e2e/v2-run.mjs --machines agent-alpha --read-only --scenarios history
//   node e2e/v2-run.mjs                                   # all machines, all scenarios
//   node e2e/v2-run.mjs --machines agent-alpha,agent-beta --scenarios history,send
//   node e2e/v2-run.mjs --inject daemon-kill --box edge-box-3    # injection (Phase 4 only)
//   node e2e/v2-run.mjs --inject tunnel-kill,daemon-kill --box edge-box-2
//   node e2e/v2-run.mjs --list                            # print scenarios, exit
//
// Flags:
//   --machines a,b     comma list (default: all 7)
//   --scenarios a,b    history,send,interrupt,click,esc (default: all)
//   --read-only        only the history scenario (no sends/clicks/interrupts)
//   --inject a,b       daemon-kill,tunnel-kill,workbench-restart,primary-block
//   --box <box>        exactly one box for injection: controller|edge-box-3|edge-box-2|edge-box-1
//   --base <url>       panel base (default http://127.0.0.1:8080)
//   --log-dir <dir>    run log dir (default results/v2-e2e/<runId>/)
//   --send-timeout-ms  wait for done (default 240000)
//
// Exit code = Playwright's. Logs land in the printed run directory.
// NEW file (Phase 4 prep, 2026-11-17). No production code modified.

import { spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = join(HERE, ".."); // dispatch-web root

const MACHINES = ["agent-alpha", "agent-beta", "agent-zeta", "agent-epsilon", "hark", "agent-gamma", "agent-delta"];
const SCENARIOS = ["history", "send", "interrupt", "click", "esc", "mount"];
const INJECTS = ["daemon-kill", "tunnel-kill", "workbench-restart", "primary-block"];
const BOXES = ["controller", "edge-box-3", "edge-box-2", "edge-box-1"];

function usage(exitCode) {
  console.log(`v2 E2E runner — drives the REAL dispatch panel on controller.
Usage: node e2e/v2-run.mjs [flags]
  --machines a,b     default: ${MACHINES.join(",")}
  --scenarios a,b    default: ${SCENARIOS.join(",")}
  --read-only        history only (no sends/clicks/interrupts)
  --inject a,b       ${INJECTS.join(",")} (requires --box, Phase 4 only)
  --box <box>        ${BOXES.join(" | ")} (exactly one)
  --base <url>       default http://127.0.0.1:8080
  --log-dir <dir>    default results/v2-e2e/<runId>/
  --send-timeout-ms  default 240000
  --list             print scenarios and exit`);
  process.exit(exitCode);
}

const args = process.argv.slice(2);
const flags = {};
for (let i = 0; i < args.length; i++) {
  const a = args[i];
  if (a === "--list") {
    console.log("machines:  " + MACHINES.join(", "));
    console.log("scenarios: " + SCENARIOS.join(", "));
    console.log("inject:    " + INJECTS.join(", "));
    console.log("boxes:     " + BOXES.join(", "));
    process.exit(0);
  }
  if (a === "--help" || a === "-h") usage(0);
  if (a === "--read-only") {
    flags.readOnly = true;
    continue;
  }
  const m = a.match(/^--(machines|scenarios|inject|box|base|log-dir|send-timeout-ms)$/);
  if (!m) {
    console.error("unknown flag: " + a);
    usage(2);
  }
  const v = args[++i];
  if (v === undefined || v.startsWith("--")) {
    console.error("flag " + a + " needs a value");
    usage(2);
  }
  flags[m[1]] = v;
}

const split = (s) => s.split(",").map((x) => x.trim().toLowerCase()).filter(Boolean);
const machines = flags.machines ? split(flags.machines) : MACHINES;
const scenarios = flags.scenarios ? split(flags.scenarios) : SCENARIOS;
const inject = flags.inject ? split(flags.inject) : [];
const box = (flags.box || "").trim().toLowerCase();

for (const m of machines) {
  if (!MACHINES.includes(m)) {
    console.error("unknown machine: " + m);
    process.exit(2);
  }
}
for (const s of scenarios) {
  if (!SCENARIOS.includes(s)) {
    console.error("unknown scenario: " + s);
    process.exit(2);
  }
}
for (const j of inject) {
  if (!INJECTS.includes(j)) {
    console.error("unknown injection: " + j);
    process.exit(2);
  }
}
if (inject.length > 0) {
  if (!box) {
    console.error("--inject requires --box <one box>");
    process.exit(2);
  }
  if (!BOXES.includes(box)) {
    console.error("unknown box: " + box);
    process.exit(2);
  }
}
if (box && inject.length === 0) {
  console.error("--box without --inject does nothing; add --inject <names>");
  process.exit(2);
}

const d = new Date(Date.now() + 8 * 3600 * 1000);
const p = (n) => String(n).padStart(2, "0");
// Seconds included: two runs in the same minute must not share a log dir.
const runId = `${p(d.getUTCMonth() + 1)}${p(d.getUTCDate())}-${p(d.getUTCHours())}${p(d.getUTCMinutes())}${p(d.getUTCSeconds())}`;
const logDir = flags["log-dir"] || join(ROOT, "results", "v2-e2e", runId);

const env = {
  ...process.env,
  V2_E2E_LIVE: "1",
  V2_MACHINES: machines.join(","),
  V2_SCENARIOS: scenarios.join(","),
  V2_READ_ONLY: flags.readOnly ? "1" : "0",
  V2_INJECT: inject.join(","),
  V2_INJECT_BOX: box,
  V2_BASE: flags.base || "http://127.0.0.1:8080",
  V2_LOG_DIR: logDir,
  V2_SEND_TIMEOUT_MS: flags["send-timeout-ms"] || "240000",
};
if (inject.length > 0) env.V2_E2E_INJECT = "1";

const spec = join(HERE, "v2-sync-live.spec.ts");
if (!existsSync(spec)) {
  console.error("spec not found: " + spec);
  process.exit(2);
}

console.log(`[v2-run] run=${runId} machines=${machines.join(",")} scenarios=${scenarios.join(",")} readOnly=${!!flags.readOnly} inject=${inject.join(",") || "none"} box=${box || "-"}`);
console.log(`[v2-run] logs: ${logDir}/run.jsonl`);
const r = spawnSync("npx", ["playwright", "test", spec, "--project=desktop", "--workers=1"], {
  cwd: ROOT,
  env,
  stdio: "inherit",
});
console.log(`[v2-run] exit=${r.status} logs: ${logDir}/run.jsonl summary: ${logDir}/summary.json`);
process.exit(r.status ?? 1);
