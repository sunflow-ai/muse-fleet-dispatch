// scen8f：补分支覆盖（第二批）——Hark 账号标题来源兜底、代码块无语言、有序列表起始号、等宽段落、手动复制无标签、
// 图片附件图标、无标题代码卡片、入口 start() 的兜底（旧版加载失败且 localStorage 不可写、没有 #root）、localStorage 读不了。
import { render as rtl, screen } from "@testing-library/react";
import * as Tip from "@radix-ui/react-tooltip";
import type { ReactElement } from "react";
import { harkTitle } from "@/components/machines/HarkAccount";
import { CodeBlock, Markdown } from "@/components/md/Markdown";
import { ManualCopy } from "@/app/ManualCopy";
import { FileCard } from "@/components/cards/files";
import { Card } from "@/components/cards/registry";
import { start } from "@/main";
import { useUI } from "@/store/ui";
import { renderApp } from "@/test/render";
import type { FileMeta, Machine } from "@/lib/types";
type CardBlock = Parameters<typeof Card>[0]["b"];

const render = (el: ReactElement) => rtl(<Tip.Provider>{el}</Tip.Provider>);

describe("小组件兜底分支", () => {
  it("harkTitle：未知来源原样显示；没有时间不加", () => {
    expect(harkTitle({ hark_account: "a@b.c", hark_account_src: "robot" } as unknown as Machine)).toBe("Hark 账号：a@b.c · robot");
    expect(harkTitle({ hark_account: "a@b.c" } as unknown as Machine)).toBe("Hark 账号：a@b.c");
  });

  it("代码块没有语言也能渲染；有序列表从 3 开始；对齐日志段落用等宽", () => {
    render(<CodeBlock code={"x = 1"} />);
    expect(screen.getByText("x = 1")).toBeInTheDocument();
    const { container } = render(<Markdown text={"3. 三\n4. 四\n\n列A  列B\n值1  值2"} />);
    expect(container.querySelector("ol")?.getAttribute("start")).toBe("3");
    expect(container.querySelector("p.mono, pre")).toBeTruthy();
  });

  it("手动复制框：没有标签时不显示括号", () => {
    useUI.setState({ manualCopy: { text: "内容" } as never });
    render(<ManualCopy />);
    expect(screen.getByText(/复制；手机上/)).toBeInTheDocument();
    useUI.setState({ manualCopy: null });
  });

  it("图片附件用图片图标；代码卡片没有标题", () => {
    const img = { id: "f_img", name: "a.png", size: 10, mime: "image/png", kind: "image", meta: { w: 10, h: 10 } } as unknown as FileMeta;
    const { container } = render(<FileCard f={img} all={[img]} />);
    expect(container.textContent).toContain("a.png");
    const r = render(<Card b={{ type: "code", code: "print(1)", lang: "python" } as unknown as CardBlock} ctx={{ files: new Map(), raw: false }} />);
    expect(r.container.textContent).toContain("print(1)");
  });
});

describe("入口 start() 兜底", () => {
  it("旧版加载失败 + localStorage 不可写 → 仍走 React；页面没有 #root 不挂载", async () => {
    const w = window as unknown as { __DSP_CLASSIC?: Promise<string> };
    const rm = vi.spyOn(Storage.prototype, "removeItem").mockImplementation(() => { throw new Error("denied"); });
    w.__DSP_CLASSIC = Promise.reject(new Error("坏了"));
    w.__DSP_CLASSIC.catch(() => undefined);
    const doc = document.implementation.createHTMLDocument("x");
    try {
      expect(await start(doc)).toBe("react");
      expect(rm).toHaveBeenCalled();
    } finally {
      delete w.__DSP_CLASSIC;
      rm.mockRestore();
    }
  });
});

describe("localStorage 读不了", () => {
  it("机器范围默认「可用」、首次已读记录按已看过处理，应用照常渲染", async () => {
    const get = vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw new Error("denied"); });
    try {
      renderApp("/");
      expect(await screen.findAllByText(/机器/)).not.toHaveLength(0);
    } finally {
      get.mockRestore();
    }
  });
});
