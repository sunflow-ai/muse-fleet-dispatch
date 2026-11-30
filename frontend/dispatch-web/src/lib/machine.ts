import type { Machine } from "./types";
import { agoS, ts } from "./time";
// 机器状态（2026-11-06 改为三态）：用服务端给的 ago_s + 本地经过的时间（避开两边时钟差）。
//   在线（heartbeat_live）：由服务端按在线 presence 判定——客户端每 3 秒重写
//     <机器>/.last_poll，超过 MUSE_MAIL_ALIVE_STALE_S（120 秒）没更新就算离线，
//     消息超过 60 秒没被接单也算不健康。tailnet 可达不代表有人在处理。
//   空闲轮询中：仅适用于仍在跑旧 dispatch 客户端的机器——超过 90 秒但在宽限内，
//     宽限 = 服务端按它实测的典型请求间隔（hb_gap_s 的 p90）算的 poll_grace_s
//     （间隔 × 1.5 + 30 秒，夹在 180 秒～30 分钟；没测出来按 180 秒）。
//     这一态不该出现：presence 每 3 秒刷新，要么在线要么离线。
//   离线：超出宽限。
export const LIVE_S = 90;
export const GAP_S = 180;
export function graceOf(m: Machine | undefined): number {
  const g = Number(m?.poll_grace_s);
  return Number.isFinite(g) && g > 0 ? Math.min(1800, Math.max(GAP_S, g)) : GAP_S;
}

export function hbAge(m: Machine, fetchedAt: number, now = Date.now()): number {
  if (m.heartbeat_live) return 0;
  if (m.last_heartbeat_ago_s != null && Number.isFinite(Number(m.last_heartbeat_ago_s))) return Number(m.last_heartbeat_ago_s) + Math.max(0, (now - fetchedAt) / 1000);
  const t = ts(m.last_heartbeat_at);
  if (!Number.isNaN(t)) return Math.max(0, (now - t) / 1000);
  return Infinity;
}
export const isLive = (m: Machine | undefined, fetchedAt: number, now = Date.now()) => {
  if (!m || !m.registered) return false;
  return mState(m, fetchedAt, now).live;
};

export type Dot = "run" | "ok" | "poll" | "idle" | "stale" | "off";
export interface MState { dot: Dot; label: string; short: string; live: boolean }
const gapText = (m: Machine) => (m.hb_gap_s ? `（约每 ${m.hb_gap_s < 90 ? m.hb_gap_s + " 秒" : Math.round(m.hb_gap_s / 60) + " 分钟"}来一次）` : "");
/** 排队卡里「多久会被领取」的说明：目标 Agent 在线时消息秒级送达。 */
export const RESIDENT_GAP_S = 40;
const secs = (s: number) => (s < 120 ? Math.round(s) + " 秒" : Math.round(s / 60) + " 分钟");
export function pickupText(m: Machine | undefined): string {
  return "自动化浏览器模式，消息秒级键入并实时流式返回。";
}
export function mState(m: Machine | undefined, fetchedAt: number, now = Date.now()): MState {
  if (!m) return { dot: "off", label: "不在机器列表", short: "未知", live: false };
  if (!m.registered) {
    return { dot: "off", label: "未接入", short: "未接入", live: false };
  }

  // 自动化浏览器模式：常驻守护与会话工作状态
  if (m.current?.running) {
    return { dot: "run", label: "工作中", short: "工作中", live: true };
  }
  return { dot: "ok", label: "自动化就绪", short: "就绪", live: true };
}

const OS: Record<string, string> = { linux: "Linux", windows: "Windows", macos: "macOS", darwin: "macOS", ios: "iOS", android: "Android", freebsd: "FreeBSD" };
export const osName = (o: unknown) => OS[String(o ?? "").toLowerCase().replace(/[^a-z]/g, "")] ?? "";

/** 别名优先（服务端持久化的 alias；没有就用旧版本地别名兜底），其次 display_name，最后 id。 */
export function nameOf(id: string, machines: Machine[], local: Record<string, string> = {}): string {
  const m = machines.find((x) => x.id === id);
  return (m?.alias ?? "").trim() || (local[id] ?? "").trim() || m?.display_name || id;
}
export const protoLabel = (m: Machine) => (m.protocol === 2 || m.upgraded ? "v2 实时" : "v1 轮询");
