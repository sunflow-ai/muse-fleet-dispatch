// 透传机器（passthrough）：网页 live 消息 → 会话条目 Item[]，与 DB 会话共用同一套 ItemList / 虚拟列表渲染。
// 纯函数 + 身份缓存：内容不变的消息复用上一次的 Item 对象，ItemView 的 memo 才能生效（轮询 1–2 秒一次，不缓存会让可见行全部重渲染 Streamdown）。
import type { Item } from "./thread";
import type { ThreadTurn } from "./types";
import type { LiveMessage } from "./livePipe";
import { sendStateNote } from "./sendStates";

export type LiveItemCache = Map<string, { sig: string; items: Item[] }>;

export interface LiveItemsOpts {
  mid: string;
  /** 会话首轮；透传会话可能没有轮次，此时用占位轮次 */
  root?: ThreadTurn;
  /** 服务端 generating / 本地发送中 */
  running: boolean;
  /** 点网页按钮；必须是稳定引用（ThreadView 用 ref 转发），否则缓存的按钮会拿到旧闭包 */
  click: (label: string) => void;
  cache?: LiveItemCache;
  /** 正在点击中的按钮文案：渲染为「点击中…」（v2 点击 45s 窗口内的状态） */
  clicking?: string | null;
  /** 失败/未知消息的重试（同一 client_msg_id，服务端去重） */
  retry?: (cid: string) => void;
  /** 未知消息的重新检查（再查一次轮次状态） */
  recheck?: (cid: string) => void;
  /** 把消息放回输入框重新编辑 */
  edit?: (text: string, cid: string) => void;
  /** 丢弃本地乐观消息（只删 live-u-/live-a-，不动真实消息） */
  drop?: (cid: string) => void;
  /** 最近一次 approval_required 事件的时间戳（ms）：最新带按钮的助手消息高亮「需要你确认」 */
  approvalAt?: number;
}

const USER_PREFIX = /^(你|用户消息|我)[：:]\s*/;
const ASST_PREFIX = /^(助手|助手消息|Muse)[：:]\s*/;
/** approval 高亮的有效期：事件后 60 秒内最新带按钮的助手消息标「需要你确认」。 */
const APPROVAL_HIGHLIGHT_MS = 60_000;

export function deliveryNote(d: LiveMessage["delivery"]): string {
  return d === "failed" ? "\n\n⚠️ 网页显示「未确认送达」，这条可能没发出去"
    : d === "unconfirmed" ? "\n\n⚠️ 30 秒内没在网页上出现，可能没发出去"
    : d === "unknown" ? "\n\n⚠️ 连接中断，正在等网页确认是否送达"
    : "";
}

/**
 * 气泡下备注：v2 send_state 优先（服务端状态驱动），旧 delivery 作回退。
 * 用户消息看 send_state；助手消息看 truncated / interrupted。
 */
export function liveMessageNote(m: LiveMessage): string {
  if (m.role === "assistant") {
    if (m.interrupted) return "\n\n已打断";
    if (m.truncated) return "\n\n⚠️ 回复可能不完整（生成超时被截断）";
    return "";
  }
  if (m.send_state) {
    return sendStateNote(m.send_state, { errorCode: m.send_error, truncated: m.truncated, unknownExhausted: m.unknown_exhausted });
  }
  return deliveryNote(m.delivery);
}

/** 生成中只给「最后一条 assistant」（含 live-a- 本地占位与 prov- 临时候选）打流式标记，其余一律静态，避免 generating 翻转时整列重新解析。 */
export function streamingIndex(msgs: LiveMessage[], running: boolean): number {
  if (!running) return -1;
  for (let i = msgs.length - 1; i >= 0; i--) {
    const m = msgs[i]!;
    if (m.role === "assistant") return i;
    if (m.role === "user") return -1; // 最后一条是用户消息：回复还没出现，不标任何旧回复
  }
  return -1;
}

function mediaLines(lm: LiveMessage): string[] {
  const out: string[] = [];
  if (lm.images && lm.images.length > 0) out.push(`🖼 图片 ×${lm.images.length}（在实时视口查看）`);
  for (const f of lm.files || []) {
    const nm = typeof f === "string" ? f : ((f as { name?: string; url?: string })?.name || (f as { url?: string })?.url || "文件");
    out.push(`📎 ${nm}`);
  }
  return out;
}

export function liveToItems(msgs: LiveMessage[], o: LiveItemsOpts): Item[] {
  const turn = o.root || ({ id: "live", machine_id: o.mid } as unknown as ThreadTurn);
  const sIdx = streamingIndex(msgs, o.running);
  // approval 高亮目标：最新一条带按钮的助手消息（按钮经历史轮询到达，高亮让用户立刻看到）
  const approvalFresh = !!o.approvalAt && Date.now() - o.approvalAt < APPROVAL_HIGHLIGHT_MS;
  let approvalIdx = -1;
  if (approvalFresh) {
    for (let i = msgs.length - 1; i >= 0; i--) {
      const m = msgs[i]!;
      if (m.role === "assistant" && (m.buttons?.length ?? 0) > 0) { approvalIdx = i; break; }
    }
  }
  const res: Item[] = [];
  const seen = new Set<string>();
  for (let idx = 0; idx < msgs.length; idx++) {
    const lm = msgs[idx]!;
    if (lm.role !== "user" && lm.role !== "assistant") continue;
    const streaming = idx === sIdx;
    const sig = [lm.role, lm.text, lm.delivery ?? "", lm.send_state ?? "", lm.send_error ?? "", lm.truncated ? 1 : 0, lm.interrupted ? 1 : 0, lm.provisional ? 1 : 0, lm.unknown_exhausted ? 1 : 0, streaming ? 1 : 0, (lm.buttons || []).join("\u0001"), (lm.images || []).length, JSON.stringify(lm.files || []), lm.timestamp ?? "", o.mid, lm.buttons?.length ? (o.clicking ?? "") : "", idx === approvalIdx ? (o.approvalAt ?? 0) : 0].join("\u0000");
    seen.add(lm.id);
    const hit = o.cache?.get(lm.id);
    if (hit && hit.sig === sig) { res.push(...hit.items); continue; }
    const out: Item[] = [];
    const at = lm.timestamp || "";
    if (lm.role === "user") {
      // 状态备注不缀进正文：正文保持干净，备注走 Item.note，由 MeBubble 画在气泡下方
      // （2026-11-17 用户反馈：缀进正文的「发送中…」显示在消息后面，不是消息条下面）。
      const text = (lm.text || "").replace(USER_PREFIX, "");
      const note = liveMessageNote(lm).replace(/^\n+/, "");
      out.push({ k: lm.id, t: "me", text, at, turn, eventId: null, receipt: null, note: note || undefined, noteSpin: lm.send_state === "sending" });
      // 失败 / 未知：重试按钮条目（同一 client_msg_id，服务端去重；unknown 另有「重新检查」）
      if ((lm.send_state === "failed" || lm.send_state === "unknown") && o.retry) {
        const cid = lm.client_msg_id || lm.id;
        const rawText = (lm.text || "").replace(USER_PREFIX, "");
        const actions: { label: string; onClick: () => void }[] = [
          { label: "重试", onClick: () => o.retry!(cid) },
        ];
        if (lm.send_state === "unknown" && o.recheck) actions.push({ label: "重新检查", onClick: () => o.recheck!(cid) });
        if (o.edit) actions.push({ label: "放回输入框", onClick: () => o.edit!(rawText, cid) });
        if (o.drop) actions.push({ label: "丢弃", onClick: () => o.drop!(cid) });
        out.push({
          k: `retry-${lm.id}`, t: "blocks", mid: o.mid, text: "", at, turn,
          blocks: [{ type: "actions", actions }],
        } as Item);
      }
    } else {
      const clean = (lm.text || "").replace(ASST_PREFIX, "") + liveMessageNote(lm);
      const media = mediaLines(lm);
      const text = media.length ? [clean, media.join("\n")].filter((x) => x.trim()).join("\n\n") : clean;
      if (text.trim().length > 0 || streaming) {
        out.push({ k: lm.id, t: "agent", mid: o.mid, text, at, live: streaming, turn });
      }
      if (lm.buttons && lm.buttons.length > 0) {
        const click = o.click;
        const clicking = o.clicking;
        const btnText = lm.buttons.join(", ");
        out.push({
          k: `btns-${lm.id}`, t: "blocks", mid: o.mid, text: idx === approvalIdx ? `⚠️ 需要你确认\n\n${btnText}` : btnText, at, turn,
          blocks: [{ type: "actions", actions: lm.buttons.map((b) => ({ label: clicking && b === clicking ? "点击中…" : b, onClick: () => click(b) })) }],
        } as Item);
      }
    }
    o.cache?.set(lm.id, { sig, items: out });
    res.push(...out);
  }
  if (o.cache) for (const k of [...o.cache.keys()]) if (!seen.has(k)) o.cache.delete(k);
  return res;
}
