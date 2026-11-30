import { describe, expect, it } from "vitest";
import {
  isTerminalSendState,
  makeTraceId,
  reduceSendState,
  sendErrorReason,
  sendStateNote,
  type SendEvent,
  type SendState,
} from "./sendStates";

describe("makeTraceId", () => {
  it("格式 tr_ + 16 位小写 hex，每次不同", () => {
    const a = makeTraceId();
    const b = makeTraceId();
    expect(a).toMatch(/^tr_[0-9a-f]{16}$/);
    expect(b).toMatch(/^tr_[0-9a-f]{16}$/);
    expect(a).not.toBe(b);
  });
});

describe("sendErrorReason（冻结文案 §2.7.1）", () => {
  it.each([
    ["not_delivered", "消息没发到网页上"],
    ["turn_vanished", "消息发出后从页面消失了"],
    ["queue_timeout", "对方忙，排队超时"],
    ["cold_start_timeout", "浏览器启动超时"],
    ["cold_start_failed", "浏览器启动失败"],
    ["browser_closed", "浏览器页面已关闭"],
    ["sample_failed", "读取回复失败"],
    ["locked_423", "对方被安全挑战锁住"],
    ["daemon_restart", "服务重启过，回复丢失了"],
  ])("%s → %s", (code, reason) => {
    expect(sendErrorReason(code)).toBe(reason);
  });
  it("未知 code 原样返回；空 code 返回未知错误", () => {
    expect(sendErrorReason("weird_code")).toBe("weird_code");
    expect(sendErrorReason(undefined)).toBe("未知错误");
    expect(sendErrorReason("")).toBe("未知错误");
  });
});

describe("reduceSendState（表驱动）", () => {
  const cases: [SendState, SendEvent, SendState][] = [
    // 正常路径：sending → sent → generating → done
    ["sending", { kind: "sent" }, "sent"],
    ["sent", { kind: "delta" }, "generating"],
    ["generating", { kind: "done" }, "done"],
    ["sending", { kind: "done" }, "done"],
    // delta 自愈：sent 事件丢了，收到回复增量也说明已送达
    ["sending", { kind: "delta" }, "generating"],
    ["unknown", { kind: "delta" }, "generating"],
    // 终结事件
    ["sending", { kind: "error", code: "not_delivered" }, "failed"],
    ["generating", { kind: "error", code: "browser_closed" }, "failed"],
    ["generating", { kind: "interrupted" }, "interrupted"],
    ["sending", { kind: "interrupted" }, "interrupted"],
    // break 永远进 unknown，绝不进 done
    ["sending", { kind: "break" }, "unknown"],
    ["sent", { kind: "break" }, "unknown"],
    ["generating", { kind: "break" }, "unknown"],
    ["unknown", { kind: "break" }, "unknown"],
    // 终结态粘住：done/failed/interrupted 不再转移（retry 除外）
    ["done", { kind: "break" }, "done"],
    ["done", { kind: "delta" }, "done"],
    ["done", { kind: "error" }, "done"],
    ["failed", { kind: "break" }, "failed"],
    ["failed", { kind: "sent" }, "failed"],
    ["interrupted", { kind: "done" }, "interrupted"],
    // 恢复流程的结论只对 unknown 生效
    ["unknown", { kind: "resolved-sent" }, "sent"],
    ["unknown", { kind: "resolved-done" }, "done"],
    ["unknown", { kind: "resolved-failed", code: "queue_timeout" }, "failed"],
    ["unknown", { kind: "resolved-interrupted" }, "interrupted"],
    ["unknown", { kind: "sent" }, "sent"],
    ["unknown", { kind: "done" }, "done"],
    ["sent", { kind: "resolved-done" }, "sent"],
    ["generating", { kind: "resolved-failed" }, "generating"],
    // 重试：只有 failed/unknown 能回到 sending
    ["failed", { kind: "retry" }, "sending"],
    ["unknown", { kind: "retry" }, "sending"],
    ["done", { kind: "retry" }, "done"],
    ["interrupted", { kind: "retry" }, "interrupted"],
    ["sending", { kind: "retry" }, "sending"],
  ];
  it.each(cases)("%s + %s → %s", (from, ev, to) => {
    expect(reduceSendState(from, ev)).toBe(to);
  });

  it("终结态集合：done / failed / interrupted", () => {
    expect(isTerminalSendState("done")).toBe(true);
    expect(isTerminalSendState("failed")).toBe(true);
    expect(isTerminalSendState("interrupted")).toBe(true);
    expect(isTerminalSendState("sending")).toBe(false);
    expect(isTerminalSendState("sent")).toBe(false);
    expect(isTerminalSendState("generating")).toBe(false);
    expect(isTerminalSendState("unknown")).toBe(false);
  });
});

describe("sendStateNote（冻结文案 §2.7.1）", () => {
  it("sending 显示发送中；sent/generating/done 无备注", () => {
    expect(sendStateNote("sending")).toBe("\n\n发送中…");
    expect(sendStateNote("sent")).toBe("");
    expect(sendStateNote("generating")).toBe("");
    expect(sendStateNote("done")).toBe("");
  });
  it("done + truncated 提示可能不完整", () => {
    expect(sendStateNote("done", { truncated: true })).toBe("\n\n⚠️ 回复可能不完整（生成超时被截断）");
  });
  it("failed 带人话原因", () => {
    expect(sendStateNote("failed", { errorCode: "not_delivered" })).toBe("\n\n⚠️ 发送失败：消息没发到网页上");
    expect(sendStateNote("failed", { errorCode: "queue_timeout" })).toBe("\n\n⚠️ 发送失败：对方忙，排队超时");
  });
  it("interrupted 显示已打断", () => {
    expect(sendStateNote("interrupted")).toBe("\n\n已打断");
  });
  it("unknown：确认中与查无结果是两句不同文案", () => {
    expect(sendStateNote("unknown")).toBe("\n\n⚠️ 连接中断，正在确认是否送达…");
    expect(sendStateNote("unknown", { unknownExhausted: true })).toBe("\n\n⚠️ 连接中断，没能确认是否送达");
  });
});
