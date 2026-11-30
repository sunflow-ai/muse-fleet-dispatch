// v2 发送状态机（冻结接口，见 v2-design.md §2.7.1 / §2.3.5）：
//   sending → sent → generating → done | failed | unknown（+ interrupted）。
// 规则：只有 daemon 的 `sent` 事件（DOM 送达回执）才能把消息标为 sent；
// 流在无 terminal 事件时结束一律是 unknown，绝不按完成呈现。
// 纯函数 + 冻结文案，ThreadView / liveItems 共用，单元测试覆盖每条转移。
export type SendState = "sending" | "sent" | "generating" | "done" | "failed" | "interrupted" | "unknown";

/** 终结态：done / failed / interrupted（terminal 事件集合，§2.3.5）。 */
export const TERMINAL_SEND_STATES: ReadonlySet<SendState> = new Set(["done", "failed", "interrupted"]);
export const isTerminalSendState = (s: SendState): boolean => TERMINAL_SEND_STATES.has(s);

/** daemon error 事件的 code 枚举（冻结 §2.3.5）。 */
export type SendErrorCode =
  | "not_delivered" | "turn_vanished" | "queue_timeout" | "cold_start_timeout"
  | "cold_start_failed"
  | "browser_closed" | "sample_failed" | "locked_423" | "daemon_restart" | "log_write_failed";

/** error.code → 人话（冻结文案 §2.7.1）。 */
export const SEND_ERROR_REASONS: Record<string, string> = {
  not_delivered: "消息没发到网页上",
  turn_vanished: "消息发出后从页面消失了",
  queue_timeout: "对方忙，排队超时",
  cold_start_timeout: "浏览器启动超时",
  cold_start_failed: "浏览器启动失败",
  browser_closed: "浏览器页面已关闭",
  sample_failed: "读取回复失败",
  locked_423: "对方被安全挑战锁住",
  daemon_restart: "服务重启过，回复丢失了",
  log_write_failed: "服务端写日志失败",
};

export function sendErrorReason(code?: string | null): string {
  if (!code) return "未知错误";
  return SEND_ERROR_REASONS[code] ?? code;
}

/** trace_id：tr_ + 16 位小写 hex（冻结格式 §2.6.1）。面板每发送生成一个。 */
export function makeTraceId(): string {
  const hex = "0123456789abcdef";
  let out = "";
  try {
    const b = new Uint8Array(8);
    globalThis.crypto?.getRandomValues(b);
    for (const x of b) out += hex[(x >> 4) & 0xf]! + hex[x & 0xf]!;
  } catch {
    for (let i = 0; i < 16; i++) out += hex[Math.floor(Math.random() * 16)]!;
  }
  return "tr_" + out;
}

export type SendEvent =
  | { kind: "sent" }
  | { kind: "delta" }
  | { kind: "done"; truncated?: boolean }
  | { kind: "error"; code?: string }
  | { kind: "interrupted" }
  /** 流在无 terminal 事件时结束（裸 EOF / gateway_error / 读错误 / 看门狗） */
  | { kind: "break" }
  /** 恢复流程的结论（turn-state / 历史轮询） */
  | { kind: "resolved-sent" }
  | { kind: "resolved-done" }
  | { kind: "resolved-failed"; code?: string }
  | { kind: "resolved-interrupted" }
  | { kind: "retry" };

/**
 * 纯转移函数。注意两条硬规则：
 * 1) done/failed/interrupted 是终结态，除 retry（failed → sending）外不再转移；
 * 2) break（无 terminal 事件的流结束）永远进 unknown，绝不进 done。
 */
export function reduceSendState(state: SendState, ev: SendEvent): SendState {
  switch (ev.kind) {
    case "retry":
      return state === "failed" || state === "unknown" ? "sending" : state;
    case "resolved-sent":
      return state === "unknown" ? "sent" : state;
    case "resolved-done":
      return state === "unknown" ? "done" : state;
    case "resolved-failed":
      return state === "unknown" ? "failed" : state;
    case "resolved-interrupted":
      return state === "unknown" ? "interrupted" : state;
    default:
      break;
  }
  if (isTerminalSendState(state)) return state;
  switch (ev.kind) {
    case "sent":
      return state === "sending" || state === "unknown" ? "sent" : state;
    case "delta":
      // 收到回复增量 = 消息已送达且正在生成（sent 事件丢了也能自愈）
      return "generating";
    case "done":
      return "done";
    case "error":
      return "failed";
    case "interrupted":
      return "interrupted";
    case "break":
      return "unknown";
    default:
      return state;
  }
}

export interface SendNoteOpts {
  errorCode?: string | null;
  truncated?: boolean;
  /** unknown 已自动查过 3 次仍未确认（此时出现「重新检查」+「重试」按钮） */
  unknownExhausted?: boolean;
}

/** 状态对应的气泡下备注（冻结文案 §2.7.1；sent/generating/done 无备注）。 */
export function sendStateNote(state: SendState, o?: SendNoteOpts): string {
  switch (state) {
    case "sending":
      return "\n\n发送中…";
    case "failed":
      return "\n\n⚠️ 发送失败：" + sendErrorReason(o?.errorCode);
    case "interrupted":
      return "\n\n已打断";
    case "unknown":
      return o?.unknownExhausted
        ? "\n\n⚠️ 连接中断，没能确认是否送达"
        : "\n\n⚠️ 连接中断，正在确认是否送达…";
    case "done":
      return o?.truncated ? "\n\n⚠️ 回复可能不完整（生成超时被截断）" : "";
    default:
      return "";
  }
}
