// 时间：兼容 ISO、秒/毫秒时间戳与服务端人读格式「Fri 2026-11-06 1:18 PM CST (UTC+08:00)」。
// 人读格式先走正则：V8 的 Date.parse 会把「CST」当美国中部时间，差 14 小时（ui3 同一规则）。
const HUMAN_T = /(\d{4})-(\d{2})-(\d{2})[ T]+(\d{1,2}):(\d{2})(?::(\d{2}))?\s*(AM|PM)?.*?(?:UTC|GMT)?([+-])(\d{2}):?(\d{2})/i;

export function ts(v: unknown): number {
  if (v == null || v === "") return NaN;
  if (typeof v === "number") return v < 1e12 ? v * 1000 : v;
  const s = String(v);
  const m = /\b(AM|PM)\b|\((?:UTC|GMT)[+-]/i.test(s) ? s.match(HUMAN_T) : null;
  if (!m) return Date.parse(s);
  let h = Number(m[4]);
  if (m[7]) {
    const pm = m[7].toUpperCase() === "PM";
    if (pm && h < 12) h += 12;
    if (!pm && h === 12) h = 0;
  }
  const off = (m[8] === "-" ? -1 : 1) * (Number(m[9]) * 60 + Number(m[10]));
  return Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]), h, Number(m[5]), Number(m[6] ?? 0)) - off * 60000;
}

export const pad = (n: number) => String(n).padStart(2, "0");

export function ago(v: unknown, now = Date.now()): string {
  const t = ts(v);
  if (Number.isNaN(t)) return v ? String(v) : "—";
  const s = Math.max(0, Math.round((now - t) / 1000));
  if (s < 45) return "刚刚";
  if (s < 3600) return Math.max(1, Math.round(s / 60)) + " 分钟前";
  if (s < 86400) return Math.floor(s / 3600) + " 小时前";
  if (s < 86400 * 7) return Math.floor(s / 86400) + " 天前";
  const d = new Date(t);
  return `${d.getMonth() + 1}月${d.getDate()}日`;
}

export function clock(v: unknown, now = Date.now()): string {
  const t = ts(v);
  if (Number.isNaN(t)) return "";
  const d = new Date(t);
  const same = new Date(now).toDateString() === d.toDateString();
  return (same ? "" : `${d.getMonth() + 1}/${d.getDate()} `) + `${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

// clock 的带秒版：断连横幅按设计显示 HH:MM:SS。
export function clockS(v: unknown, now = Date.now()): string {
  const t = ts(v);
  if (Number.isNaN(t)) return "";
  const d = new Date(t);
  const same = new Date(now).toDateString() === d.toDateString();
  return (same ? "" : `${d.getMonth() + 1}/${d.getDate()} `) + `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

export function full(v: unknown): string {
  const t = ts(v);
  if (Number.isNaN(t)) return "";
  const d = new Date(t);
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

export function dur(a: unknown, b: unknown, now = Date.now()): string {
  const s0 = ts(a);
  if (Number.isNaN(s0)) return "";
  const e1 = ts(b);
  const s = Math.max(0, Math.round(((Number.isNaN(e1) ? now : e1) - s0) / 1000));
  if (s < 60) return s + " 秒";
  if (s < 3600) return Math.floor(s / 60) + " 分 " + (s % 60) + " 秒";
  return Math.floor(s / 3600) + " 小时 " + Math.floor((s % 3600) / 60) + " 分";
}

export function agoS(sec: number): string {
  if (!Number.isFinite(sec)) return "";
  const s = Math.round(sec);
  if (s < 60) return Math.max(1, s) + " 秒前";
  if (s < 3600) return Math.round(s / 60) + " 分钟前";
  if (s < 86400) return Math.floor(s / 3600) + " 小时前";
  return Math.floor(s / 86400) + " 天前";
}

/** 距离到期还有多久（决策卡倒计时）；已过期返回 null。 */
export function left(v: unknown, now = Date.now()): string | null {
  const t = ts(v);
  if (Number.isNaN(t)) return null;
  const s = Math.round((t - now) / 1000);
  if (s <= 0) return null;
  if (s < 60) return s + " 秒";
  if (s < 3600) return Math.ceil(s / 60) + " 分钟";
  if (s < 86400) return Math.floor(s / 3600) + " 小时";
  return Math.floor(s / 86400) + " 天";
}
