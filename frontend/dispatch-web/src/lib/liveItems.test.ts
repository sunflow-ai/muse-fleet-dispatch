import { describe, expect, it, vi } from "vitest";
import { liveToItems, streamingIndex, type LiveItemCache } from "./liveItems";
import type { LiveMessage } from "./livePipe";

// eslint-disable-next-line @typescript-eslint/no-explicit-any
const tx = (i: unknown): string => (i as any).text;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
const note = (i: unknown): string | undefined => (i as any).note;

const u = (id: string, text: string, extra: Partial<LiveMessage> = {}): LiveMessage => ({ id, role: "user", text, ...extra });
const a = (id: string, text: string, extra: Partial<LiveMessage> = {}): LiveMessage => ({ id, role: "assistant", text, ...extra });

describe("liveToItems", () => {
  it("用户→me（去前缀、带送达提示），助手→agent，按钮→blocks", () => {
    const click = vi.fn();
    const items = liveToItems([u("u1", "你：在吗", { delivery: "unconfirmed" }), a("a1", "助手：在", { buttons: ["继续", "停止"] })], { mid: "agent-gamma", running: false, click });
    expect(items.map((i) => i.t)).toEqual(["me", "agent", "blocks"]);
    expect(tx(items[0]!)).toContain("在吗");
    expect(tx(items[0]!)).not.toMatch(/^你：/);
    expect(tx(items[0]!)).toBe("在吗");
    expect(note(items[0]!)).toContain("30 秒内没在网页上出现");
    expect(tx(items[1]!)).toBe("在");
    const blk = items[2] as Extract<(typeof items)[number], { t: "blocks" }>;
    const acts = (blk.blocks[0] as unknown as { actions: { label: string; onClick: () => void }[] }).actions;
    expect(acts.map((x) => x.label)).toEqual(["继续", "停止"]);
    acts[1]!.onClick();
    expect(click).toHaveBeenCalledWith("停止");
  });

  it("空正文助手：不在生成中就跳过；生成中的最后一条保留并标 live", () => {
    const msgs = [u("u1", "hi"), a("live-a-1", "")];
    expect(liveToItems(msgs, { mid: "m", running: false, click: () => {} }).map((i) => i.t)).toEqual(["me"]);
    const on = liveToItems(msgs, { mid: "m", running: true, click: () => {} });
    expect(on.map((i) => i.t)).toEqual(["me", "agent"]);
    expect((on[1] as { live: boolean }).live).toBe(true);
  });

  it("只有最后一条助手标 live；最后是用户消息时不标旧回复", () => {
    const msgs = [a("a1", "旧"), u("u1", "新问题"), a("a2", "正在写")];
    expect(streamingIndex(msgs, true)).toBe(2);
    expect(streamingIndex(msgs, false)).toBe(-1);
    expect(streamingIndex([a("a1", "旧"), u("u1", "新")], true)).toBe(-1);
    const items = liveToItems(msgs, { mid: "m", running: true, click: () => {} });
    expect(items.filter((i) => i.t === "agent").map((i) => (i as { live: boolean }).live)).toEqual([false, true]);
  });

  it("图片 / 文件附在正文后", () => {
    const items = liveToItems([a("a1", "看图", { images: ["x", "y"], files: ["r.pdf"] })], { mid: "m", running: false, click: () => {} });
    expect(tx(items[0]!)).toContain("图片 ×2");
    expect(tx(items[0]!)).toContain("📎 r.pdf");
  });

  it("身份缓存：内容不变复用同一对象，变了换新，消失的条目被清理", () => {
    const cache: LiveItemCache = new Map();
    const o = { mid: "m", running: false, click: () => {}, cache };
    const first = liveToItems([u("u1", "a"), a("a1", "b")], o);
    const second = liveToItems([u("u1", "a"), a("a1", "b c")], o);
    expect(second[0]).toBe(first[0]);
    expect(second[1]).not.toBe(first[1]);
    liveToItems([a("a1", "b c")], o);
    expect(cache.has("u1")).toBe(false);
  });

  it("send_state 变化使缓存失效（状态翻转能重渲染）", () => {
    const cache: LiveItemCache = new Map();
    const o = { mid: "m", running: false, click: () => {}, cache };
    const first = liveToItems([u("u1", "hi", { send_state: "sending" })], o);
    expect(tx(first[0]!)).toBe("hi");
    expect(note(first[0]!)).toBe("发送中…");
    const second = liveToItems([u("u1", "hi", { send_state: "sent" })], o);
    expect(second[0]).not.toBe(first[0]);
    expect(tx(second[0]!)).toBe("hi");
    expect(note(second[0]!)).toBeUndefined();
  });
});

describe("v2 liveToItems（发送状态机 §2.7.1）", () => {
  type BlocksItem = Extract<ReturnType<typeof liveToItems>[number], { t: "blocks" }>;
  const blocksOf = (items: ReturnType<typeof liveToItems>) =>
    items.filter((i) => i.t === "blocks") as BlocksItem[];
  const actionsOf = (blk: BlocksItem) =>
    (blk.blocks[0] as unknown as { actions: { label: string; onClick: () => void }[] }).actions;

  it("sending 显示「发送中…」；sent 无备注", () => {
    const sending = liveToItems([u("u1", "hi", { send_state: "sending" })], { mid: "m", running: false, click: () => {} });
    expect(tx(sending[0]!)).toBe("hi");
    expect(note(sending[0]!)).toBe("发送中…");
    const sent = liveToItems([u("u1", "hi", { send_state: "sent" })], { mid: "m", running: false, click: () => {} });
    expect(tx(sent[0]!)).toBe("hi");
    expect(note(sent[0]!)).toBeUndefined();
  });

  it("failed 显示人话原因 + 重试按钮条目（无「重新检查」）", () => {
    const retry = vi.fn();
    const recheck = vi.fn();
    const items = liveToItems([u("u1", "hi", { client_msg_id: "c1", send_state: "failed", send_error: "not_delivered" })],
      { mid: "m", running: false, click: () => {}, retry, recheck });
    expect(tx(items[0]!)).toBe("hi");
    expect(note(items[0]!)).toContain("发送失败：消息没发到网页上");
    const blks = blocksOf(items);
    expect(blks).toHaveLength(1);
    const acts = actionsOf(blks[0]!);
    expect(acts.map((x) => x.label)).toEqual(["重试"]);
    acts[0]!.onClick();
    expect(retry).toHaveBeenCalledWith("c1");
    expect(recheck).not.toHaveBeenCalled();
  });

  it("unknown 显示确认中文案 + 重试 / 重新检查 / 放回输入框 / 丢弃", () => {
    const retry = vi.fn();
    const recheck = vi.fn();
    const edit = vi.fn();
    const drop = vi.fn();
    const items = liveToItems([u("u1", "hi", { client_msg_id: "c1", send_state: "unknown" })],
      { mid: "m", running: false, click: () => {}, retry, recheck, edit, drop });
    expect(tx(items[0]!)).toBe("hi");
    expect(note(items[0]!)).toContain("正在确认是否送达…");
    const acts = actionsOf(blocksOf(items)[0]!);
    expect(acts.map((x) => x.label)).toEqual(["重试", "重新检查", "放回输入框", "丢弃"]);
    acts[1]!.onClick();
    expect(recheck).toHaveBeenCalledWith("c1");
    acts[2]!.onClick();
    expect(edit).toHaveBeenCalledWith("hi", "c1");
    acts[3]!.onClick();
    expect(drop).toHaveBeenCalledWith("c1");
  });

  it("unknown 查无结果后文案变「没能确认是否送达」", () => {
    const items = liveToItems([u("u1", "hi", { send_state: "unknown", unknown_exhausted: true })], { mid: "m", running: false, click: () => {} });
    expect(tx(items[0]!)).toBe("hi");
    expect(note(items[0]!)).toContain("没能确认是否送达");
  });

  it("助手 truncated / interrupted 各有备注", () => {
    const t = liveToItems([a("a1", "半截", { truncated: true })], { mid: "m", running: false, click: () => {} });
    expect(tx(t[0]!)).toContain("回复可能不完整");
    const i = liveToItems([a("a1", "半句", { interrupted: true })], { mid: "m", running: false, click: () => {} });
    expect(tx(i[0]!)).toContain("已打断");
  });

  it("点击中的按钮渲染为「点击中…」", () => {
    const items = liveToItems([a("a1", "答", { buttons: ["继续", "停止"] })], { mid: "m", running: false, click: () => {}, clicking: "继续" });
    const acts = actionsOf(blocksOf(items)[0]!);
    expect(acts.map((x) => x.label)).toEqual(["点击中…", "停止"]);
  });

  it("approval 事件 60 秒内，最新带按钮的助手消息高亮「需要你确认」", () => {
    const items = liveToItems(
      [a("a1", "旧", { buttons: ["旧按钮"] }), a("a2", "新", { buttons: ["继续"] })],
      { mid: "m", running: false, click: () => {}, approvalAt: Date.now() },
    );
    const blks = blocksOf(items);
    expect(blks).toHaveLength(2);
    expect(tx(blks[0]!)).not.toContain("需要你确认");
    expect(tx(blks[1]!)).toContain("需要你确认");
  });

  it("approval 高亮过期（>60s）后不再显示", () => {
    const items = liveToItems([a("a1", "新", { buttons: ["继续"] })],
      { mid: "m", running: false, click: () => {}, approvalAt: Date.now() - 61_000 });
    expect(tx(blocksOf(items)[0]!)).not.toContain("需要你确认");
  });

  it("旧 delivery 回退仍有效（无 send_state 时）", () => {
    const items = liveToItems([u("u1", "hi", { delivery: "failed" })], { mid: "m", running: false, click: () => {} });
    expect(tx(items[0]!)).toBe("hi");
    expect(note(items[0]!)).toContain("未确认送达");
    // send_state 优先于 delivery
    const items2 = liveToItems([u("u1", "hi", { delivery: "failed", send_state: "sent" })], { mid: "m", running: false, click: () => {} });
    expect(tx(items2[0]!)).toBe("hi");
  });
});
