// 测试数据：真实接口响应（e2e/seed.py 灌数据后抓取，见 fixtures/）+ 小工厂函数。
import machines from "./fixtures/machines.json";
import threads from "./fixtures/threads.json";
import threadsAll from "./fixtures/threads_all.json";
import rich from "./fixtures/thread_rich.json";
import approval from "./fixtures/thread_approval.json";
import done from "./fixtures/thread_done.json";
import failed from "./fixtures/thread_failed.json";
import queued from "./fixtures/thread_queued.json";
import overview from "./fixtures/overview.json";
import search from "./fixtures/search.json";
import protocol from "./fixtures/protocol.json";
import ids from "./fixtures/ids.json";
import { deriveUiState } from "@/lib/sessions";
import type { DEvent, InstaboxFleet, Machine, MachinesRes, Overview, SearchRes, Thread, ThreadRow, ThreadTurn } from "@/lib/types";

const clone = <T>(x: unknown): T => JSON.parse(JSON.stringify(x)) as T;
export const fx = {
  machines: () => clone<MachinesRes>(machines), threads: () => clone<{ threads: ThreadRow[] }>(threads), threadsAll: () => clone<{ threads: ThreadRow[] }>(threadsAll),
  rich: () => clone<Thread>(rich), approval: () => clone<Thread>(approval), done: () => clone<Thread>(done), failed: () => clone<Thread>(failed), queued: () => clone<Thread>(queued),
  overview: () => clone<Overview>(overview), search: () => clone<SearchRes>(search), protocol: () => clone<Record<string, unknown>>(protocol), ids: ids as Record<string, unknown>,
  /** 舰队：服务端已排好序（冷却最前，其次按剩余升序）。 */
  instabox: () => clone<InstaboxFleet>({
    success: true, updated_at: "11-16 23:40:00",
    state_file: { path: "~/instabox-keepalive/rhythm-state.json", age_sec: 26, ok: true },
    warning: null,
    boxes: [
      { id: "edge-box-1", state: "cooling", state_label: "冷却中", run_started_at: null, max_run_min: 480, deadline: null, remaining_sec: null, elapsed_sec: null, progress: null, cooldown_until: "11-17 00:12", cooldown_remaining_sec: 1920, last_decision: "cooling",
        accounts: [{ id: "agent-gamma", ok: false, logged_in: null, busy: null }, { id: "agent-delta", ok: false, logged_in: null, busy: null }] },
      { id: "edge-box-3", state: "running", state_label: "运行中", run_started_at: "11-16 19:43", max_run_min: 240, deadline: "11-16 23:43", remaining_sec: 274, elapsed_sec: 14126, progress: 0.98, cooldown_until: null, cooldown_remaining_sec: null, last_decision: "wait",
        accounts: [{ id: "agent-zeta", ok: true, logged_in: true, busy: false }, { id: "agent-epsilon", ok: true, logged_in: true, busy: false }] },
      { id: "edge-box-2", state: "running", state_label: "运行中", run_started_at: "11-16 22:37", max_run_min: 120, deadline: "11-17 00:37", remaining_sec: 3512, elapsed_sec: 3688, progress: 0.51, cooldown_until: null, cooldown_remaining_sec: null, last_decision: "wait",
        accounts: [{ id: "hark", ok: true, logged_in: true, busy: false }] },
      { id: "edge-box-4", state: "running", state_label: "运行中", run_started_at: "11-16 22:48", max_run_min: 120, deadline: "11-17 00:48", remaining_sec: 4204, elapsed_sec: 2996, progress: 0.42, cooldown_until: null, cooldown_remaining_sec: null, last_decision: "wait",
        accounts: [] },
    ],
  }),
};

let seq = 1000;
export function ev(t: Partial<ThreadTurn> & { id: string }, kind: string, text: string, extra: Partial<DEvent> = {}): DEvent {
  seq++;
  return { id: seq, turn_id: t.id, seq, kind, text, created_at: "2026-11-06T05:18:00Z", turn: { machine_id: "hatch", title: "t", status: "running", created_at: "2026-11-06T05:18:00Z", thread_id: t.id, ...t } as ThreadTurn, ...extra };
}
export function turn(p: Partial<ThreadTurn> & { id: string }): ThreadTurn {
  return { machine_id: "hatch", title: "轮次", status: "running", created_at: "2026-11-06T05:18:00Z", events: [], decisions: {}, kind: "task", parent_id: null, thread_id: p.id, ...p };
}
export const task = turn;
export function row(p: Partial<ThreadRow> & { thread_id: string }): ThreadRow {
  const base: ThreadRow = { machine_id: "hatch", title: "会话", pinned: false, archived: false, deleted: false, bucket: "active", status: "running", ui_state: "working", reason: "",
    turns: 1, children: 0, awaiting: 0, last_activity: "2026-11-06T05:18:00Z", last_ts: 1793942280, cursor: 1, preview: { kind: "output", text: "x" }, ...p };
  // 未显式给 ui_state 时按状态推导，保证工厂行与分区逻辑一致
  if (p.ui_state === undefined) base.ui_state = deriveUiState(base);
  return base;
}
export function machine(p: Partial<Machine> & { id: string }): Machine {
  return { display_name: p.id, registered: true, tailnet_online: true, heartbeat_live: true, last_heartbeat_ago_s: 1, current: { running: 0, queued: 0, done: 0, failed: 0 }, protocol: 2, ...p };
}
