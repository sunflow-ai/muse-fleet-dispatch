// 透传机器（passthrough：agent-alpha / agent-gamma）的未读：不看 DB 的 turn 游标（turn 已冻住），
// 只看 live DOM 里「最后一条真实 assistant 消息」的 id 有没有变。
//   1. 只在 generating 为 false 时判未读（生成中 id 会在合成 / 真实之间换）；
//   2. 只取最后一条有文字或按钮的 assistant，跳过合成 id（s- / a- / live-streaming）与 v2 临时候选（prov-）与正文为空的 browser-task 条目；
//   3. 已读标记只存真实 id；
//   4. 页面重启后短暂返回 0 条消息时，保留上一次的「最新 id」，不清已读。
import type { ThreadRow } from "./types";
import type { LiveMessage } from "./livePipe";

const SYNTHETIC = /^(s-|a-|live-streaming|prov-)/;

export function latestRealAssistantId(msgs: readonly LiveMessage[]): string | undefined {
  for (let i = msgs.length - 1; i >= 0; i--) {
    const m = msgs[i];
    if (!m || m.role !== "assistant" || !m.id || SYNTHETIC.test(m.id)) continue;
    const hasText = !!(m.text ?? "").trim();
    const hasButtons = (m.buttons?.length ?? 0) > 0;
    if (!hasText && !hasButtons) continue; // 含正文为空的 browser-task: 条目
    return m.id;
  }
  return undefined;
}

export interface LiveMachineState { latest?: string; generating: boolean }

export const isLiveUnread = (st: LiveMachineState | undefined, seenId: string | undefined) =>
  !!st && !st.generating && !!st.latest && st.latest !== seenId;

/** 会话列表与各处角标共用的透传上下文。 */
export interface LiveCtx {
  /** 透传机器 id */
  pass: Set<string>;
  /** 当前判为未读的透传机器 */
  unread: Set<string>;
  /** 每台透传机器在会话列表里的「代表行」：最近活动的未关闭会话。圆点只挂在这一行上。 */
  anchor: Map<string, string>;
}

export function anchorRows(rows: readonly ThreadRow[], pass: Set<string>): Map<string, string> {
  const best = new Map<string, ThreadRow>();
  for (const r of rows) {
    if (!pass.has(r.machine_id) || r.deleted || r.archived) continue;
    const b = best.get(r.machine_id);
    if (!b || r.last_ts > b.last_ts) best.set(r.machine_id, r);
  }
  return new Map([...best].map(([k, r]) => [k, r.thread_id]));
}

export function buildLiveCtx(rows: readonly ThreadRow[], pass: Set<string>, state: Record<string, LiveMachineState>, seen: Record<string, string>): LiveCtx {
  const unread = new Set<string>();
  for (const mid of pass) if (isLiveUnread(state[mid], seen[mid])) unread.add(mid);
  return { pass, unread, anchor: anchorRows(rows, pass) };
}
