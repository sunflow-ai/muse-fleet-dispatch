// 浏览器通知 + 标签页标题未读数。只在页面不在前台、用户已授权且机器没静音时弹。
import type { DEvent } from "./types";
import { safeJson, str } from "./util";

export const BASE_TITLE = "调度 · 浏览器自动化";

const cap = (n: number) => (n > 99 ? "99+" : String(n));
/** 标签页标题：有待决策时最先写「(N 待决策)」（decfix 同款），否则写未读会话数。 */
export function setTitleCount(n: number, awaiting = 0, doc: Document = document) {
  const pre = awaiting > 0 ? `(${cap(awaiting)} 待决策${n > 0 ? ` · ${cap(n)} 未读` : ""}) ` : n > 0 ? `(${cap(n)}) ` : "";
  doc.title = pre + BASE_TITLE;
}

/** 角标总数：待决策 + 未读（标题里两者分开写，角标只有一个数，取总数；与 Gmail / Slack 的做法一致）。 */
const badgeTotal = (n: number, awaiting = 0) => n + awaiting;

let originalIconHref: string | null = null;
let baseIcon: HTMLImageElement | null = null;
let baseIconLoading = false;
let pendingBadge: { n: number; awaiting: number } | null = null;

function iconLink(doc: Document): HTMLLinkElement | null {
  return doc.querySelector<HTMLLinkElement>('link[rel="icon"]');
}

/** favicon 角标：canvas 把原图标 + 右上角红色数字徽章画成一张图换上去；清零时恢复原图。
 *  业界通用做法（Gmail / Slack / WhatsApp Web 都是这个），tab 缩到只剩图标时也能看见。
 *  无 canvas、图片加载失败时静默跳过——标题角标不受影响。 */
export function setFaviconBadge(n: number, awaiting = 0, doc: Document = document) {
  const link = iconLink(doc);
  if (!link) return;
  if (originalIconHref === null) originalIconHref = link.href;
  if (badgeTotal(n, awaiting) <= 0) {
    pendingBadge = null;
    if (link.href !== originalIconHref) link.href = originalIconHref;
    return;
  }
  pendingBadge = { n, awaiting };
  if (!baseIcon) {
    if (baseIconLoading) return;
    baseIconLoading = true;
    const img = new Image();
    img.onload = () => { baseIcon = img; baseIconLoading = false; drawFaviconBadge(doc); };
    img.onerror = () => { baseIconLoading = false; };
    img.src = originalIconHref;
    return;
  }
  drawFaviconBadge(doc);
}

function drawFaviconBadge(doc: Document) {
  const link = iconLink(doc);
  const pending = pendingBadge;
  if (!link || !baseIcon || !pending) return;
  const total = badgeTotal(pending.n, pending.awaiting);
  if (total <= 0) return;
  const size = 32;
  const canvas = doc.createElement("canvas");
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext("2d");
  if (!ctx) return; // jsdom 等无 canvas 环境：静默跳过
  ctx.drawImage(baseIcon, 0, 0, size, size);
  const label = total > 99 ? "99+" : String(total);
  ctx.font = `700 ${label.length > 2 ? 9 : 11}px system-ui, sans-serif`;
  const w = Math.max(15, Math.ceil(ctx.measureText(label).width) + 6);
  const h = 14;
  const x = size - w;
  ctx.fillStyle = "#e5484d";
  ctx.beginPath();
  if (typeof ctx.roundRect === "function") ctx.roundRect(x, 0, w, h, 7);
  else ctx.rect(x, 0, w, h);
  ctx.fill();
  ctx.fillStyle = "#fff";
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillText(label, x + w / 2, h / 2 + 0.5);
  link.href = canvas.toDataURL("image/png");
}

/** 任务栏角标（Badging API）：Chrome / Edge 支持，PWA 安装后或固定到任务栏时图标上直接出数字；Safari / Firefox 不支持，特性检测后自动跳过。 */
export function setAppBadge(n: number, awaiting = 0) {
  const nav = navigator as Navigator & {
    setAppBadge?: (n: number) => Promise<void>;
    clearAppBadge?: () => Promise<void>;
  };
  const total = badgeTotal(n, awaiting);
  try {
    if (total > 0) void nav.setAppBadge?.(total);
    else void nav.clearAppBadge?.();
  } catch {
    /* 不支持或被拒：静默跳过 */
  }
}

/** 三处提醒一次更新：标题 + favicon + 任务栏。调用点与 setTitleCount 原来的一致。 */
export function setUnreadBadges(n: number, awaiting = 0, doc: Document = document) {
  setTitleCount(n, awaiting, doc);
  setFaviconBadge(n, awaiting, doc);
  setAppBadge(n, awaiting);
}

export function canNotify(): boolean {
  return typeof Notification !== "undefined" && Notification.permission === "granted";
}

export async function askPermission(): Promise<NotificationPermission | "unsupported"> {
  if (typeof Notification === "undefined") return "unsupported";
  if (Notification.permission !== "default") return Notification.permission;
  return Notification.requestPermission();
}

/** 哪些事件值得打扰：要你拍板、失败、整轮完成。 */
export function notifyText(e: DEvent, machine: string): { title: string; body: string } | null {
  if (e.turn?.parent_id && e.kind === "status") return null;
  switch (e.kind) {
    case "decision": {
      const j = safeJson<Record<string, unknown>>(e.text);
      return { title: `${machine} 需要你决定`, body: str(j?.question) || "打开会话作答" };
    }
    case "error": return { title: `${machine} 报错`, body: e.text.slice(0, 140) };
    case "status":
      if (e.turn?.status === "failed") return { title: `${machine} 会话异常`, body: e.turn.title };
      if (e.turn?.status === "done") return { title: `${machine} 已完成`, body: e.turn.result_summary || e.turn.title };
      return null;
    default: return null;
  }
}

export function show(title: string, body: string, tag: string, onClick: () => void) {
  if (!canNotify()) return null;
  const n = new Notification(title, { body, tag });
  n.onclick = () => { window.focus(); onClick(); n.close(); };
  return n;
}
