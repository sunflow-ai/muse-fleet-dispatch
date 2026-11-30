import { buildItems, closedReason, decisionStatus, filesOf, openDecisions, parseDecision, receiptOf, statusTone, stripAppended, threadText, type Item } from "./thread";

// fixtures 是 13:1x 抓的、带真实过期时间：涉及「此刻还能不能答」的断言固定在抓取时刻
const T0 = Date.parse("2026-11-06T05:20:00Z");
import type { Thread } from "./types";
import { fx, turn } from "@/test/data";

const kinds = (items: Item[]) => items.map((i) => i.t);
const E = (id: number, kind: string, text: string, turn_id = "t1") => ({ id, seq: id, kind, text, turn_id, created_at: "2026-11-06T05:18:00Z" });

describe("buildItems（真实富会话）", () => {
  const th = fx.rich();
  const items = buildItems(th);
  it("包含所有条目类型且子会话嵌套在 child 事件位置", () => {
    const k = kinds(items);
    for (const t of ["me", "event", "agent", "blocks", "files", "child", "decision"]) expect(k).toContain(t);
    // 首轮在等你决定：不显示「正在处理」
    expect(k).not.toContain("typing");
    const kids = items.filter((i): i is Extract<Item, { t: "child" }> => i.t === "child");
    expect(kids).toHaveLength(2);
    expect(kids[0]!.relay).toBe(true);
    expect(kids[0]!.session).toBe("https://hark.com/chat/abc123");
    expect(kinds(kids[0]!.items)).toEqual(expect.arrayContaining(["relay", "decision", "event"]));
    expect(kids[1]!.machine).toBe("muse-3");
  });
  it("连续附件合并为一组；回执挂在最后一条我的消息上", () => {
    const f = items.find((i) => i.t === "files") as Extract<Item, { t: "files" }>;
    expect(f.files.length).toBe(7);
    const me = items.filter((i): i is Extract<Item, { t: "me" }> => i.t === "me");
    expect(me[0]!.receipt).toBeNull();
    // 首轮在等你决定 → 回执是「等待决策」
    expect(me[me.length - 1]!.receipt?.text).toBe("等待决策");
  });
  it("filesOf / openDecisions / threadText", () => {
    expect(filesOf(th).size).toBe(7);
    expect(openDecisions(th, T0).map((d) => d.d.question)).toEqual(expect.arrayContaining(["下一步怎么做？", "要不要我顺便看下 /var？", "muse-3 要清理 /tmp 吗？"]));
    const txt = threadText(th, (id) => id.toUpperCase());
    expect(txt).toContain("**你**：");
    expect(txt).toContain("**HATCH**：");
    expect(txt).toContain("> 子会话 · Hark 中继");
    expect(txt).toContain("**Hark**：");
    expect(txt).toContain("❓ 下一步怎么做？");
  });
});

describe("buildItems（边界）", () => {
  const T = (over: Partial<Thread["turns"][0]>, events: ReturnType<typeof E>[] = []) => turn({ id: "t1", prompt: "原始\n\n【补充消息 12:01】\n追加", events, ...over });
  it("多轮：turn 分隔、turn 不显示 prompt、排队/结果/错误/取消中", () => {
    const th: Thread = { thread_id: "t1", cursor: 9, turns: [
      T({ status: "done", result_summary: "好了", awaiting: false }, [E(1, "output", "a"), E(2, "status", "执行结束：done")]),
      turn({ id: "t2", kind: "turn", thread_id: "t1", status: "failed", error: "炸了", result_summary: "失败了", events: [E(3, "user", "续聊", "t2")] }),
      turn({ id: "t3", kind: "turn", thread_id: "t1", status: "running", cancel_requested: true, events: [E(4, "user", "再来", "t3"), E(5, "output", "流", "t3")] }),
      turn({ id: "t4", kind: "turn", thread_id: "t1", status: "queued", events: [] }),
    ] };
    const items = buildItems(th);
    // 排队中的这一轮不再出「排队卡」，直接是「正在处理」气泡（thread.ts：status queued → typing）；完成轮不再出冗余「结果」框
    expect(kinds(items)).toEqual(["me", "agent", "turn", "me", "result", "result", "turn", "me", "agent", "cancelreq", "turn", "typing"]);
    expect((items[0] as Extract<Item, { t: "me" }>).text).toBe("原始");
    expect((items[0] as Extract<Item, { t: "me" }>).receipt?.text).toBe("已完成");
    expect((items[4] as Extract<Item, { t: "result" }>).tone).toBe("bad");
    expect((items[5] as Extract<Item, { t: "result" }>).tone).toBe("bad");
    expect((items[8] as Extract<Item, { t: "agent" }>).live).toBe(true);
    expect(threadText(th, (x) => x)).not.toContain("**结果**：好了");
    expect(threadText(th, (x) => x)).toContain("**失败总结**：失败了");
  });
  it("未知 / 坏数据安全降级", () => {
    const th: Thread = { thread_id: "t1", cursor: 1, turns: [T({ status: "running", awaiting: true }, [
      E(1, "blocks", "不是 JSON"), E(2, "blocks", '{"text":"t","blocks":[null,{"type":"x"}]}'), E(3, "blocks", '{"text":"t","blocks":"no"}'),
      E(4, "decision", "坏"), E(5, "decision_answer", "{}"), E(6, "decision_expired", "{}"), E(7, "decision_closed", "{}"), E(8, "meta", "{}"),
      E(9, "child", "{}"), E(10, "child_done", '{"status":"done","summary":"s","child_id":"c"}'), E(11, "child_done", "坏"),
      E(12, "relay_progress", "p"), E(13, "progress", "p2"), E(14, "error", "e"), E(15, "system", "s"), E(16, "wat", "?"),
      E(17, "file", "坏"), E(18, "relay", "a"), E(19, "file", '{"id":"f1","name":"x.png","kind":"image","mime":"image/png","size":1,"turn_id":"t1"}'), E(20, "relay", "b"),
    ])] };
    const items = buildItems(th);
    const k = kinds(items);
    expect(k).not.toContain("typing");
    // relay_progress 先写成「Hark · p」，紧跟的 progress 事件在同一条上原地覆盖成「p2」（thread.ts 的进展折叠）
    expect(items.filter((i) => i.t === "event").map((i) => (i as { text: string }).text)).toEqual(expect.arrayContaining(["坏", "决策已过期", "子会话完成：s", "子会话结束（未知）", "p2", "s", "[wat] ?", "[file] 坏"]));
    expect(items.find((i) => i.t === "agent")).toMatchObject({ text: "不是 JSON" });
    expect((items.find((i) => i.t === "blocks") as Extract<Item, { t: "blocks" }>).blocks).toEqual([{ type: "x" }]);
    expect(items.filter((i) => i.t === "relay").map((i) => (i as { text: string }).text)).toEqual(["a", "b"]);
    expect(items.find((i) => i.t === "child")).toMatchObject({ turn: null, items: [] });
  });
  it("旧数据：没有 child 事件引用的子会话挂到父轮次末尾；无标题无 prompt 用 title", () => {
    const th: Thread = { thread_id: "p", cursor: 1, turns: [
      turn({ id: "p", prompt: undefined, title: "父", status: "done" }),
      turn({ id: "c", parent_id: "p", kind: "relay", status: "done", title: "子", relay: { target: "hark", session: "u", timeout_s: 9, via: "p" } }),
      turn({ id: "c2", parent_id: "p", kind: "child", status: "done", title: "子2", machine_id: "z" }),
    ] };
    const items = buildItems(th);
    expect((items[0] as Extract<Item, { t: "me" }>).text).toBe("父");
    expect(items.filter((i) => i.t === "child").map((i) => (i as { relay: boolean; session: string | null }).relay)).toEqual([true, false]);
    expect((items.find((i) => i.t === "child") as { session: string | null }).session).toBe("u");
  });
});

describe("parseDecision / receipt / 工具", () => {
  it("parseDecision", () => {
    expect(parseDecision({ seq: 3, text: '{"question":"q","options":[{"label":"L"},{"id":"x","detail":"d"},{}]}' })).toMatchObject({
      qid: "q3", options: [{ id: "L", label: "L" }, { id: "x", label: "x", detail: "d" }], allow_text: false, expires_at: null, fields: [] });
    expect(parseDecision({ seq: 1, text: '{"question":"q","options":[],"allow_text":true,"fields":[{"label":"a","value":1},null]}' })?.fields).toEqual([{ label: "a", value: "1" }, { label: "", value: "" }]);
    expect(parseDecision({ seq: 1, text: '{"question":"q","options":[]}' })).toBeNull();
    expect(parseDecision({ seq: 1, text: '{"options":[]}' })).toBeNull();
    expect(parseDecision({ seq: 1, text: "x" })).toBeNull();
  });
  it("receiptOf 各态", () => {
    // 信箱口径：已入信箱与已送达未读都写「已送达」，靠 tone 区分（q = 时钟/等待，s = 单勾/已送达）
    expect(receiptOf({ status: "queued" }, null)).toEqual({ tone: "q", text: "已送达" });
    expect(receiptOf({ status: "running", rt_cursor: 1 }, 5)).toEqual({ tone: "s", text: "已送达" });
    expect(receiptOf({ status: "running", rt_cursor: 9 }, 5).text).toBe("已读");
    expect(receiptOf({ status: "running", awaiting: true }, null).text).toBe("等待决策");
    expect(receiptOf({ status: "running" }, null).text).toBe("已读");
    expect(receiptOf({ status: "failed" }, null).tone).toBe("f");
    expect(receiptOf({ status: "cancelled" }, null).tone).toBe("c");
  });
  it("statusTone / stripAppended", () => {
    expect(statusTone("执行失败")).toBe("bad");
    expect(statusTone("执行结束")).toBe("ok");
    expect(statusTone("开始")).toBe("run");
    expect(stripAppended("a\n\n【补充消息 9:01】\nb")).toBe("a");
  });
  it("决策状态：已答的不算 open", () => {
    const th = fx.approval();
    expect(openDecisions(th, T0)).toHaveLength(1);
    const q = Object.keys(th.turns[0]!.decisions)[0]!;
    th.turns[0]!.decisions[q] = { status: "answered", label: "批准" };
    expect(openDecisions(th, T0)).toHaveLength(0);
    expect(threadText(th, (x) => x)).toContain("已选：批准");
    th.turns[0]!.decisions = {};
    expect(openDecisions(th, T0)).toHaveLength(1);
  });
  it("decfix 决策状态：过期 / 关闭（带原因）/ 轮次取消 / 失败仍可答", () => {
    const d = { expires_at: "2026-11-06T06:00:00Z" };
    const t = { status: "running" as const };
    const before = Date.parse("2026-11-06T05:00:00Z"), after = Date.parse("2026-11-06T07:00:00Z");
    expect(decisionStatus(d, null, t, null, before)).toMatchObject({ status: "open", expires: Date.parse(d.expires_at) });
    expect(decisionStatus(d, null, t, null, after).status).toBe("expired");
    expect(decisionStatus({ expires_at: null }, { status: "expired" }, t, null).status).toBe("expired");
    expect(decisionStatus({ expires_at: null }, { status: "answered" }, t, null).status).toBe("answered");
    expect(decisionStatus({ expires_at: null }, { status: "closed" }, t, "本轮已取消")).toMatchObject({ status: "closed", reason: "本轮已取消" });
    expect(decisionStatus({ expires_at: null }, { status: "closed" }, t, null).reason).toBe("本轮已结束");
    expect(decisionStatus({ expires_at: null }, null, { status: "cancelled" }, null)).toMatchObject({ status: "closed", reason: "本轮已取消" });
    expect(decisionStatus({ expires_at: null }, null, { status: "failed" }, null).status).toBe("open");
    expect(decisionStatus({ expires_at: "坏时间" }, null, t, null).expires).toBeNull();
    const evs = [{ id: 1, seq: 1, turn_id: "x", kind: "decision_closed", text: JSON.stringify({ qid: "q1", reason: "本轮已取消" }), created_at: "" },
      { id: 2, seq: 2, turn_id: "x", kind: "decision_closed", text: "坏", created_at: "" }, { id: 3, seq: 3, turn_id: "x", kind: "output", text: "", created_at: "" },
      { id: 4, seq: 4, turn_id: "x", kind: "decision_closed", text: JSON.stringify({ qid: "q2" }), created_at: "" }];
    expect(closedReason({ events: evs }, "q1")).toBe("本轮已取消");
    expect(closedReason({ events: evs }, "q2")).toBeNull();
    expect(closedReason({ events: evs }, "q3")).toBeNull();
  });

  it("多轮对话中决策回答或续聊轮次作为线性会话展示，绝不出委托 child 卡片", () => {
    const th: Thread = {
      thread_id: "th1",
      cursor: 3,
      turns: [
        turn({ id: "t1", prompt: "今天有什么工作", status: "done", events: [E(1, "output", "工作列表如下", "t1")] }),
        turn({ id: "t2", kind: "turn", parent_id: "t1", title: "继续", status: "done", events: [E(2, "user", "继续", "t2"), E(3, "output", "好的，继续执行", "t2")] }),
      ],
    };
    const items = buildItems(th);
    const k = kinds(items);
    expect(k).not.toContain("child");
    expect(k).toEqual(["me", "agent", "turn", "me", "agent"]);
  });

  it("task 首轮同时有 prompt 与 user 事件时，指令只渲染一次（thr_ef02197e0623 回归）", () => {
    const th: Thread = {
      thread_id: "th-dedup",
      cursor: 2,
      turns: [
        turn({ id: "t1", kind: "task", prompt: "打卡指令全文", status: "done", events: [E(1, "user", "打卡指令全文", "t1"), E(2, "output", "打卡完成", "t1")] }),
      ],
    };
    const items = buildItems(th);
    expect(kinds(items)).toEqual(["me", "agent"]);
    expect(items.filter((i) => i.t === "me")).toHaveLength(1);
  });

  it("无 user 事件的历史古董轮次（仅 prompt）：兜底合成恰好一次 me 气泡", () => {
    const th: Thread = {
      thread_id: "th-legacy",
      cursor: 1,
      turns: [
        turn({ id: "t1", kind: "task", prompt: "历史古董指令", status: "done", events: [E(1, "output", "历史回复", "t1")] }),
      ],
    };
    const items = buildItems(th);
    expect(kinds(items)).toEqual(["me", "agent"]);
    expect(items.filter((i) => i.t === "me")).toHaveLength(1);
    expect((items[0] as { text: string }).text).toBe("历史古董指令");
  });

  it("标准化 kind=turn 且有 user 事件：指令只按 user 事件渲染一次", () => {
    const th: Thread = {
      thread_id: "th-turn",
      cursor: 2,
      turns: [
        turn({ id: "t1", kind: "turn", prompt: "新版指令", status: "done", events: [E(1, "user", "新版指令", "t1"), E(2, "output", "回复完成", "t1")] }),
      ],
    };
    const items = buildItems(th);
    expect(kinds(items)).toEqual(["me", "agent"]);
    expect(items.filter((i) => i.t === "me")).toHaveLength(1);
  });

  it("多轮对话发送新消息后，在收到 assistant 回复前展示 typing 三个点闪动", () => {
    // 轮次处于 running 状态，且最新一条是 user 消息尚未有 output
    const thWaiting: Thread = {
      thread_id: "th1",
      cursor: 3,
      turns: [
        turn({
          id: "t1",
          prompt: "你好",
          status: "running",
          events: [
            E(1, "output", "你好！有什么我可以帮你的？", "t1"),
            E(2, "user", "帮我写个脚本", "t1"),
          ],
        }),
      ],
    };
    const itemsWaiting = buildItems(thWaiting);
    expect(kinds(itemsWaiting)).toEqual(["me", "agent", "me", "typing"]);

    // 当收到第一批流式回复时，typing 立即消失
    const thStreaming: Thread = {
      thread_id: "th1",
      cursor: 4,
      turns: [
        turn({
          id: "t1",
          prompt: "你好",
          status: "running",
          events: [
            E(1, "output", "你好！有什么我可以帮你的？", "t1"),
            E(2, "user", "帮我写个脚本", "t1"),
            E(3, "output", "没问题，", "t1"),
          ],
        }),
      ],
    };
    const itemsStreaming = buildItems(thStreaming);
    expect(kinds(itemsStreaming)).toEqual(["me", "agent", "me", "agent"]);
  });

  it("kind=assistant 事件被正确识别并渲染为 agent 气泡", () => {
    const th: Thread = {
      thread_id: "th-asst",
      cursor: 2,
      turns: [
        turn({
          id: "t1",
          prompt: "写点东西",
          status: "done",
          events: [
            E(1, "user", "写点东西", "t1"),
            E(2, "assistant" as any, "这是助手的完整回复", "t1"),
          ],
        }),
      ],
    };
    const items = buildItems(th);
    expect(kinds(items)).toEqual(["me", "agent"]);
    expect((items[1] as Extract<Item, { t: "agent" }>).text).toBe("这是助手的完整回复");
  });

  it("连续重复的 agent 回复自动去重，杜绝双气泡", () => {
    const th: Thread = {
      thread_id: "th-dupe",
      cursor: 3,
      turns: [
        turn({
          id: "t1",
          prompt: "你好",
          status: "done",
          events: [
            E(1, "user", "你好", "t1"),
            E(2, "output", "两件事都办完了", "t1"),
            E(3, "output", "两件事都办完了", "t1"),
          ],
        }),
      ],
    };
    const items = buildItems(th);
    expect(kinds(items)).toEqual(["me", "agent"]);
    expect(items.filter((it) => it.t === "agent")).toHaveLength(1);
  });
});
