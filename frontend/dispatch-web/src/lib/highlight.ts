// 代码高亮：highlight.js core + 常用语言，懒加载（不进首包）。超过 60KB 的代码不高亮，直接纯文本。
type HL = { highlight: (code: string, o: { language: string }) => { value: string }; getLanguage: (l: string) => unknown };
let hl: Promise<HL> | null = null;

const ALIAS: Record<string, string> = { sh: "bash", shell: "bash", zsh: "bash", console: "bash", py: "python", js: "javascript", ts: "typescript",
  tsx: "typescript", jsx: "javascript", yml: "yaml", md: "markdown", html: "xml", htm: "xml", svg: "xml", golang: "go", rs: "rust" };

export function langOf(lang: string, name = ""): string {
  const l = (lang || name.split(".").pop() || "").toLowerCase();
  return ALIAS[l] ?? l;
}

export function loadHL(): Promise<HL> {
  hl ??= (async () => {
    const [{ default: core }, ...langs] = await Promise.all([
      import("highlight.js/lib/core"), import("highlight.js/lib/languages/bash"), import("highlight.js/lib/languages/python"),
      import("highlight.js/lib/languages/json"), import("highlight.js/lib/languages/javascript"), import("highlight.js/lib/languages/typescript"),
      import("highlight.js/lib/languages/yaml"), import("highlight.js/lib/languages/sql"), import("highlight.js/lib/languages/diff"),
      import("highlight.js/lib/languages/markdown"), import("highlight.js/lib/languages/xml"), import("highlight.js/lib/languages/css"),
      import("highlight.js/lib/languages/go"), import("highlight.js/lib/languages/ini"),
    ]);
    const names = ["bash", "python", "json", "javascript", "typescript", "yaml", "sql", "diff", "markdown", "xml", "css", "go", "ini"];
    langs.forEach((m, i) => core.registerLanguage(names[i] as string, m.default));
    return core as unknown as HL;
  })();
  return hl;
}

/** 返回高亮后的 HTML（highlight.js 输出已转义，只含 span.hljs-*）；不认识的语言 / 太长 → null。 */
export async function highlight(code: string, lang: string): Promise<string | null> {
  if (!lang || code.length > 60000) return null;
  const h = await loadHL();
  if (!h.getLanguage(lang)) return null;
  return h.highlight(code, { language: lang }).value;
}
