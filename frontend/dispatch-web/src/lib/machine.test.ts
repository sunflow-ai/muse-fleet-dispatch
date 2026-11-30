import { graceOf, hbAge, isLive, mState, nameOf, osName, pickupText, protoLabel } from "./machine";
import type { Machine } from "./types";

const M = (p: Partial<Machine>): Machine => ({ id: "m", display_name: "m", registered: true, tailnet_online: false, heartbeat_live: false, ...p });
const now = 1_000_000_000_000;

describe("machine", () => {
  it("hbAge：服务端 ago_s + 本地经过时间 / 时间戳 / heartbeat_live 兜底", () => {
    expect(hbAge(M({ last_heartbeat_ago_s: 10 }), now - 5000, now)).toBe(15);
    expect(hbAge(M({ last_heartbeat_ago_s: 10 }), now + 5000, now)).toBe(10);
    expect(hbAge(M({ last_heartbeat_at: new Date(now - 20000).toISOString() }), now, now)).toBe(20);
    expect(hbAge(M({ heartbeat_live: true }), now, now)).toBe(0);
    expect(hbAge(M({}), now, now)).toBe(Infinity);
    expect(hbAge(M({ last_heartbeat_at: new Date().toISOString() }), Date.now())).toBeLessThan(5);
  });
  it("mState 各态", () => {
    expect(mState(undefined, now, now)).toMatchObject({ dot: "off", short: "未知" });
    expect(mState(M({ registered: false }), now, now)).toMatchObject({ dot: "off", short: "未接入" });
    expect(mState(M({ current: { running: 1 } }), now, now)).toMatchObject({ dot: "run", short: "工作中", live: true });
    expect(mState(M({}), now, now)).toMatchObject({ dot: "ok", short: "就绪", label: "自动化就绪", live: true });
    expect(isLive(M({}), now, now)).toBe(true);
    expect(isLive(undefined, now, now)).toBe(false);
  });
  it("osName / nameOf / protoLabel", () => {
    expect(osName("Linux")).toBe("Linux");
    expect(osName("mac-OS")).toBe("macOS");
    expect(osName(null)).toBe("");
    const ms = [M({ id: "a", display_name: "A", alias: " 别名 " }), M({ id: "b", display_name: "B" })];
    expect(nameOf("a", ms)).toBe("别名");
    expect(nameOf("b", ms, { b: "本地" })).toBe("本地");
    expect(nameOf("b", ms)).toBe("B");
    expect(nameOf("z", ms)).toBe("z");
    expect(protoLabel(M({ protocol: 2 }))).toBe("v2 实时");
    expect(protoLabel(M({ upgraded: true }))).toBe("v2 实时");
    expect(protoLabel(M({}))).toBe("v1 轮询");
  });
  it("pickupText：自动化浏览器模式", () => {
    expect(pickupText(undefined)).toBe("自动化浏览器模式，消息秒级键入并实时流式返回。");
    expect(pickupText(M({}))).toBe("自动化浏览器模式，消息秒级键入并实时流式返回。");
  });
});
