import { mergeThreadWindow } from "./merge";
import type { DEvent, Thread, ThreadTurn } from "./types";

const E = (id: number, seq: number, text = ""): DEvent => ({ id, turn_id: "x", seq, kind: "output", text, created_at: "z" });
const T = (id: string, at: string, events: DEvent[] = [], extra: Partial<ThreadTurn> = {}): ThreadTurn => ({
  id, machine_id: "m", title: "t", status: "done", prompt: "p", created_by: "u", created_at: at, events, decisions: {}, ...extra,
});
const at = (n: number) => `2026-01-01T00:00:${String(n).padStart(2, "0")}Z`;
const TH = (turns: ThreadTurn[], extra: Partial<Thread> = {}): Thread => ({ thread_id: "th", turns, cursor: 100, ...extra });
const ids = (t: Thread) => t.turns.map((x) => x.id);

describe("mergeThreadWindow", () => {
  it("尾窗并入：轮次并集、事件按 id 并集、游标取大", () => {
    const prev = TH([T("t8", at(8)), T("t9", at(9), [E(1, 1)]), T("t10", at(10))], { windowed: true, has_more: true });
    const next = TH([T("t9", at(9), [E(1, 1), E(2, 2)]), T("t10", at(10)), T("t11", at(11))], { windowed: true, has_more: true, cursor: 120 });
    const r = mergeThreadWindow(prev, next);
    expect(ids(r)).toEqual(["t8", "t9", "t10", "t11"]);
    expect(r.turns[1]!.events.map((e) => e.id)).toEqual([1, 2]);
    expect(r.cursor).toBe(120);
    expect(r.has_more).toBe(true);
  });

  it("before 翻页：更早轮次拼到前面，has_more 以翻页响应为准", () => {
    const prev = TH([T("t8", at(8)), T("t9", at(9))], { windowed: true, has_more: true });
    const page = TH([T("t5", at(5)), T("t6", at(6)), T("t7", at(7))], { windowed: true, has_more: false });
    const r = mergeThreadWindow(prev, page);
    expect(ids(r)).toEqual(["t5", "t6", "t7", "t8", "t9"]);
    expect(r.has_more).toBe(false);
    expect(r.oldest_turn_id).toBe("t5");
  });

  it("增量：老轮次只并新事件、新轮次整轮追加、has_more 保持不变", () => {
    const prev = TH([T("t9", at(9)), T("t10", at(10), [E(1, 1)])], { windowed: true, has_more: true });
    const d = TH([T("t10", at(10), [E(2, 2)], { _partial: true }), T("t11", at(11), [E(3, 1)])],
      { windowed: true, delta: true, cursor: 130 });
    const r = mergeThreadWindow(prev, d);
    expect(ids(r)).toEqual(["t9", "t10", "t11"]);
    expect(r.turns[1]!.events.map((e) => e.id)).toEqual([1, 2]);
    expect(r.has_more).toBe(true);
    expect(r.gap).toBeUndefined();
    expect(r.cursor).toBe(130);
  });

  it("增量引用窗口外的部分轮次 → gap", () => {
    const prev = TH([T("t9", at(9)), T("t10", at(10))], { windowed: true });
    const d = TH([T("t3", at(3), [E(9, 1)], { _partial: true })], { windowed: true, delta: true });
    expect(mergeThreadWindow(prev, d).gap).toBe(true);
  });

  it("全量响应直接替换；旧全量缓存并入尾窗后 has_more=false", () => {
    const prev = TH([T("t1", at(1))], { windowed: true });
    const full = TH([T("t1", at(1)), T("t2", at(2))]);
    expect(mergeThreadWindow(prev, full)).toBe(full);
    const legacy = TH([T("t1", at(1)), T("t2", at(2)), T("t3", at(3))]);
    const tail = TH([T("t3", at(3))], { windowed: true, has_more: true });
    expect(mergeThreadWindow(legacy, tail).has_more).toBe(false);
  });
});
