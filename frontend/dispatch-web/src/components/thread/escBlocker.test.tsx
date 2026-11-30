import { describe, it, expect, vi, afterEach } from "vitest";
import { render, fireEvent } from "@testing-library/react";
import { escBlocker, isShown, useEscViewportToggle } from "./LiveViewport";

// jsdom 没有布局：用 data-w/data-h 给元素一个「尺寸」，模拟真实浏览器的 getBoundingClientRect
const rectSpy = vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
  const w = Number(this.dataset.w ?? 0), h = Number(this.dataset.h ?? 0);
  return { width: w, height: h, x: 0, y: 0, top: 0, left: 0, right: w, bottom: h, toJSON() {} } as DOMRect;
});
// 应用自己的节点都在 #root 里；插件注入的放在 body 下（用 putForeign）
const root = () => document.getElementById("root") ?? Object.assign(document.body.appendChild(document.createElement("div")), { id: "root" });
const put = (html: string) => { const d = document.createElement("div"); d.innerHTML = html; root().appendChild(d); return d; };
const putForeign = (html: string) => { const d = document.createElement("div"); d.innerHTML = html; document.body.appendChild(d); return d; };
afterEach(() => { document.body.innerHTML = ""; });

describe("escBlocker：只有真正可见的弹窗/菜单/浮层才拦 ESC", () => {
  it("没有任何弹窗 → 不拦", () => expect(escBlocker()).toBeNull());
  it("Preview 式 role=dialog（无 data-state）藏着：零尺寸 / display:none / visibility:hidden 都不拦", () => {
    put(`<div role="dialog"></div>`);
    put(`<div role="dialog" data-w="800" data-h="600" style="display:none"></div>`);
    put(`<div role="dialog" data-w="800" data-h="600" style="visibility:hidden"></div>`);
    expect(escBlocker()).toBeNull();
  });
  it("无 data-state 但可见 → 拦", () => {
    put(`<div role="dialog" data-w="800" data-h="600"></div>`);
    expect(escBlocker()).toMatch(/dialog/);
  });
  it("data-state=closed 即使有尺寸也不拦；open 且可见才拦；open 但藏着不拦", () => {
    put(`<div role="menu" data-state="closed" data-w="200" data-h="100"></div>`);
    expect(escBlocker()).toBeNull();
    const h = put(`<div role="listbox" data-state="open" data-w="200" data-h="100" style="display:none"></div>`);
    expect(escBlocker()).toBeNull();
    h.remove();
    put(`<div role="alertdialog" data-state="open" data-w="300" data-h="200"></div>`);
    expect(escBlocker()).toMatch(/alertdialog/);
  });
  it("Radix 浮层壳：子节点 closed / 不可见不拦，open 且可见才拦", () => {
    put(`<div data-radix-popper-content-wrapper><div data-state="closed" data-w="100" data-h="40"></div></div>`);
    put(`<div data-radix-popper-content-wrapper><div data-state="delayed-open" data-w="0" data-h="0"></div></div>`);
    expect(escBlocker()).toBeNull();
    put(`<div data-radix-popper-content-wrapper><div data-state="delayed-open" data-w="100" data-h="40"></div></div>`);
    expect(escBlocker()).toMatch(/浮层/);
  });
  it("浏览器插件注入的可见 role=dialog（不在 #root、不是 Radix）→ 不拦；Radix 传送到 body 的 → 拦", () => {
    putForeign(`<div role="dialog" data-w="400" data-h="300"></div>`);
    expect(escBlocker()).toBeNull();
    putForeign(`<div role="dialog" id="radix-_r_1_" data-state="open" aria-label="帮助" data-w="400" data-h="300"></div>`);
    expect(escBlocker()).toMatch(/dialog.*帮助/);
  });
  it("透明（opacity:0）的弹层不拦", () => {
    put(`<div role="dialog" data-w="800" data-h="600" style="opacity:0"></div>`);
    expect(escBlocker()).toBeNull();
  });
  it("isShown：脱离文档 / 非 HTMLElement 都算不可见", () => {
    const d = document.createElement("div"); d.dataset.w = "10"; d.dataset.h = "10";
    expect(isShown(d)).toBe(false);
    expect(isShown(null)).toBe(false);
  });
});

describe("useEscViewportToggle：藏着的 Preview 不再挡住 ESC 开视口", () => {
  function H({ fn }: { fn: () => void }) { useEscViewportToggle(fn); return null; }
  it("藏着的 dialog → ESC 照常开视口；可见的 dialog → 不开", () => {
    const fn = vi.fn();
    render(<H fn={fn} />);
    const hidden = put(`<div role="dialog" style="display:none" data-w="800" data-h="600"></div>`);
    fireEvent.keyDown(window, { key: "Escape" });
    expect(fn).toHaveBeenCalledTimes(1);
    hidden.remove();
    put(`<div role="dialog" data-w="800" data-h="600"></div>`);
    fireEvent.keyDown(window, { key: "Escape" });
    expect(fn).toHaveBeenCalledTimes(1);
  });
});
void rectSpy;
