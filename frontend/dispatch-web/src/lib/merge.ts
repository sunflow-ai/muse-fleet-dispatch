// 窗口合并：把尾窗 / before 翻页 / since 增量响应并入缓存中的会话窗口。
// 纯函数；轮次按 id 并集、事件按 id 并集（新者优先）并按 seq 排序，轮次顺序按 created_at。
import type { DEvent, Thread, ThreadTurn } from "./types";

function mergeTurn(prev: ThreadTurn, next: ThreadTurn): ThreadTurn {
  const byId = new Map<number, DEvent>();
  for (const e of prev.events) byId.set(e.id, e);
  for (const e of next.events) byId.set(e.id, e);
  const events = [...byId.values()].sort((a, b) => a.seq - b.seq);
  return { ...prev, ...next, events, decisions: { ...prev.decisions, ...next.decisions } };
}

export function mergeThreadWindow(prev: Thread, next: Thread): Thread {
  if (!next.windowed) return next;
  const turns = prev.turns.slice();
  let gap = false;
  for (const nt of next.turns) {
    const i = turns.findIndex((t) => t.id === nt.id);
    if (i >= 0) {
      turns[i] = mergeTurn(turns[i] as ThreadTurn, nt);
    } else if (nt._partial) {
      // 增量引用了窗口外的老轮次：只带新事件、拼不出整轮 → 标 gap，调用方整窗重拉
      gap = true;
    } else {
      let j = turns.findIndex((t) => t.created_at > nt.created_at);
      if (j < 0) j = turns.length;
      turns.splice(j, 0, nt);
    }
  }
  return {
    ...prev,
    ...next,
    turns,
    cursor: Math.max(prev.cursor, next.cursor),
    // 增量不动翻页状态；整页（尾窗/翻页）以服务端为准；旧全量缓存视为已无更早
    has_more: next.delta ? prev.has_more : prev.windowed ? next.has_more : false,
    oldest_turn_id: next.delta ? prev.oldest_turn_id : (turns[0]?.id ?? next.oldest_turn_id ?? null),
    windowed: true,
    gap: gap || undefined,
  };
}
