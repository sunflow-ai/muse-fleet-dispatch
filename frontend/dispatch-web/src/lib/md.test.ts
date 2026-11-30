import { inline, logLike, parse, plain } from "./md";

describe("inline", () => {
  it("代码 / 链接 / 裸链接 / 粗斜删", () => {
    expect(inline("a `x<b>` b")).toEqual(["a ", { t: "code", v: "x<b>" }, " b"]);
    expect(inline("[t](https://a.com/x)")).toEqual([{ t: "a", href: "https://a.com/x", c: ["t"] }]);
    expect(inline("看 https://a.com/p?q=1。")).toEqual(["看 ", { t: "a", href: "https://a.com/p?q=1", c: ["https://a.com/p?q=1"] }, "。"]);
    expect(inline("**b** __c__ ~~d~~ *e*")).toEqual([{ t: "b", c: ["b"] }, " ", { t: "b", c: ["c"] }, " ", { t: "del", c: ["d"] }, " ", { t: "i", c: ["e"] }]);
    expect(inline("[x](javascript:alert(1))")).toEqual(["[x](javascript:alert(1))"]);
    expect(inline("a*b*c")).toEqual(["a*b*c"]);
    expect(inline("")).toEqual([]);
  });
  it("plain", () => { expect(plain(inline("**a** `b` [c](https://x.y)"))).toBe("a b c"); });
});

describe("parse", () => {
  it("围栏代码（含未闭合 = 输出中）", () => {
    expect(parse("```py\nprint(1)\n```")).toEqual([{ t: "code", lang: "py", code: "print(1)", open: false }]);
    expect(parse("~~~\nx")).toEqual([{ t: "code", lang: "", code: "x", open: true }]);
  });
  it("标题 / 分隔线 / 引用 / 空行", () => {
    const b = parse("# H1\n\n---\n> q1\n> q2\n\n\r\n");
    expect(b[0]).toMatchObject({ t: "h", level: 1 });
    expect(b[1]).toEqual({ t: "hr" });
    expect(b[2]).toMatchObject({ t: "quote", c: [{ t: "p" }] });
  });
  it("表格（对齐）", () => {
    const b = parse("| a | b | c |\n|:--|:-:|--:|\n| 1 | 2 | 3 |\n| 4 | 5 | 6 |");
    expect(b[0]).toMatchObject({ t: "table", align: ["", "center", "right"] });
    expect((b[0] as { rows: unknown[] }).rows).toHaveLength(2);
  });
  it("列表：有序起始号、子项、续行；有序无序切换", () => {
    const b = parse("3. a\n4. b\n  续行\n- x\n  - y");
    expect(b[0]).toMatchObject({ t: "list", ordered: true, start: 3 });
    expect((b[0] as { items: { c: unknown[] }[] }).items[1]!.c).toEqual(["b\n续行"]);
    expect(b[1]).toMatchObject({ t: "list", ordered: false, items: [{ d: 0 }, { d: 1 }] });
  });
  it("段落遇到块起始就断开；日志样段落等宽", () => {
    const b = parse("p1\n# h");
    expect(b.map((x) => x.t)).toEqual(["p", "h"]);
    const log = parse("a  b\nc\td\ne");
    expect(log[0]).toMatchObject({ t: "p", mono: true });
    expect(parse("a|b\nc")[0]).toMatchObject({ t: "p", mono: false });
    expect(parse(undefined as unknown as string)).toEqual([]);
  });
  it("details / summary 折叠块", () => {
    const src = "<details>\n<summary>Hark 原文</summary>\n\n核心建议\n- 点 1\n- 点 2\n\n</details>";
    const b = parse(src);
    expect(b[0]).toMatchObject({
      t: "details",
      summary: "Hark 原文",
    });
    expect((b[0] as { c: unknown[] }).c).toHaveLength(2);
  });
  it("logLike", () => { expect(logLike(["a"])).toBe(false); expect(logLike(["a  b", "c"])).toBe(true); expect(logLike(["a", "b", "c", "d  e"])).toBe(false); });
});
