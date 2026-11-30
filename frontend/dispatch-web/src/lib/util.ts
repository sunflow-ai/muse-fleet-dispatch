import { clsx, type ClassValue } from "clsx";
import { extendTailwindMerge } from "tailwind-merge";

// tailwind-merge 必须认识设计系统里的自定义字阶 / 阴影名：否则 text-body 会被当成「文字颜色」与 text-fg 互相覆盖（字号丢失），
// shadow-card 会被当成阴影颜色。登记到对应分组后，cn() 合并类名时才按「字号」「阴影」各自去重。
const twMerge = extendTailwindMerge({
  extend: {
    classGroups: {
      "font-size": [{ text: ["caption", "body-sm", "body", "body-lg", "title", "headline", "display"] }],
      shadow: [{ shadow: ["xs", "card", "pop"] }],
    },
  },
});

export const cn = (...v: ClassValue[]) => twMerge(clsx(v));

/** 幂等键：服务端要求 8–80 位 [A-Za-z0-9._:-]。 */
export function idemKey(prefix = "web"): string {
  const r = new Uint8Array(9);
  crypto.getRandomValues(r);
  return `${prefix}-${Date.now().toString(36)}-${Array.from(r, (b) => b.toString(16).padStart(2, "0")).join("")}`;
}

export function bytes(n: unknown): string {
  const v = Number(n);
  if (!Number.isFinite(v) || v < 0) return "";
  if (v < 1024) return v + " B";
  if (v < 1024 * 1024) return (v / 1024).toFixed(v < 10240 ? 1 : 0) + " KB";
  return (v / 1024 / 1024).toFixed(1) + " MB";
}

export function safeJson<T = Record<string, unknown>>(s: unknown): T | null {
  if (typeof s !== "string") return null;
  try {
    const v = JSON.parse(s) as unknown;
    return v !== null && typeof v === "object" ? (v as T) : null;
  } catch {
    return null;
  }
}

export const str = (v: unknown): string => (typeof v === "string" ? v : typeof v === "number" ? String(v) : "");

/** 稳定哈希（FNV-1a），头像色相用；与 ui3 同算法，切版后同一台机器颜色不变。 */
export function hashStr(s: string): number {
  let h = 2166136261;
  for (const c of s) {
    h ^= c.codePointAt(0) as number;
    h = Math.imul(h, 16777619);
  }
  return h >>> 0;
}
const AV_HUES = [281, 250, 222, 196, 172, 148, 96, 64, 38, 14, 352, 322];
export const hueOf = (id: string) => AV_HUES[hashStr(id) % AV_HUES.length] as number;

/** 头像首字：中日韩/emoji 取第一个字；英文取两段首字母（与 ui3 一致）。 */
export function initials(name: string): string {
  const s = name.trim();
  const ch = [...s];
  if (!ch.length) return "?";
  if (/[\u3400-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af]|\p{Extended_Pictographic}/u.test(ch[0] as string)) return ch[0] as string;
  const segs = s.split(/[\s\-_.·:/（）()【】[\]]+/).filter((x) => x && /[A-Za-z0-9]/.test(x[0] as string));
  if (segs.length >= 2) return ((segs[0] as string)[0]! + (segs[1] as string)[0]!).toUpperCase();
  return (segs[0] ?? s).replace(/[^A-Za-z0-9]/g, "").slice(0, 2).toUpperCase() || (ch[0] as string);
}

export function download(name: string, text: string, type = "text/markdown;charset=utf-8") {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export const isMac = () => /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);

/** 在可编辑元素里打字时不触发全局快捷键。 */
export function typingIn(t: EventTarget | null): boolean {
  const el = t as HTMLElement | null;
  if (!el || !el.tagName) return false;
  return /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName) || el.isContentEditable === true;
}
