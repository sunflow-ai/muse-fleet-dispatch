import { applyDeltaToThread, applyToRows, applyToThread, bucketOf, previewText, threadOf } from "./reducer";
import type { Thread } from "./types";
import { ev, row, turn } from "@/test/data";

const th = (): Thread => ({ thread_id: "t1", cursor: 10, turns: [turn({ id: "t1", prompt: "p", events: [{ id: 10, turn_id: "t1", seq: 1, kind: "system", text: "s", created_at: "x" }] })] });

describe("applyToThread", () => {
  it("别的会话的事件不动", () => {
    const a = th();
    expect(applyToThread(a, ev({ id: "zz", thread_id: "zz" }, "output", "x")).thread).toBe(a);
  });
  it("追加事件、按 seq 排序、游标前进、合并轮次摘要；重复 seq 忽略", () => {
    const a = th();
    const e = ev({ id: "t1", status: "done" }, "output", "hi");
    const r = applyToThread(a, e);
    expect(r.thread.turns[0]!.events.map((x) => x.kind)).toEqual(["system", "output"]);
    expect(r.thread.turns[0]!.status).toBe("done");
    expect(r.thread.turns[0]!.prompt).toBe("p");
    expect(r.thread.cursor).toBe(e.id);
    expect(applyToThread(r.thread, { ...e, id: e.id + 1 }).thread).toBe(r.thread);
  });
  it("决策状态随事件变化", () => {
    let a = th();
    a = applyToThread(a, ev({ id: "t1" }, "decision", '{"qid":"q","expires_at":"e"}')).thread;
    expect(a.turns[0]!.decisions.q).toEqual({ status: "open", expires_at: "e" });
    a = applyToThread(a, ev({ id: "t1" }, "decision", '{"qid":"q"}')).thread;
    expect(a.turns[0]!.decisions.q!.status).toBe("open");
    a = applyToThread(a, ev({ id: "t1" }, "decision_answer", '{"qid":"q","option_id":"a","label":"A","follow_up_turn_id":"f"}')).thread;
    expect(a.turns[0]!.decisions.q).toMatchObject({ status: "answered", label: "A", follow_up_turn_id: "f" });
    a = applyToThread(a, ev({ id: "t1" }, "decision_answer", '{"qid":"q2"}')).thread;
    expect(a.turns[0]!.decisions.q2).toMatchObject({ status: "answered", option_id: null, label: null, text: null, follow_up_turn_id: null });
    a = applyToThread(a, ev({ id: "t1" }, "decision_expired", '{"qid":"q"}')).thread;
    expect(a.turns[0]!.decisions.q!.status).toBe("expired");
    a = applyToThread(a, ev({ id: "t1" }, "decision_closed", '{"qid":"q"}')).thread;
    expect(a.turns[0]!.decisions.q!.status).toBe("closed");
    a = applyToThread(a, ev({ id: "t1" }, "decision_answer", "非 JSON")).thread;
    expect(Object.keys(a.turns[0]!.decisions)).toEqual(["q", "q2"]);
  });
  it("本会话的新轮次：有摘要就加进来；缺 prompt 的新会话首轮要补拉；没摘要直接补拉", () => {
    const a = th();
    const t = applyToThread(a, ev({ id: "t2", thread_id: "t1", kind: "turn" }, "system", "x"));
    expect(t.thread.turns).toHaveLength(2);
    expect(t.needRefetch).toBe(false);
    const child = applyToThread(a, ev({ id: "c", thread_id: "t1", kind: "child", parent_id: "t1" }, "system", "x"));
    expect(child.needRefetch).toBe(false);
    const root = applyToThread(a, ev({ id: "t3", thread_id: "t1", kind: "task" }, "system", "x"));
    expect(root.needRefetch).toBe(true);
    const withPrompt = applyToThread(a, ev({ id: "t3", thread_id: "t1", kind: "task", prompt: "P" }, "system", "x"));
    expect(withPrompt.needRefetch).toBe(false);
    const bare = applyToThread(a, { id: 99, turn_id: "t9", seq: 1, kind: "x", text: "", created_at: "x", turn: { thread_id: "t1" } as never });
    expect(bare.thread.turns).toHaveLength(2);
    const none = applyToThread({ ...a, thread_id: "t9" }, { id: 98, turn_id: "t9", seq: 1, kind: "x", text: "", created_at: "x" });
    expect(none.needRefetch).toBe(true);
    // 已有轮次、事件不带 turn：只追加
    const plain = applyToThread(a, { id: 97, turn_id: "t1", seq: 7, kind: "output", text: "o", created_at: "x" });
    expect(plain.thread.turns[0]!.events).toHaveLength(2);
  });

  it("applyDeltaToThread: 追加流式 delta 并在最终 committed output 平滑替换", () => {
    let a = th();
    a = applyDeltaToThread(a, { turn_id: "t1", delta: "Hello ", done: false });
    expect(a.turns[0]!.events.find((e) => e.id === -1)?.text).toBe("Hello ");

    a = applyDeltaToThread(a, { turn_id: "t1", delta: "World!", done: true });
    expect(a.turns[0]!.events.find((e) => e.id === -1)?.text).toBe("Hello World!");

    const finalEv = ev({ id: "t1" }, "output", "Hello World!");
    const r = applyToThread(a, finalEv);
    expect(r.thread.turns[0]!.events.some((e) => e.id === -1)).toBe(false);
    expect(r.thread.turns[0]!.events.find((e) => e.kind === "output")?.text).toBe("Hello World!");
  });

  it("applyDeltaToThread: 应对新轮次 ID 竞态自动锚定，不丢弃首批 tokens", () => {
    const a = th();
    const res = applyDeltaToThread(a, { turn_id: "t2", thread_id: "t1", delta: "首批增量", done: false });
    expect(res.turns).toHaveLength(2);
    expect(res.turns[1]!.id).toBe("t2");
    expect(res.turns[1]!.status).toBe("running");
    expect(res.turns[1]!.events.find((e) => e.id === -1)?.text).toBe("首批增量");
  });
});

describe("会话列表", () => {
  it("bucketOf", () => {
    expect(bucketOf({ archived: true, awaiting: 0, status: "done" })).toBe("closed");
    expect(bucketOf({ archived: false, awaiting: 1, status: "done" })).toBe("awaiting");
    expect(bucketOf({ archived: false, awaiting: 0, status: "queued" })).toBe("active");
    expect(bucketOf({ archived: false, awaiting: 0, status: "failed" })).toBe("failed");
    expect(bucketOf({ archived: false, awaiting: 0, status: "done" })).toBe("done");
  });
  it("applyToRows：更新预览/状态/待决策/ui_state 并重排；未知会话或 meta 要整表刷新", () => {
    const rows = [row({ thread_id: "a", last_ts: 10 }), row({ thread_id: "b", last_ts: 5, pinned: true }), row({ thread_id: "c", last_ts: 1 })];
    const r1 = applyToRows(rows, ev({ id: "c", thread_id: "c", status: "done" }, "decision", '{"question":"q?"}', { created_at: "2030-01-01T00:00:00Z" }));
    expect(r1.refetch).toBe(false);
    expect(r1.rows.map((x) => x.thread_id)).toEqual(["b", "c", "a"]);
    expect(r1.rows[1]).toMatchObject({ awaiting: 1, status: "done", bucket: "awaiting", ui_state: "needs_you", preview: { text: "❓ q?" } });
    const r2 = applyToRows(r1.rows, ev({ id: "c", thread_id: "c" }, "decision_answer", '{"label":"A"}'));
    expect(r2.rows.find((x) => x.thread_id === "c")!.awaiting).toBe(0);
    expect(r2.rows.find((x) => x.thread_id === "c")!.ui_state).toBe("working");
    const r3 = applyToRows(r2.rows, ev({ id: "c2", thread_id: "c", parent_id: "c", status: "failed" }, "decision_expired", "{}", { created_at: "坏时间" }));
    expect(r3.rows.find((x) => x.thread_id === "c")!.status).toBe("running");
    expect(applyToRows(rows, ev({ id: "zz", thread_id: "zz" }, "output", "x")).refetch).toBe(true);
    expect(applyToRows(rows, ev({ id: "a", thread_id: "a" }, "meta", "{}")).refetch).toBe(true);
    expect(applyToRows(rows, { id: 1, turn_id: "a", seq: 1, kind: "decision_closed", text: "", created_at: "x" }).rows.find((x) => x.thread_id === "a")!.awaiting).toBe(0);
  });
  it("previewText 各类型", () => {
    expect(previewText({ kind: "decision", text: "{}" })).toBe("❓ 需要你决定");
    expect(previewText({ kind: "decision_answer", text: '{"text":"t"}' })).toBe("已答：t");
    expect(previewText({ kind: "decision_expired", text: "" })).toBe("决策已过期");
    expect(previewText({ kind: "child", text: '{"relay":"hark","title":"T"}' })).toBe("发起 Hark 中继 · T");
    expect(previewText({ kind: "child", text: '{"machine_id":"m","title":"T"}' })).toBe("委托 → m · T");
    expect(previewText({ kind: "child_done", text: '{"status":"done","summary":"s"}' })).toBe("子会话完成：s");
    expect(previewText({ kind: "child_done", text: '{"status":"failed"}' })).toBe("子会话失败");
    expect(previewText({ kind: "child_done", text: "{}" })).toBe("子会话结束");
    expect(previewText({ kind: "file", text: "{}" })).toBe("📎 附件");
    expect(previewText({ kind: "file", text: '{"name":"a.png"}' })).toBe("📎 a.png");
    expect(previewText({ kind: "blocks", text: '{"text":"t"}' })).toBe("t");
    expect(previewText({ kind: "blocks", text: '{"blocks":[{"title":"A"},{"type":"b"}]}' })).toBe("[卡片] A · b");
    expect(previewText({ kind: "blocks", text: "{}" })).toBe("[卡片] ");
    expect(previewText({ kind: "relay", text: "hi" })).toBe("Hark：hi");
    expect(previewText({ kind: "output", text: "o" })).toBe("o");
    expect(threadOf({ id: 1, turn_id: "x", seq: 1, kind: "o", text: "", created_at: "" })).toBe("x");
  });
});
