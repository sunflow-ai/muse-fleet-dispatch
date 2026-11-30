// 盒子本轮截止倒计时：纯逻辑（可单测），组件见 components/thread/BoxDeadlineBar.tsx。
// 数据来自 GET /api/v1/dispatch/instabox（useInstaboxFleet，30 秒一刷，与舰队区同源）。
import type { InstaboxBox } from "./types";

/** 剩余多少秒以内在会话顶部显示倒计时条（与舰队区“不足 10 分钟红”一致）。 */
export const DEADLINE_WARN_SEC = 600;
/** 舰队快照超过这么久未更新就不再信任倒计时（避免显示过期数字）。 */
export const DEADLINE_STALE_MS = 120_000;

/** 找到某台机器所在的盒子（按舰队接口 accounts 列表匹配；controller 本机账号无盒子）。 */
export function findBoxForMachine(
  boxes: InstaboxBox[] | undefined,
  machineId: string,
): InstaboxBox | null {
  if (!machineId || !boxes) return null;
  return boxes.find((b) => (b.accounts ?? []).some((a) => a.id === machineId)) ?? null;
}

/** 由快照剩余秒数 + 快照时刻推算当前剩余秒数（向下取整，不小于 0）。 */
export function remainingNow(
  remainingSec: number,
  dataUpdatedAt: number,
  nowMs: number,
): number {
  const elapsed = Math.max(0, Math.floor((nowMs - dataUpdatedAt) / 1000));
  return Math.max(0, remainingSec - elapsed);
}

/** 秒数 → “9分59秒” / “45秒”（倒计时用，不向上取整）。 */
export function fmtCountdown(sec: number): string {
  const s = Math.max(0, Math.floor(sec));
  if (s < 60) return `${s}秒`;
  return `${Math.floor(s / 60)}分${s % 60}秒`;
}

/**
 * 倒计时条是否显示：盒子运行中、剩余秒数已知、快照新鲜、0 < 剩余 ≤ 600 秒。
 * 返回 null 时不渲染（包括 controller 本机账号、冷却/暂停中、数据过期、刚到截止）。
 */
export function deadlineBarState(
  box: InstaboxBox | null,
  dataUpdatedAt: number,
  nowMs: number,
): { secondsLeft: number } | null {
  if (!box || box.state !== "running") return null;
  if (box.remaining_sec == null || !Number.isFinite(box.remaining_sec)) return null;
  if (nowMs - dataUpdatedAt > DEADLINE_STALE_MS) return null;
  const secondsLeft = remainingNow(box.remaining_sec, dataUpdatedAt, nowMs);
  if (secondsLeft <= 0 || secondsLeft > DEADLINE_WARN_SEC) return null;
  return { secondsLeft };
}
