import { byMachine, deriveUiState, group, isUnread, matches, passFilter, pickThread, sectionOf, uiStateOf, unreadCount } from "./sessions";
import { row } from "@/test/data";

describe("sessions", () => {
  it("sectionOf 按注意力分区：deleted > closed > pinned > 需要你（含异常）> 工作中 > 空闲", () => {
    expect(sectionOf(row({ thread_id: "a", deleted: true, ui_state: "needs_you" }))).toBe("deleted");
    expect(sectionOf(row({ thread_id: "a", archived: true, ui_state: "working" }))).toBe("closed");
    expect(sectionOf(row({ thread_id: "a", pinned: true, ui_state: "needs_you" }))).toBe("pinned");
    expect(sectionOf(row({ thread_id: "a", ui_state: "needs_you" }))).toBe("needs_you");
    expect(sectionOf(row({ thread_id: "a", ui_state: "error" }))).toBe("needs_you");
    expect(sectionOf(row({ thread_id: "a", ui_state: "working" }))).toBe("working");
    expect(sectionOf(row({ thread_id: "a", ui_state: "idle" }))).toBe("idle");
    // 已取消 / 已完成的会话都归空闲，不再单独成组
    expect(sectionOf(row({ thread_id: "a", status: "cancelled", bucket: "done" }))).toBe("idle");
    expect(sectionOf(row({ thread_id: "a", status: "done", bucket: "done" }))).toBe("idle");
  });
  it("ui_state 以服务端为准；缺失时按 awaiting / status 最小兜底", () => {
    expect(uiStateOf(row({ thread_id: "a", status: "running", ui_state: "idle" }))).toBe("idle");
    expect(deriveUiState({ awaiting: 1, status: "running" })).toBe("needs_you");
    expect(deriveUiState({ awaiting: 0, status: "failed" })).toBe("error");
    expect(deriveUiState({ awaiting: 0, status: "queued" })).toBe("working");
    expect(deriveUiState({ awaiting: 0, status: "done" })).toBe("idle");
    const legacy = { ...row({ thread_id: "a", awaiting: 2 }), ui_state: undefined } as unknown as Parameters<typeof uiStateOf>[0];
    expect(uiStateOf(legacy)).toBe("needs_you");
    expect(sectionOf(row({ thread_id: "a", status: "failed", awaiting: 0 }))).toBe("needs_you");
  });
  it("matches：多关键词都要命中（标题 / 预览 / 机器名 / 别名）", () => {
    const r = row({ thread_id: "tsk_1", title: "磁盘巡检", preview: { kind: "output", text: "82%" }, auto_title: undefined });
    const name = () => "主力机";
    expect(matches(r, "", name)).toBe(true);
    expect(matches(r, "磁盘 主力", name)).toBe(true);
    expect(matches(r, "磁盘 不存在", name)).toBe(false);
    expect(matches({ ...r, preview: null }, "82", name)).toBe(false);
  });
  it("passFilter / isUnread / unreadCount", () => {
    const seen = { a: 5 };
    expect(passFilter(row({ thread_id: "a", status: "queued" }), "active", seen)).toBe(true);
    expect(passFilter(row({ thread_id: "a", status: "done" }), "active", seen)).toBe(false);
    expect(passFilter(row({ thread_id: "a", awaiting: 1 }), "awaiting", seen)).toBe(true);
    expect(passFilter(row({ thread_id: "a", bucket: "failed", status: "done" }), "failed", seen)).toBe(true);
    expect(passFilter(row({ thread_id: "a", status: "failed" }), "failed", seen)).toBe(true);
    expect(passFilter(row({ thread_id: "a", status: "done", bucket: "done" }), "failed", seen)).toBe(false);
    expect(passFilter(row({ thread_id: "a", cursor: 6 }), "unread", seen)).toBe(true);
    expect(passFilter(row({ thread_id: "a" }), "all", seen)).toBe(true);
    expect(isUnread(row({ thread_id: "b", cursor: 1 }), seen)).toBe(true);
    const rows = [row({ thread_id: "a", cursor: 9 }), row({ thread_id: "b", cursor: 1, machine_id: "z" }), row({ thread_id: "c", cursor: 9, archived: true }), row({ thread_id: "d", cursor: 9, deleted: true })];
    expect(unreadCount(rows, seen)).toBe(2);
    expect(unreadCount(rows, seen, "z")).toBe(1);
  });
  it("isUnread 只计需人工看的事件：progress/meta 不涨未读", () => {
    const seen = { a: 5 };
    expect(isUnread(row({ thread_id: "a", cursor: 9, preview: { kind: "progress", text: "50%" } }), seen)).toBe(false);
    expect(isUnread(row({ thread_id: "a", cursor: 9, preview: { kind: "meta", text: "" } }), seen)).toBe(false);
    expect(isUnread(row({ thread_id: "a", cursor: 9, preview: { kind: "relay_progress", text: "" } }), seen)).toBe(false);
    expect(isUnread(row({ thread_id: "a", cursor: 9, preview: { kind: "status", text: "" } }), seen)).toBe(false);
    expect(isUnread(row({ thread_id: "a", cursor: 9, preview: { kind: "output", text: "ok" } }), seen)).toBe(true);
    expect(isUnread(row({ thread_id: "a", cursor: 9, preview: { kind: "error", text: "x" } }), seen)).toBe(true);
    expect(isUnread(row({ thread_id: "a", cursor: 9, preview: { kind: "decision", text: "?" } }), seen)).toBe(true);
    expect(isUnread(row({ thread_id: "a", cursor: 9, preview: { kind: "relay", text: "hi" } }), seen)).toBe(true);
    expect(isUnread(row({ thread_id: "a", cursor: 9, preview: { kind: "child_done", text: "" } }), seen)).toBe(true);
    // 待决策 / 失败：哪怕最新事件是 progress 也算未读
    expect(isUnread(row({ thread_id: "a", cursor: 9, awaiting: 1, preview: { kind: "progress", text: "" } }), seen)).toBe(true);
    expect(isUnread(row({ thread_id: "a", cursor: 9, status: "failed", preview: { kind: "progress", text: "" } }), seen)).toBe(true);
    // 已读过的仍不算未读
    expect(isUnread(row({ thread_id: "a", cursor: 5, preview: { kind: "output", text: "ok" } }), seen)).toBe(false);
  });
  it("group 按固定顺序：置顶 → 需要你 → 工作中 → 空闲 → 已关闭 → 已删除；byMachine 按机器顺序，未知机器排后", () => {
    const g = group([
      row({ thread_id: "a", status: "done", bucket: "done" }), row({ thread_id: "b", pinned: true }),
      row({ thread_id: "c", awaiting: 1 }), row({ thread_id: "d", status: "done", bucket: "done" }),
      row({ thread_id: "e", status: "failed" }), row({ thread_id: "f", archived: true }), row({ thread_id: "g", deleted: true }),
      row({ thread_id: "h", status: "running" }),
    ]);
    expect(g.map((x) => x.id)).toEqual(["pinned", "needs_you", "working", "idle", "closed", "deleted"]);
    expect(g[1]!.rows.map((r) => r.thread_id)).toEqual(["c", "e"]);
    expect(g[2]!.rows.map((r) => r.thread_id)).toEqual(["h"]);
    expect(g[3]!.rows.map((r) => r.thread_id)).toEqual(["a", "d"]);
    const m = byMachine([row({ thread_id: "a", machine_id: "z" }), row({ thread_id: "b", machine_id: "y" }), row({ thread_id: "c", machine_id: "q" }), row({ thread_id: "d", machine_id: "y" })], ["y", "x"]);
    expect(m.map((x) => x.mid)).toEqual(["y", "q", "z"]);
  });
  it("pickThread：待决策 > 需要你（异常）> 工作中 > 最近；跳过已关闭/删除", () => {
    const base = [row({ thread_id: "old", status: "done", last_ts: 1 }), row({ thread_id: "new", status: "done", last_ts: 9 }), row({ thread_id: "arch", status: "running", archived: true })];
    expect(pickThread(base, "hatch")!.thread_id).toBe("new");
    expect(pickThread([...base, row({ thread_id: "q", status: "queued" })], "hatch")!.thread_id).toBe("q");
    expect(pickThread([...base, row({ thread_id: "q", status: "queued" }), row({ thread_id: "r", status: "running" })], "hatch")!.thread_id).toBe("q");
    expect(pickThread([...base, row({ thread_id: "r", status: "running" }), row({ thread_id: "w", status: "done", awaiting: 1 })], "hatch")!.thread_id).toBe("w");
    expect(pickThread([...base, row({ thread_id: "err", status: "failed" })], "hatch")!.thread_id).toBe("err");
    expect(pickThread(base, "nobody")).toBeNull();
  });
});
