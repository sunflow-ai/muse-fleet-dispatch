// 纯函数归并：把实时事件并入打开的会话与会话列表。无副作用；UI 层只负责调用。
import type { DEvent, Thread, ThreadRow, ThreadTurn, DecisionState, DeltaData } from "./types";
import { deriveUiState } from "./sessions";
import { safeJson } from "./util";
import { ts } from "./time";

export function threadOf(e: DEvent): string { return e.turn?.thread_id || e.turn_id; }

/** 返回新的 Thread（不可变）；needRefetch=true 表示来了本会话的新轮次但缺 prompt / 缺轮次摘要，需要补拉整段。 */
export function applyToThread(th: Thread, e: DEvent): { thread: Thread; needRefetch: boolean } {
  if (threadOf(e) !== th.thread_id && !th.turns.some((t) => t.id === e.turn_id)) return { thread: th, needRefetch: false };
  let needRefetch = false;
  const turns = th.turns.slice();
  let i = turns.findIndex((t) => t.id === e.turn_id);
  if (i < 0) {
    if (!e.turn) return { thread: th, needRefetch: true };
    turns.push({ ...e.turn, events: [], decisions: {} });
    i = turns.length - 1;
    if (!e.turn.prompt && e.turn.kind !== "turn" && !e.turn.parent_id) needRefetch = true;
  }
  const cur = turns[i] as ThreadTurn;
  // 最终落盘事件到达时，过滤掉先前的临时流式打字事件（id === -1）
  const baseEvents = e.kind === "output" ? cur.events.filter((x) => x.id !== -1) : cur.events;
  if (baseEvents.some((x) => x.seq === e.seq)) return { thread: th, needRefetch: false };
  const { turn: _t, ...ev } = e;
  const events = [...baseEvents, ev].sort((a, b) => a.seq - b.seq);
  const decisions: Record<string, DecisionState> = { ...cur.decisions };
  const j = safeJson<{ qid?: string; option_id?: string; label?: string; text?: string; follow_up_turn_id?: string; expires_at?: string }>(e.text);
  if (j?.qid) {
    if (e.kind === "decision" && !decisions[j.qid]) decisions[j.qid] = { status: "open", expires_at: j.expires_at ?? null };
    if (e.kind === "decision_answer") decisions[j.qid] = { status: "answered", option_id: j.option_id ?? null, label: j.label ?? null, text: j.text ?? null, follow_up_turn_id: j.follow_up_turn_id ?? null };
    if (e.kind === "decision_expired") decisions[j.qid] = { status: "expired" };
    if (e.kind === "decision_closed") decisions[j.qid] = { status: "closed" };
  }
  turns[i] = { ...cur, ...(e.turn ?? {}), prompt: cur.prompt ?? e.turn?.prompt, events, decisions } as ThreadTurn;
  return { thread: { ...th, turns, cursor: Math.max(th.cursor, e.id) }, needRefetch };
}

/** 流式 Token 增量归并：将 delta 追加进当前轮次活跃气泡（打字机毫秒级动效） */
export function applyDeltaToThread(th: Thread, d: DeltaData): Thread {
  const tid = d.thread_id || d.turn_id;
  if (th.thread_id !== tid && !th.turns.some((t) => t.id === d.turn_id)) return th;
  const turns = th.turns.slice();
  let i = turns.findIndex((t) => t.id === d.turn_id);
  if (i < 0) {
    if (th.thread_id !== tid) return th;
    const newTurn: ThreadTurn = {
      id: d.turn_id,
      thread_id: tid,
      machine_id: th.turns[0]?.machine_id || "",
      title: th.turns[0]?.title || "新轮次",
      prompt: "",
      status: "running",
      created_by: "",
      created_at: new Date().toISOString(),
      started_at: new Date().toISOString(),
      events: [],
      decisions: {},
    };
    turns.push(newTurn);
    i = turns.length - 1;
  }
  const cur = turns[i] as ThreadTurn;
  const evs = cur.events.slice();
  const streamIdx = evs.findIndex((e) => e.id === -1);
  if (streamIdx >= 0) {
    evs[streamIdx] = { ...evs[streamIdx]!, text: evs[streamIdx]!.text + d.delta };
  } else if (d.delta) {
    evs.push({
      id: -1,
      turn_id: d.turn_id,
      seq: (evs.length ? Math.max(...evs.map((e) => e.seq)) : 0) + 1,
      kind: "output",
      text: d.delta,
      created_at: new Date().toISOString()
    });
  }
  turns[i] = { ...cur, status: d.done ? "done" : "running", events: evs };
  return { ...th, turns };
}

export function bucketOf(r: Pick<ThreadRow, "archived" | "awaiting" | "status">): string {
  if (r.archived) return "closed";
  if (r.awaiting) return "awaiting";
  if (r.status === "running" || r.status === "queued") return "active";
  return r.status === "failed" ? "failed" : "done";
}

/** 会话列表：返回新列表与是否需要整表刷新（未知会话 / meta 变更）。 */
export function applyToRows(rows: ThreadRow[], e: DEvent): { rows: ThreadRow[]; refetch: boolean } {
  const tid = threadOf(e);
  const idx = rows.findIndex((r) => r.thread_id === tid);
  if (idx < 0 || e.kind === "meta") return { rows, refetch: true };
  const r = { ...(rows[idx] as ThreadRow) };
  const t = ts(e.created_at);
  r.last_activity = e.created_at;
  if (!Number.isNaN(t)) r.last_ts = Math.max(r.last_ts, t / 1000);
  r.cursor = Math.max(r.cursor, e.id);
  r.preview = { kind: e.kind, text: previewText(e), turn_id: e.turn_id, at: e.created_at };
  if (e.turn && !e.turn.parent_id) r.status = e.turn.status;
  if (e.kind === "decision") r.awaiting += 1;
  if (e.kind === "decision_answer" || e.kind === "decision_expired" || e.kind === "decision_closed") r.awaiting = Math.max(0, r.awaiting - 1);
  r.bucket = bucketOf(r);
  // 本地推进 ui_state（服务端随后整表刷新时以服务端为准）
  r.ui_state = deriveUiState(r);
  r.reason = e.kind === "decision" ? "等待你的决定" : r.ui_state === "error" ? "出现错误" : r.ui_state === "working" ? "正在处理" : "";
  const out = rows.slice();
  out[idx] = r;
  out.sort((a, b) => Number(b.pinned) - Number(a.pinned) || b.last_ts - a.last_ts);
  return { rows: out, refetch: false };
}

export function previewText(e: Pick<DEvent, "kind" | "text">): string {
  const j = safeJson<Record<string, unknown>>(e.text) ?? {};
  const s = (k: string) => (typeof j[k] === "string" ? (j[k] as string) : "");
  switch (e.kind) {
    case "decision": return "❓ " + (s("question") || "需要你决定");
    case "decision_answer": return "已答：" + (s("label") || s("text"));
    case "decision_expired": return "决策已过期";
    case "child": return (j.relay ? "发起 Hark 中继 · " : `委托 → ${s("machine_id")} · `) + s("title");
    case "child_done": return "子会话" + (s("status") === "done" ? "完成" : s("status") === "failed" ? "失败" : "结束") + (s("summary") ? "：" + s("summary") : "");
    case "file": return "📎 " + (s("name") || "附件");
    case "blocks": return s("text") || "[卡片] " + ((j.blocks as { title?: string; type?: string }[] | undefined) ?? []).map((b) => b.title || b.type).join(" · ");
    case "relay": return "Hark：" + e.text;
    default: return e.text;
  }
}
