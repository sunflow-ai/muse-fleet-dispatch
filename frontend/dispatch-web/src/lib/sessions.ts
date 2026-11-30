// 会话列表的纯逻辑：按注意力分区、筛选、搜索、未读、机器分组、「这台机器最该看的会话」。
import type { ThreadRow, UiState } from "./types";
import type { LiveCtx } from "./liveUnread";

export type Filter = "all" | "active" | "awaiting" | "failed" | "unread";
export const SECTIONS = [
  { id: "pinned", label: "置顶" }, { id: "needs_you", label: "需要你" }, { id: "working", label: "工作中" },
  { id: "idle", label: "空闲" }, { id: "closed", label: "已关闭" }, { id: "deleted", label: "已删除" },
] as const;
export type SectionId = (typeof SECTIONS)[number]["id"];

/** 服务端 ui_state 缺失时（旧缓存 / 本地乐观行）的最小兜底推导；正常路径以服务端为准。 */
export function deriveUiState(r: Pick<ThreadRow, "awaiting" | "status">): UiState {
  if (r.awaiting > 0) return "needs_you";
  if (r.status === "failed") return "error";
  if (r.status === "running" || r.status === "queued") return "working";
  return "idle";
}
export const uiStateOf = (r: ThreadRow): UiState => r.ui_state ?? deriveUiState(r);

// 只有「需要人看」的最新动态才算未读：agent 回复 / 出错 / 决策卡 / 中继消息 / 子会话结束 / 卡片块，
// 以及待决策、失败状态。progress / relay_progress / meta / status / system / child / file / user
// 只推高 cursor，不应让左侧反复出现未读（否则跑着的会话永远未读）。
const ATTENTION_KINDS = new Set(["output", "error", "decision", "decision_expired", "decision_answer", "child_done", "relay", "blocks"]);
export const needsAttention = (r: ThreadRow) =>
  r.awaiting > 0 || r.status === "failed" || (r.preview != null && ATTENTION_KINDS.has(r.preview.kind));
const turnUnread = (r: ThreadRow, seen: Record<string, number>) => r.cursor > (seen[r.thread_id] ?? 0) && needsAttention(r);
/** 透传机器的会话行不再看 turn 游标（已冻住）：机器 live 未读时，只有它的代表行（最近活动的未关闭会话）亮圆点。 */
export const isUnread = (r: ThreadRow, seen: Record<string, number>, lu?: LiveCtx) =>
  lu && lu.pass.has(r.machine_id) ? lu.unread.has(r.machine_id) && lu.anchor.get(r.machine_id) === r.thread_id : turnUnread(r, seen);

export function sectionOf(r: ThreadRow): SectionId {
  if (r.deleted) return "deleted";
  if (r.archived) return "closed";
  if (r.pinned) return "pinned";
  const s = uiStateOf(r);
  // 异常需要人处理，和待决策一起进「需要你」
  if (s === "needs_you" || s === "error") return "needs_you";
  if (s === "working") return "working";
  return "idle";
}

export function matches(r: ThreadRow, q: string, name: (id: string) => string): boolean {
  if (!q) return true;
  const hay = [r.title, r.auto_title ?? "", r.preview?.text ?? "", r.machine_id, name(r.machine_id), r.thread_id].join(" ").toLowerCase();
  return q.toLowerCase().split(/\s+/).filter(Boolean).every((w) => hay.includes(w));
}

export function passFilter(r: ThreadRow, f: Filter, seen: Record<string, number>, lu?: LiveCtx): boolean {
  switch (f) {
    case "active": return uiStateOf(r) === "working";
    case "awaiting": return r.awaiting > 0;
    case "failed": return r.status === "failed" || r.bucket === "failed";
    case "unread": return isUnread(r, seen, lu);
    default: return true;
  }
}

export function group(rows: ThreadRow[]): { id: SectionId; label: string; rows: ThreadRow[] }[] {
  const by = new Map<SectionId, ThreadRow[]>();
  for (const r of rows) {
    const s = sectionOf(r);
    by.set(s, [...(by.get(s) ?? []), r]);
  }
  return SECTIONS.filter((s) => by.has(s.id)).map((s) => ({ id: s.id, label: s.label, rows: by.get(s.id) as ThreadRow[] }));
}

export function byMachine(rows: ThreadRow[], order: string[]): { mid: string; rows: ThreadRow[] }[] {
  const by = new Map<string, ThreadRow[]>();
  for (const r of rows) by.set(r.machine_id, [...(by.get(r.machine_id) ?? []), r]);
  const ids = [...order.filter((i) => by.has(i)), ...[...by.keys()].filter((i) => !order.includes(i)).sort()];
  return ids.map((mid) => ({ mid, rows: by.get(mid) as ThreadRow[] }));
}

/** 切到一台机器时右侧跟着打开的会话：需要你（待决策 / 异常）> 工作中 > 最近。 */
export function pickThread(rows: ThreadRow[], mid: string): ThreadRow | null {
  const mine = rows.filter((r) => r.machine_id === mid && !r.deleted && !r.archived);
  return mine.find((r) => r.awaiting > 0) ?? mine.find((r) => sectionOf(r) === "needs_you") ?? mine.find((r) => sectionOf(r) === "working")
    ?? [...mine].sort((a, b) => b.last_ts - a.last_ts)[0] ?? null;
}

export function unreadCount(rows: ThreadRow[], seen: Record<string, number>, mid?: string, lu?: LiveCtx): number {
  const n = rows.filter((r) => !r.deleted && !r.archived && (!mid || r.machine_id === mid) && isUnread(r, seen, lu)).length;
  // 透传机器 live 未读但列表里没有它的会话行：也算一个
  let orphan = 0;
  if (lu) for (const m of lu.unread) if ((!mid || m === mid) && !lu.anchor.has(m)) orphan++;
  return n + orphan;
}

/** 待决策数（未删除的会话里还开着的决策卡，按会话的 awaiting 计数求和）；mid 给定时只算这台机器。 */
export function awaitingCount(rows: ThreadRow[], mid?: string): number {
  return rows.reduce((a, r) => a + (!r.deleted && (!mid || r.machine_id === mid) && r.awaiting > 0 ? r.awaiting : 0), 0);
}
