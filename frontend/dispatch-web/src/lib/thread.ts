// 会话 → 视图条目（纯函数）：各轮次按时间排；委托 / Hark 中继子会话嵌在父轮次的 child 事件位置；
// 连续 relay 分片合并成一张 Hark 回复卡；连续附件合并成多图网格；决策卡带已答/过期态；未知事件类型安全降级。
import type { DecisionState, DEvent, FileMeta, Thread, ThreadTurn } from "./types";
import { safeJson, str } from "./util";
import { ts } from "./time";

export interface Opt { id: string; label: string; detail?: string }
export interface DecisionPayload {
  qid: string; question: string; options: Opt[]; allow_text: boolean; expires_at: string | null; from: string;
  style: string; fields: { label: string; value: string }[];
}
export interface CardBlock { type: string; [k: string]: unknown }
export type Tone = "ok" | "bad" | "warn" | "run" | "muted";
export interface Receipt { tone: "q" | "r" | "d" | "f" | "c" | "s"; text: string }

export type Item =
  | { k: string; t: "turn"; turn: ThreadTurn; task?: ThreadTurn; n: number }
  | { k: string; t: "me"; text: string; at: string; turn: ThreadTurn; task?: ThreadTurn; eventId: number | null; receipt: Receipt | null; note?: string; noteSpin?: boolean }
  | { k: string; t: "agent"; mid: string; text: string; at: string; live: boolean; turn: ThreadTurn; task?: ThreadTurn }
  | { k: string; t: "relay"; text: string; at: string; turn: ThreadTurn; task?: ThreadTurn }
  | { k: string; t: "blocks"; mid: string; text: string; blocks: CardBlock[]; at: string; turn: ThreadTurn; task?: ThreadTurn }
  | { k: string; t: "files"; mid: string; files: FileMeta[]; at: string; turn: ThreadTurn; task?: ThreadTurn }
  | { k: string; t: "decision"; turn: ThreadTurn; task?: ThreadTurn; d: DecisionPayload; state: DecisionState | null; at: string; seq: number; reason: string | null }
  | { k: string; t: "child"; turn: ThreadTurn | null; task?: ThreadTurn | null; childId: string; machine: string; title: string; relay: boolean; session: string | null; items: Item[] }
  | { k: string; t: "event"; tone: Tone; text: string; at: string; childId?: string }
  | { k: string; t: "error"; text: string; at: string }
  | { k: string; t: "result"; tone: "ok" | "bad"; title: string; text: string }
  | { k: string; t: "queued"; mid: string; turn: ThreadTurn; task?: ThreadTurn }
  | { k: string; t: "typing"; mid: string; turn: ThreadTurn; task?: ThreadTurn }
  | { k: string; t: "handoff"; mid: string; turn: ThreadTurn; task?: ThreadTurn }
  | { k: string; t: "cancelreq" };

export function parseDecision(e: Pick<DEvent, "text" | "seq">): DecisionPayload | null {
  const d = safeJson<Record<string, unknown>>(e.text);
  if (!d || !str(d.question) || !Array.isArray(d.options)) return null;
  const options = (d.options as unknown[]).slice(0, 6).map((o) => {
    const x = (o ?? {}) as Record<string, unknown>;
    const id = str(x.id) || str(x.label);
    return { id, label: str(x.label) || id, ...(str(x.detail) ? { detail: str(x.detail) } : {}) };
  }).filter((o) => o.id);
  if (!options.length && !d.allow_text) return null;
  const fields = Array.isArray(d.fields) ? (d.fields as Record<string, unknown>[]).map((f) => ({ label: str(f?.label), value: str(f?.value) })) : [];
  return {
    qid: str(d.qid) || "q" + e.seq, question: str(d.question), options, allow_text: !!d.allow_text,
    expires_at: str(d.expires_at) || null, from: str(d.from), style: str(d.style), fields,
  };
}

/** 首轮 prompt 去掉排队期间追加的「【补充消息 HH:MM】」（它们另有 user 事件显示）。 */
export const stripAppended = (p: string) => p.split(/\n\n【补充消息 \d{1,2}:\d{2}】\n/)[0] as string;

export function receiptOf(t: Pick<ThreadTurn, "status" | "awaiting" | "rt_cursor" | "handoff" | "queue_ack">, eventId: number | null): Receipt {
  switch (t.status) {
    case "queued": return { tone: "q", text: "已送达" };
    case "running":
      if (eventId != null && t.rt_cursor != null && t.rt_cursor < eventId) return { tone: "s", text: "已送达" };
      return { tone: "r", text: t.awaiting ? "等待决策" : "已读" };
    case "done": return { tone: "d", text: "已完成" };
    case "failed": return { tone: "f", text: "失败" };
    default: return { tone: "c", text: "已取消" };
  }
}

export function statusTone(text: string): Tone {
  if (/fail|失败|error|超时/i.test(text)) return "bad";
  if (/done|完成|结束/.test(text)) return "ok";
  return "run";
}

export function threadTurns(th: Thread | { turns?: ThreadTurn[]; tasks?: ThreadTurn[] }): ThreadTurn[] {
  return (th as any)?.turns ?? (th as any)?.tasks ?? [];
}

export function filesOf(th: Thread): Map<string, FileMeta> {
  const m = new Map<string, FileMeta>();
  for (const t of threadTurns(th)) for (const e of t.events) if (e.kind === "file") {
    const f = safeJson<FileMeta>(e.text);
    if (f?.id) m.set(f.id, f);
  }
  return m;
}

function turnItems(th: Thread, t: ThreadTurn, ctx: { last: boolean; seen: Set<string> }): Item[] {
  const items: Item[] = [];
  const mid = t.machine_id;
  const evs = t.events;
  // 流式光标只挂在「这一轮最后一个事件就是回复」时（后面还有卡片/决策就不闪）
  const lastOut = evs.length && (evs[evs.length - 1] as DEvent).kind === "output" ? evs.length - 1 : -1;
  let relayBuf: { seq: number; text: string; at: string } | null = null;
  let fileBuf: { seq: number; files: FileMeta[]; at: string } | null = null;
  const flush = () => {
    if (relayBuf) items.push({ k: `rl-${t.id}-${relayBuf.seq}`, t: "relay", text: relayBuf.text, at: relayBuf.at, turn: t });
    if (fileBuf) items.push({ k: `fl-${t.id}-${fileBuf.seq}`, t: "files", mid, files: fileBuf.files, at: fileBuf.at, turn: t });
    relayBuf = null;
    fileBuf = null;
  };
  // 兜底合成：仅针对无父轮次的旧 task 数据，当 prompt 尚未被 user 事件包含时才合成首个 me 气泡。
  // 若 events 表已包含同文 user 事件（现代由 start_thread/_new_turn 自动持久化至 events），
  // 则跳过合成，由 events 表作为唯一渲染事实源，杜绝双气泡重复渲染。
  if (t.kind !== "turn" && !t.parent_id) {
    const text = stripAppended(t.prompt || t.title);
    if (text && !evs.some((e) => e.kind === "user" && (e.text === text || e.text.trim() === text.trim()))) {
      items.push({ k: `me-${t.id}`, t: "me", text, at: t.created_at, turn: t, eventId: null, receipt: null });
    }
  }
  evs.forEach((e, i) => {
    if (e.kind === "relay") {
      if (fileBuf) flush();
      if (relayBuf) relayBuf.text += e.text;
      else relayBuf = { seq: e.seq, text: e.text, at: e.created_at };
      return;
    }
    if (e.kind === "file") {
      const f = safeJson<FileMeta>(e.text);
      if (f?.id) {
        if (relayBuf) flush();
        if (fileBuf) fileBuf.files.push(f);
        else fileBuf = { seq: e.seq, files: [f], at: e.created_at };
        return;
      }
    }
    flush();
    const k = `${e.kind}-${t.id}-${e.seq}`;
    switch (e.kind) {
      case "output":
      case "assistant": {
        const lastItem = items[items.length - 1];
        if (lastItem && lastItem.t === "agent" && (lastItem.text === e.text || lastItem.text.trim() === e.text.trim())) {
          return;
        }
        items.push({ k, t: "agent", mid, text: e.text, at: e.created_at, live: t.status === "running" && i === lastOut, turn: t });
        return;
      }
      case "user":
        items.push({ k, t: "me", text: e.text, at: e.created_at, turn: t, eventId: e.id, receipt: null });
        return;
      case "blocks": {
        const j = safeJson<{ text?: string; blocks?: CardBlock[] }>(e.text);
        const blocks = Array.isArray(j?.blocks) ? (j.blocks as unknown[]).filter((b): b is CardBlock => !!b && typeof b === "object") : [];
        if (!j) items.push({ k, t: "agent", mid, text: e.text, at: e.created_at, live: false, turn: t });
        else items.push({ k, t: "blocks", mid, text: str(j.text), blocks, at: e.created_at, turn: t });
        return;
      }
      case "decision": {
        const d = parseDecision(e);
        if (d) items.push({ k, t: "decision", turn: t, d, state: t.decisions?.[d.qid] ?? null, at: e.created_at, seq: e.seq, reason: closedReason(t, d.qid) });
        else items.push({ k, t: "event", tone: "muted", text: e.text, at: e.created_at });
        return;
      }
      case "decision_answer": case "decision_closed": case "meta":
        return;
      case "decision_expired":
        items.push({ k, t: "event", tone: "muted", text: "决策已过期", at: e.created_at });
        return;
      case "child": {
        const j = safeJson<Record<string, unknown>>(e.text) ?? {};
        const cid = str(j.child_id);
        const ct = threadTurns(th).find((x) => x.id === cid) ?? null;
        ctx.seen.add(cid);
        items.push(childItem(th, cid, ct, j, ctx));
        return;
      }
      case "child_done": {
        const j = safeJson<Record<string, unknown>>(e.text) ?? {};
        const ok = str(j.status) === "done";
        items.push({ k, t: "event", tone: ok ? "ok" : "bad", childId: str(j.child_id) || undefined, at: e.created_at,
          text: `子会话${ok ? "完成" : "结束（" + (str(j.status) || "未知") + "）"}${str(j.summary) ? "：" + str(j.summary) : ""}` });
        return;
      }
      case "relay_progress": {
        const last = items[items.length - 1];
        if (last && last.t === "event" && last.text.includes("Hark 正在阅读上下文")) {
          last.text = "Hark · " + e.text;
          last.at = e.created_at;
        } else {
          items.push({ k, t: "event", tone: "run", text: "Hark · " + e.text, at: e.created_at });
        }
        return;
      }
      case "progress": {
        const last = items[items.length - 1];
        if (last && last.t === "event" && last.tone === "run" && (last.text.startsWith("⚡") || e.text.startsWith("⚡") || last.text.startsWith("Hark ·") || e.text.startsWith("Hark ·"))) {
          last.text = e.text;
          last.at = e.created_at;
        } else {
          items.push({ k, t: "event", tone: "run", text: e.text, at: e.created_at });
        }
        return;
      }
      case "error":
        items.push({ k, t: "error", text: e.text, at: e.created_at });
        return;
      case "status": case "system":
        // 彻底过滤调度器/交接官僚废话气泡（认领、接手、转交、租约过期、让回、等待执行、回队列、接线员、声明等）
        if (/认领|接手|转交|租约过期|让回|等待执行|回队列|接线员|声明 ≤|正在加载运行时与环境|未接手|直接转交|执行结束/i.test(e.text)) return;
        items.push({ k, t: "event", tone: e.kind === "status" ? statusTone(e.text) : "muted", text: e.text, at: e.created_at });
        return;
      default:
        // 未知类型：安全降级成一行原文（React 自动转义）
        items.push({ k, t: "event", tone: "muted", text: `[${e.kind}] ${e.text}`, at: e.created_at });
    }
  });
  flush();
  // 没有 child 事件引用到的真正子会话（仅外部委托 child 或 Hark 中继 relay）挂在父轮次末尾
  for (const c of threadTurns(th)) if (c.parent_id === t.id && !ctx.seen.has(c.id) && (c.kind === "child" || c.kind === "relay")) {
    ctx.seen.add(c.id);
    items.push(childItem(th, c.id, c, { machine_id: c.machine_id, title: c.title, relay: c.kind === "relay" ? "hark" : "", session: c.relay?.session }, ctx));
  }
  const nested = !!t.parent_id && (t.kind === "child" || t.kind === "relay");
  let lastMeIdx = -1;
  for (let j = items.length - 1; j >= 0; j--) {
    if (items[j]?.t === "me") {
      lastMeIdx = j;
      break;
    }
  }
  const hasCurrentOutput = lastMeIdx >= 0
    ? items.slice(lastMeIdx + 1).some((it) => it.t === "agent" || it.t === "blocks" || it.t === "files" || it.t === "relay")
    : items.some((it) => it.t === "agent" || it.t === "blocks" || it.t === "files" || it.t === "relay");

  if (t.cancel_requested && t.status === "running") items.push({ k: `cx-${t.id}`, t: "cancelreq" });
  if (t.status === "queued" && !hasCurrentOutput) {
    items.push({ k: `ty-${t.id}`, t: "typing", mid, turn: t });
  }
  if (t.status === "running" && ctx.last && !nested && !t.awaiting && !hasCurrentOutput) {
    items.push({ k: `ty-${t.id}`, t: "typing", mid, turn: t });
  }
  if (t.status === "failed" && t.result_summary) items.push({ k: `res-${t.id}`, t: "result", tone: "bad", title: "失败总结", text: t.result_summary });
  if (t.error) items.push({ k: `err-${t.id}`, t: "result", tone: "bad", title: "错误", text: t.error });
  // 回执只挂在这一轮最后一条「我」的消息上
  for (let j = items.length - 1; j >= 0; j--) {
    const it = items[j] as Item;
    if (it.t === "me") { items[j] = { ...it, receipt: receiptOf(t, it.eventId) }; break; }
  }
  return items;
}

function childItem(th: Thread, cid: string, ct: ThreadTurn | null, j: Record<string, unknown>, ctx: { last: boolean; seen: Set<string> }): Item {
  return {
    k: `ch-${cid}`, t: "child", turn: ct, childId: cid, machine: str(j.machine_id) || ct?.machine_id || "", title: str(j.title) || ct?.title || cid,
    relay: !!j.relay || ct?.kind === "relay", session: str(j.session) || ct?.relay?.session || null,
    items: ct ? turnItems(th, ct, { last: false, seen: ctx.seen }) : [],
  };
}

export function buildItems(th: Thread): Item[] {
  const turns = threadTurns(th);
  const main = turns.filter((t) => !t.parent_id || (t.kind !== "child" && t.kind !== "relay"));
  const seen = new Set<string>();
  const out: Item[] = [];
  main.forEach((t, i) => {
    if (i > 0) out.push({ k: `turn-${t.id}`, t: "turn", turn: t, n: i + 1 });
    out.push(...turnItems(th, t, { last: i === main.length - 1, seen }));
  });
  return out;
}

/** decision_closed 事件里写的关闭原因（例如「本轮已取消」）。 */
export function closedReason(t: Pick<ThreadTurn, "events">, qid: string): string | null {
  for (let i = t.events.length - 1; i >= 0; i--) {
    const e = t.events[i] as DEvent;
    if (e.kind !== "decision_closed") continue;
    const j = safeJson<Record<string, unknown>>(e.text);
    if (j && str(j.qid) === qid) return str(j.reason) || null;
  }
  return null;
}

export type DecStatus = "open" | "answered" | "expired" | "closed";
/** 决策卡此刻的状态（decfix 同口径）：服务端状态优先；未答但过了截止时间 → 过期；轮次被取消 → 关闭。
 *  失败的轮次不关闭未过期的决策（服务端 decfix：用户之后作答会在同一会话开后续轮次）。 */
export function decisionStatus(d: Pick<DecisionPayload, "expires_at">, state: DecisionState | null, turn: Pick<ThreadTurn, "status">, reason: string | null, now = Date.now()): { status: DecStatus; reason: string | null; expires: number | null } {
  const expRaw = state?.expires_at ?? d.expires_at;
  const exp = expRaw ? ts(expRaw) : NaN;
  const expires = Number.isNaN(exp) ? null : exp;
  const s = state?.status;
  if (s === "answered") return { status: "answered", reason: null, expires };
  if (s === "closed") return { status: "closed", reason: reason || "本轮已结束", expires };
  if (s === "expired" || (expires != null && expires <= now)) return { status: "expired", reason: null, expires };
  if (turn.status === "cancelled") return { status: "closed", reason: reason || "本轮已取消", expires };
  return { status: "open", reason: null, expires };
}

/** 会话里所有此刻还能作答的决策（会话顶部置顶、总览「待决策」用）；子会话里的也算。按出现先后。 */
export function openDecisions(th: Thread, now = Date.now()): Extract<Item, { t: "decision" }>[] {
  const out: Extract<Item, { t: "decision" }>[] = [];
  for (const t of threadTurns(th)) for (const e of t.events) if (e.kind === "decision") {
    const d = parseDecision(e);
    if (!d) continue;
    const state = t.decisions?.[d.qid] ?? null;
    const reason = closedReason(t, d.qid);
    if (decisionStatus(d, state, t, reason, now).status === "open")
      out.push({ k: `pin-${t.id}-${e.seq}`, t: "decision", turn: t, d, state, at: e.created_at, seq: e.seq, reason });
  }
  return out;
}

/** 复制全部 / 导出用的纯文本。 */
export function threadText(th: Thread, name: (id: string) => string): string {
  const lines: string[] = [];
  for (const it of buildItems(th)) lines.push(...itemText(it, name));
  return lines.join("\n\n");
}
function itemText(it: Item, name: (id: string) => string): string[] {
  switch (it.t) {
    case "me": return ["**你**：" + it.text];
    case "agent": return [`**${name(it.mid)}**：` + it.text];
    case "relay": return ["**Hark**：" + it.text];
    case "blocks": return [`**${name(it.mid)}**：` + (it.text || "[卡片]")];
    case "child": return [`> 子会话 · ${it.relay ? "Hark 中继" : name(it.machine)} · ${it.title}`, ...it.items.flatMap((x) => itemText(x, name)).map((s) => "> " + s)];
    case "decision": return ["❓ " + it.d.question + (it.state?.status === "answered" ? `（已选：${it.state.label ?? it.state.text ?? ""}）` : "")];
    case "result": return [`**${it.title}**：${it.text}`];
    case "error": return ["**报错**：" + it.text];
    default: return [];
  }
}
