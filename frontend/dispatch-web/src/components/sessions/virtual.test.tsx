// 长列表虚拟滚动：会话数 ≥ VIRTUAL_MIN 时换成定高容器、不再一次性渲染全部行。
// （jsdom 无真实布局，可见行的实际渲染与折叠在 Playwright 里用 150 行假数据验证，见交付报告。）
import { waitFor } from "@testing-library/react";
import { renderApp } from "@/test/render";
import { install } from "@/test/server";
import { VIRTUAL_MIN } from "./SessionList";

// jsdom 没有布局：给元素一个 800px 高的假尺寸，虚拟列表才算得出可见区
const rect = HTMLElement.prototype.getBoundingClientRect;
beforeEach(() => {
  (globalThis as { __mobile?: boolean }).__mobile = false;
  HTMLElement.prototype.getBoundingClientRect = function () { return { x: 0, y: 0, top: 0, left: 0, right: 320, bottom: 800, width: 320, height: 800, toJSON() {} } as DOMRect; };
  Object.defineProperty(HTMLElement.prototype, "offsetHeight", { configurable: true, get: () => 800 });
  Object.defineProperty(HTMLElement.prototype, "offsetWidth", { configurable: true, get: () => 320 });
});
afterEach(() => {
  HTMLElement.prototype.getBoundingClientRect = rect;
  delete (HTMLElement.prototype as { offsetHeight?: number }).offsetHeight;
  delete (HTMLElement.prototype as { offsetWidth?: number }).offsetWidth;
});

describe("会话列表：虚拟滚动", () => {
  it(`≥ ${VIRTUAL_MIN} 行时不再一次性渲染全部行`, async () => {
    const s = install();
    const base = s.threads[0]!;
    s.threads = Array.from({ length: VIRTUAL_MIN + 40 }, (_, i) => ({ ...base, thread_id: `thr_v${String(i).padStart(10, "0")}`, title: `长列表会话 ${i}`,
      status: "done", bucket: "done", awaiting: 0, ui_state: "idle", reason: "", pinned: false, archived: false, deleted: false, cursor: 1 } as typeof base));
    const { container } = renderApp("/all", s);
    // 虚拟滚动块懒加载：加载前先按普通列表渲染（全部行），加载后换成定高容器 + 绝对定位的可见行
    const box = () => container.querySelector<HTMLElement>("[aria-label='会话列表'] div.relative.w-full[style]");
    await waitFor(() => expect(box()).toBeTruthy(), { timeout: 10000 });
    const h = parseInt(box()!.style.height, 10);
    expect(h).toBeGreaterThanOrEqual(32 + (VIRTUAL_MIN + 40) * 50); // 总高 = 分组标题 + 每行估高
    expect(container.querySelectorAll("[data-row]").length).toBeLessThan(VIRTUAL_MIN);
  });
});
