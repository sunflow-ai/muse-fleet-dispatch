import { describe, expect, it } from "vitest";
import {
  DEADLINE_WARN_SEC,
  deadlineBarState,
  findBoxForMachine,
  fmtCountdown,
  remainingNow,
} from "./boxDeadline";
import type { InstaboxBox } from "./types";

const box = (over: Partial<InstaboxBox> = {}): InstaboxBox => ({
  id: "edge-box-3",
  state: "running",
  state_label: "运行中",
  run_started_at: "11-17 19:18",
  max_run_min: 120,
  deadline: "11-17 21:18",
  remaining_sec: 599,
  elapsed_sec: 6601,
  progress: 0.9,
  cooldown_until: null,
  cooldown_remaining_sec: null,
  last_decision: null,
  accounts: [
    { id: "agent-zeta", ok: true, logged_in: true, busy: false },
    { id: "agent-epsilon", ok: true, logged_in: true, busy: false },
  ],
  ...over,
});

const NOW = 1_800_000_000_000;

describe("findBoxForMachine", () => {
  it("按账号找到所在盒子", () => {
    expect(findBoxForMachine([box()], "agent-zeta")?.id).toBe("edge-box-3");
    expect(findBoxForMachine([box()], "agent-epsilon")?.id).toBe("edge-box-3");
  });
  it("controller 本机账号与未知账号返回 null", () => {
    expect(findBoxForMachine([box()], "agent-alpha")).toBeNull();
    expect(findBoxForMachine([box()], "nope")).toBeNull();
    expect(findBoxForMachine([], "agent-zeta")).toBeNull();
    expect(findBoxForMachine(undefined, "agent-zeta")).toBeNull();
    expect(findBoxForMachine([box()], "")).toBeNull();
  });
});

describe("remainingNow", () => {
  it("按快照时刻扣掉已过时间，向下取整", () => {
    expect(remainingNow(599, NOW, NOW + 45_500)).toBe(554);
  });
  it("不小于 0，快照在未来时不加时间", () => {
    expect(remainingNow(10, NOW, NOW + 60_000)).toBe(0);
    expect(remainingNow(10, NOW + 5_000, NOW)).toBe(10);
  });
});

describe("fmtCountdown", () => {
  it("分秒格式", () => {
    expect(fmtCountdown(599)).toBe("9分59秒");
    expect(fmtCountdown(60)).toBe("1分0秒");
    expect(fmtCountdown(61)).toBe("1分1秒");
    expect(fmtCountdown(45)).toBe("45秒");
    expect(fmtCountdown(0)).toBe("0秒");
  });
});

describe("deadlineBarState", () => {
  it("运行中且剩余不足 10 分钟时显示（含 600 秒边界）", () => {
    expect(deadlineBarState(box(), NOW, NOW)).toEqual({ secondsLeft: 599 });
    expect(deadlineBarState(box({ remaining_sec: DEADLINE_WARN_SEC }), NOW, NOW)).toEqual({ secondsLeft: 600 });
  });
  it("剩余超过 10 分钟不显示", () => {
    expect(deadlineBarState(box({ remaining_sec: 601 }), NOW, NOW)).toBeNull();
  });
  it("到截止（0 秒）不显示", () => {
    expect(deadlineBarState(box({ remaining_sec: 5 }), NOW, NOW + 10_000)).toBeNull();
  });
  it("暂停/冷却/未知/无盒子不显示", () => {
    expect(deadlineBarState(box({ state: "paused" }), NOW, NOW)).toBeNull();
    expect(deadlineBarState(box({ state: "cooling" }), NOW, NOW)).toBeNull();
    expect(deadlineBarState(box({ state: "unknown" }), NOW, NOW)).toBeNull();
    expect(deadlineBarState(null, NOW, NOW)).toBeNull();
  });
  it("剩余未知或快照过期不显示", () => {
    expect(deadlineBarState(box({ remaining_sec: null }), NOW, NOW)).toBeNull();
    expect(deadlineBarState(box(), NOW - 121_000, NOW)).toBeNull();
  });
});
