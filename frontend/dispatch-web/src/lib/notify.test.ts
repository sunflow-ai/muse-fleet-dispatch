// 未读角标：标题 + favicon + 任务栏（Badging API）三处一次更新。
// jsdom 没有 canvas：favicon 绘制分支静默跳过，只测“不抛错、清零恢复原图”；
// 有 canvas 的真浏览器里绘制逻辑走 drawFaviconBadge（与 Gmail / Slack 同款做法）。
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { BASE_TITLE, setAppBadge, setFaviconBadge, setUnreadBadges } from "./notify";

type BadgeNav = {
  setAppBadge?: (n: number) => Promise<void>;
  clearAppBadge?: () => Promise<void>;
};

const ICON_HREF = "/favicon.ico";

function addIconLink(): HTMLLinkElement {
  const link = document.createElement("link");
  link.rel = "icon";
  link.href = ICON_HREF;
  document.head.appendChild(link);
  return link;
}

describe("setUnreadBadges", () => {
  let link: HTMLLinkElement;
  let setAppBadgeMock: ReturnType<typeof vi.fn>;
  let clearAppBadgeMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    link = addIconLink();
    setAppBadgeMock = vi.fn(async () => {});
    clearAppBadgeMock = vi.fn(async () => {});
    Object.defineProperty(navigator, "setAppBadge", { value: setAppBadgeMock, configurable: true });
    Object.defineProperty(navigator, "clearAppBadge", { value: clearAppBadgeMock, configurable: true });
  });

  afterEach(() => {
    link.remove();
    document.title = BASE_TITLE;
    // 恢复成“无 Badging API”的 navigator，避免影响其它测试文件
    Object.defineProperty(navigator, "setAppBadge", { value: undefined, configurable: true });
    Object.defineProperty(navigator, "clearAppBadge", { value: undefined, configurable: true });
  });

  it("标题与 setTitleCount 一致：未读 / 待决策 / 99+", () => {
    setUnreadBadges(0);
    expect(document.title).toBe(BASE_TITLE);
    setUnreadBadges(3);
    expect(document.title).toBe("(3) 调度 · 浏览器自动化");
    setUnreadBadges(0, 2);
    expect(document.title).toBe("(2 待决策) 调度 · 浏览器自动化");
    setUnreadBadges(120, 150);
    expect(document.title).toBe("(99+ 待决策 · 99+ 未读) 调度 · 浏览器自动化");
  });

  it("任务栏角标取总数（未读 + 待决策），清零时清掉", () => {
    setUnreadBadges(2, 1);
    expect(setAppBadgeMock).toHaveBeenCalledWith(3);
    expect(clearAppBadgeMock).not.toHaveBeenCalled();
    setUnreadBadges(0);
    expect(clearAppBadgeMock).toHaveBeenCalledTimes(1);
  });

  it("无 Badging API 时不抛错", () => {
    Object.defineProperty(navigator, "setAppBadge", { value: undefined, configurable: true });
    Object.defineProperty(navigator, "clearAppBadge", { value: undefined, configurable: true });
    expect(() => setUnreadBadges(5)).not.toThrow();
    expect(document.title).toBe("(5) 调度 · 浏览器自动化");
  });
});

describe("setFaviconBadge", () => {
  let link: HTMLLinkElement;

  beforeEach(() => {
    link = addIconLink();
  });

  afterEach(() => {
    link.remove();
  });

  it("没有 icon link 时不抛错", () => {
    link.remove();
    expect(() => setFaviconBadge(3)).not.toThrow();
  });

  it("清零恢复原图（jsdom 无 canvas 时有未读也不改 href、不抛错）", () => {
    const original = link.href;
    setFaviconBadge(3);
    expect(link.href).toBe(original);
    link.href = "data:,changed";
    setFaviconBadge(0);
    expect(link.href).toBe(original);
  });
});

describe("setAppBadge", () => {
  it("直接调：有数置角标、清零清角标、没有 API 不抛错", () => {
    const setMock = vi.fn(async () => {});
    const clearMock = vi.fn(async () => {});
    Object.defineProperty(navigator, "setAppBadge", { value: setMock, configurable: true });
    Object.defineProperty(navigator, "clearAppBadge", { value: clearMock, configurable: true });
    setAppBadge(2, 1);
    expect(setMock).toHaveBeenCalledWith(3);
    setAppBadge(0);
    expect(clearMock).toHaveBeenCalledTimes(1);
    Object.defineProperty(navigator, "setAppBadge", { value: undefined, configurable: true });
    Object.defineProperty(navigator, "clearAppBadge", { value: undefined, configurable: true });
    const nav = navigator as unknown as BadgeNav;
    expect(nav.setAppBadge).toBeUndefined();
    expect(() => setAppBadge(4)).not.toThrow();
  });
});
