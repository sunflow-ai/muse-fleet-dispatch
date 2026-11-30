import { ago, agoS, clock, dur, full, left, pad, ts } from "./time";

const H = "Fri 2026-11-06 1:18 PM CST (UTC+08:00)";
const T = Date.UTC(2026, 10, 6, 5, 18);

describe("ts", () => {
  it("人读格式按 UTC 偏移解析（不把 CST 当美国中部）", () => { expect(ts(H)).toBe(T); });
  it("12 AM / 12 PM / 秒 / 负偏移", () => {
    expect(ts("Fri 2026-11-06 12:05 AM X (UTC+00:00)")).toBe(Date.UTC(2026, 10, 6, 0, 5));
    expect(ts("Fri 2026-11-06 12:05 PM X (UTC+00:00)")).toBe(Date.UTC(2026, 10, 6, 12, 5));
    expect(ts("2026-11-06 10:05:09 (UTC-05:30)")).toBe(Date.UTC(2026, 10, 6, 15, 35, 9));
    expect(ts("Fri 2026-11-06 9:05 PM X (UTC+0800)")).toBe(Date.UTC(2026, 10, 6, 13, 5));
  });
  it("ISO / 时间戳 / 空", () => {
    expect(ts("2026-11-06T05:18:00Z")).toBe(T);
    expect(ts(1793942280)).toBe(1793942280000);
    expect(ts(1793942280000)).toBe(1793942280000);
    expect(ts(null)).toBeNaN();
    expect(ts("")).toBeNaN();
    expect(ts("not a date")).toBeNaN();
    expect(ts("PM nothing")).toBeNaN();
  });
});

describe("格式化", () => {
  const now = T + 1000;
  it("ago", () => {
    expect(ago(T, now)).toBe("刚刚");
    expect(ago(T, T + 10 * 60e3)).toBe("10 分钟前");
    expect(ago(T, T + 50e3)).toBe("1 分钟前");
    expect(ago(T, T + 3 * 3600e3)).toBe("3 小时前");
    expect(ago(T, T + 2 * 86400e3)).toBe("2 天前");
    expect(ago(T, T + 30 * 86400e3)).toMatch(/月\d+日$/);
    expect(ago("bad")).toBe("bad");
    expect(ago(null)).toBe("—");
    expect(ago(T + 5000, T)).toBe("刚刚");
    expect(ago(T)).toBeTruthy();
  });
  it("clock：当天只显示时分，跨天带日期", () => {
    const d = new Date(T);
    expect(clock(T, T)).toBe(`${pad(d.getHours())}:${pad(d.getMinutes())}`);
    expect(clock(T, T + 3 * 86400e3)).toMatch(/^\d+\/\d+ \d\d:\d\d$/);
    expect(clock("x")).toBe("");
    expect(clock(T)).toBeTruthy();
  });
  it("full", () => { expect(full(T)).toMatch(/^2026-11-06 \d\d:18:00$/); expect(full("x")).toBe(""); });
  it("dur", () => {
    expect(dur(T, T + 5000)).toBe("5 秒");
    expect(dur(T, T + 125000)).toBe("2 分 5 秒");
    expect(dur(T, T + 3 * 3600e3 + 60e3)).toBe("3 小时 1 分");
    expect(dur(T, null, T + 1000)).toBe("1 秒");
    expect(dur("x", T)).toBe("");
    expect(dur(T, null)).toBeTruthy();
  });
  it("agoS", () => {
    expect(agoS(Infinity)).toBe("");
    expect(agoS(0)).toBe("1 秒前");
    expect(agoS(30)).toBe("30 秒前");
    expect(agoS(600)).toBe("10 分钟前");
    expect(agoS(7200)).toBe("2 小时前");
    expect(agoS(86400 * 3)).toBe("3 天前");
  });
  it("left：到期倒计时", () => {
    expect(left(T, T + 1)).toBeNull();
    expect(left("x")).toBeNull();
    expect(left(T + 30e3, T)).toBe("30 秒");
    expect(left(T + 90e3, T)).toBe("2 分钟");
    expect(left(T + 2 * 3600e3, T)).toBe("2 小时");
    expect(left(T + 3 * 86400e3, T)).toBe("3 天");
    expect(left(Date.now() + 60e3)).toBeTruthy();
  });
});
