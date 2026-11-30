// Markdown 安全子集解析（移植自 ui3 md()，athena-md 11:32 版规则）：只产出 AST，不产出 HTML 字符串，React 渲染天然转义。
// 链接只放行 http/https；「日志样」段落（≥1/3 行含多空格对齐或 tab）用等宽显示。
export type Inline = string | { t: "code"; v: string } | { t: "a"; href: string; c: Inline[] } | { t: "img"; src: string; alt: string } | { t: "b" | "i" | "del"; c: Inline[] };
export type Block =
  | { t: "code"; lang: string; code: string; open: boolean }
  | { t: "h"; level: number; c: Inline[] }
  | { t: "hr" }
  | { t: "quote"; c: Block[] }
  | { t: "table"; head: Inline[][]; align: ("" | "center" | "right")[]; rows: Inline[][][] }
  | { t: "list"; ordered: boolean; start: number; items: { d: number; c: Inline[] }[] }
  | { t: "details"; summary: string; c: Block[] }
  | { t: "p"; c: Inline[]; mono: boolean };

interface Pat { re: RegExp; make: (m: RegExpExecArray) => Inline }
const PATS: Pat[] = [
  { re: /`([^`\n]+)`/, make: (m) => ({ t: "code", v: m[1] as string }) },
  { re: /!\[([^\]\n]{0,300})\]\((https?:\/\/[^\s)]{1,2000}|\/[^)\s]{1,2000})\)/, make: (m) => ({ t: "img", src: m[2] as string, alt: m[1] as string }) },
  { re: /\[([^\]\n]{1,300})\]\((https?:\/\/[^\s)]{1,2000})\)/, make: (m) => ({ t: "a", href: m[2] as string, c: inline(m[1] as string) }) },
  { re: /\bhttps?:\/\/[^\s<>"'`，。；、）)\]]{2,2000}/, make: (m) => ({ t: "a", href: m[0], c: [m[0]] }) },
  { re: /\*\*([^*\n]+?)\*\*/, make: (m) => ({ t: "b", c: inline(m[1] as string) }) },
  { re: /__([^_\n]+?)__/, make: (m) => ({ t: "b", c: inline(m[1] as string) }) },
  { re: /~~([^~\n]+?)~~/, make: (m) => ({ t: "del", c: inline(m[1] as string) }) },
  { re: /(?<![*\w])\*([^*\s][^*\n]*?)\*(?!\w)/, make: (m) => ({ t: "i", c: inline(m[1] as string) }) },
];

export function inline(s: string): Inline[] {
  const out: Inline[] = [];
  let rest = s;
  while (rest) {
    let best: { i: number; m: RegExpExecArray; p: Pat } | null = null;
    for (const p of PATS) {
      const m = p.re.exec(rest);
      if (m && (!best || m.index < best.i)) best = { i: m.index, m, p };
    }
    if (!best) { out.push(rest); break; }
    if (best.i > 0) out.push(rest.slice(0, best.i));
    out.push(best.p.make(best.m));
    rest = rest.slice(best.i + best.m[0].length);
  }
  return out;
}

const FENCE = /^\s*(```+|~~~+)\s*([\w+#.-]*)\s*$/;
const SEP = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)+\|?\s*$/;
const LI = /^(\s*)([-*+]|\d{1,3}[.)])\s+(.*)$/;
const HR = /^\s*([-*_])(\s*\1){2,}\s*$/;
const isBlockStart = (l: string, n: string | undefined) =>
  /^\s*(```|~~~)/.test(l) || /^#{1,6}\s/.test(l) || /^\s*>/.test(l) || LI.test(l) || HR.test(l) || /^\s*<details\b/i.test(l) || (l.includes("|") && n != null && SEP.test(n));
export const logLike = (lines: string[]) => lines.length >= 2 && lines.filter((l) => /\S {2,}\S|\t/.test(l)).length / lines.length >= 0.34;
const cells = (r: string) => r.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());

export function parse(src: string): Block[] {
  const L = String(src ?? "").replace(/\r\n?/g, "\n").split("\n");
  const out: Block[] = [];
  let i = 0;
  while (i < L.length) {
    const l = L[i] as string;
    const f = FENCE.exec(l);
    if (f) {
      const buf: string[] = [];
      i++;
      while (i < L.length && !(L[i] as string).trim().startsWith((f[1] as string).slice(0, 3))) buf.push(L[i++] as string);
      const open = i >= L.length;
      i++;
      out.push({ t: "code", lang: f[2] as string, code: buf.join("\n"), open });
      continue;
    }
    if (!l.trim()) { i++; continue; }
    const h = /^(#{1,6})\s+(.*)$/.exec(l);
    if (h) { out.push({ t: "h", level: (h[1] as string).length, c: inline(h[2] as string) }); i++; continue; }
    if (HR.test(l)) { out.push({ t: "hr" }); i++; continue; }
    if (/^\s*>/.test(l)) {
      const buf: string[] = [];
      while (i < L.length && /^\s*>/.test(L[i] as string)) buf.push((L[i++] as string).replace(/^\s*>\s?/, ""));
      out.push({ t: "quote", c: parse(buf.join("\n")) });
      continue;
    }
    if (/^\s*<details\b/i.test(l)) {
      let summary = "";
      const smFirst = /<summary>(.*?)<\/summary>/i.exec(l);
      if (smFirst?.[1]) summary = smFirst[1].trim();
      const buf: string[] = [];
      i++;
      while (i < L.length && !/^\s*<\/details>/i.test(L[i] as string)) {
        const cur = L[i] as string;
        const sm = /<summary>(.*?)<\/summary>/i.exec(cur);
        if (sm?.[1] && !summary) {
          summary = sm[1].trim();
        } else if (!/<summary>|<\/summary>/i.test(cur)) {
          buf.push(cur);
        }
        i++;
      }
      if (i < L.length && /^\s*<\/details>/i.test(L[i] as string)) i++;
      out.push({ t: "details", summary: summary || "查看详情", c: parse(buf.join("\n")) });
      continue;
    }
    if (l.includes("|") && i + 1 < L.length && SEP.test(L[i + 1] as string)) {
      const align = cells(L[i + 1] as string).map((c) => (/^:-+:$/.test(c) ? "center" : /-:$/.test(c) ? "right" : "") as "" | "center" | "right");
      const head = cells(l).map(inline);
      i += 2;
      const rows: Inline[][][] = [];
      while (i < L.length && (L[i] as string).includes("|") && (L[i] as string).trim()) rows.push(cells(L[i++] as string).map(inline));
      out.push({ t: "table", head, align, rows });
      continue;
    }
    const li = LI.exec(l);
    if (li) {
      const ordered = /\d/.test(li[2] as string);
      const start = ordered ? parseInt(li[2] as string, 10) : 1;
      const items: { d: number; t: string }[] = [];
      while (i < L.length) {
        const m = LI.exec(L[i] as string);
        if (m && /\d/.test(m[2] as string) === ordered) { items.push({ d: (m[1] as string).length >= 2 ? 1 : 0, t: m[3] as string }); i++; continue; }
        if ((L[i] as string).trim() && /^\s{2,}\S/.test(L[i] as string) && items.length) { (items[items.length - 1] as { t: string }).t += "\n" + (L[i] as string).trim(); i++; continue; }
        break;
      }
      out.push({ t: "list", ordered, start, items: items.map((x) => ({ d: x.d, c: inline(x.t) })) });
      continue;
    }
    const buf: string[] = [];
    while (i < L.length && (L[i] as string).trim() && !(buf.length && isBlockStart(L[i] as string, L[i + 1]))) buf.push(L[i++] as string);
    out.push({ t: "p", c: inline(buf.join("\n")), mono: logLike(buf) });
  }
  return out;
}

/** 纯文本（复制 / 预览 / 通知用）。 */
export function plain(nodes: Inline[]): string {
  return nodes.map((n) => (typeof n === "string" ? n : n.t === "code" ? n.v : n.t === "img" ? n.alt : plain(n.c))).join("");
}
