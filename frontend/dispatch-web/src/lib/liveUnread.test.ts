import { beforeEach, describe, expect, it } from "vitest";
import type { ThreadRow } from "./types";
import type { LiveMessage } from "./livePipe";
import { anchorRows, buildLiveCtx, isLiveUnread, latestRealAssistantId } from "./liveUnread";
import { isUnread, unreadCount } from "./sessions";
import { useLive } from "@/store/live";

const a = (id: string, text = "x", buttons: string[] = []): LiveMessage => ({ id, role: "assistant", text, buttons });
const u = (id: string): LiveMessage => ({ id, role: "user", text: "你：hi" });
const row = (thread_id: string, machine_id: string, last_ts: number, extra: Partial<ThreadRow> = {}): ThreadRow => ({
  thread_id, machine_id, title: thread_id, pinned: false, archived: false, deleted: false, bucket: "done", status: "done", ui_state: "idle", reason: "",
  turns: 1, children: 0, awaiting: 0, last_activity: "", last_ts, cursor: 5, preview: { kind: "output", text: "" }, ...extra,
} as ThreadRow);

describe("latestRealAssistantId", () => {
  it("跳过合成 id、空正文 browser-task 与用户消息", () => {
    expect(latestRealAssistantId([a("assistant-msg-1"), a("browser-task:t1", ""), u("u1"), a("s-c1"), a("a-h"), a("live-streaming")])).toBe("assistant-msg-1");
  });
  it("只有按钮的 assistant 也算", () => {
    expect(latestRealAssistantId([a("assistant-msg-1"), a("assistant-msg-2", "", ["选 A"])])).toBe("assistant-msg-2");
  });
  it("没有真实 assistant 返回 undefined", () => {
    expect(latestRealAssistantId([u("u1"), a("s-c1")])).toBeUndefined();
  });
});

describe("isLiveUnread", () => {
  it("生成中不判未读，id 变了且空闲才未读", () => {
    expect(isLiveUnread({ latest: "m2", generating: true }, "m1")).toBe(false);
    expect(isLiveUnread({ latest: "m2", generating: false }, "m1")).toBe(true);
    expect(isLiveUnread({ latest: "m1", generating: false }, "m1")).toBe(false);
    expect(isLiveUnread({ generating: false }, "m1")).toBe(false);
  });
});

describe("会话行与计数", () => {
  const pass = new Set(["agent-alpha"]);
  const rows = [row("t-old", "agent-alpha", 1), row("t-new", "agent-alpha", 9), row("t-x", "other", 3)];
  it("代表行是最近活动的未关闭会话", () => {
    expect(anchorRows([...rows, row("t-arch", "agent-alpha", 99, { archived: true })], pass).get("agent-alpha")).toBe("t-new");
  });
  it("透传机器只在代表行亮圆点，旧 turn 游标不再算", () => {
    const lu = buildLiveCtx(rows, pass, { "agent-alpha": { latest: "m2", generating: false } }, { "agent-alpha": "m1" });
    expect(isUnread(rows[0]!, {}, lu)).toBe(false);
    expect(isUnread(rows[1]!, {}, lu)).toBe(true);
    expect(isUnread(rows[2]!, {}, lu)).toBe(true); // 非透传机器沿用旧逻辑（游标 5 > 0）
    expect(unreadCount(rows, { "t-x": 5 }, undefined, lu)).toBe(1);
    expect(unreadCount(rows, {}, "agent-alpha", lu)).toBe(1);
  });
  it("透传机器没有会话行时也计一个未读", () => {
    const lu = buildLiveCtx([], new Set(["agent-gamma"]), { "agent-gamma": { latest: "m2", generating: false } }, { "agent-gamma": "m1" });
    expect(unreadCount([], {}, undefined, lu)).toBe(1);
    expect(unreadCount([], {}, "agent-alpha", lu)).toBe(0);
  });
});

describe("useLive store", () => {
  beforeEach(() => { localStorage.clear(); useLive.setState({ state: {}, version: {}, seen: {} }); });
  it("首次见到机器以当前最新为基线，之后 id 变了即未读，看了记已读", () => {
    const s = useLive.getState();
    s.apply("agent-zeta", { msgs: [a("m1")], changed: true, generating: false, version: "v1" });
    expect(useLive.getState().seen["agent-zeta"]).toBe("m1");
    s.apply("agent-zeta", { msgs: [a("m1"), u("u2"), a("m2")], changed: true, generating: false, version: "v2" });
    expect(isLiveUnread(useLive.getState().state["agent-zeta"], useLive.getState().seen["agent-zeta"])).toBe(true);
    useLive.getState().markSeen("agent-zeta");
    expect(useLive.getState().seen["agent-zeta"]).toBe("m2");
    expect(JSON.parse(localStorage.getItem("dispatch-live-seen") ?? "{}")["agent-zeta"]).toBe("m2");
  });
  it("0 条消息不清最新与已读；changed=false 只更新 generating", () => {
    const s = useLive.getState();
    s.apply("agent-gamma", { msgs: [a("m1")], changed: true, generating: false });
    s.apply("agent-gamma", { msgs: [], changed: true, generating: false });
    expect(useLive.getState().state["agent-gamma"]?.latest).toBe("m1");
    expect(useLive.getState().seen["agent-gamma"]).toBe("m1");
    s.apply("agent-gamma", { msgs: [], changed: false, generating: true });
    expect(useLive.getState().state["agent-gamma"]).toEqual({ latest: "m1", generating: true });
  });
  it("生成中不记已读", () => {
    const s = useLive.getState();
    s.apply("agent-alpha", { msgs: [a("m1")], changed: true, generating: false });
    s.apply("agent-alpha", { msgs: [a("m1"), a("m2")], changed: true, generating: true });
    useLive.getState().markSeen("agent-alpha");
    expect(useLive.getState().seen["agent-alpha"]).toBe("m1");
  });
});
