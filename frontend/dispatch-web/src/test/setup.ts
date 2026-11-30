import "@testing-library/jest-dom/vitest";
import { afterEach } from "vitest";
import { cleanup } from "@testing-library/react";

// jsdom 缺的浏览器 API（只做组件需要的最小实现）
const mql = (q: string) => ({ matches: /max-width:\s*767px/.test(q) ? !!(globalThis as { __mobile?: boolean }).__mobile : /dark/.test(q) ? !!(globalThis as { __dark?: boolean }).__dark : false,
  media: q, onchange: null, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {}, dispatchEvent: () => false });
Object.defineProperty(window, "matchMedia", { writable: true, configurable: true, value: mql });
class RO { observe() {} unobserve() {} disconnect() {} }
(globalThis as unknown as { ResizeObserver: unknown }).ResizeObserver = RO;
(globalThis as unknown as { IntersectionObserver: unknown }).IntersectionObserver = class { observe() {} unobserve() {} disconnect() {} takeRecords() { return []; } };
Element.prototype.scrollIntoView = function () {};
Element.prototype.scrollTo = function () {} as never;
window.scrollTo = (() => {}) as never;
if (!Element.prototype.hasPointerCapture) {
  Element.prototype.hasPointerCapture = () => false;
  Element.prototype.setPointerCapture = () => {};
  Element.prototype.releasePointerCapture = () => {};
}
if (!(globalThis as { CSS?: unknown }).CSS) (globalThis as unknown as { CSS: unknown }).CSS = {};
const C = (globalThis as unknown as { CSS: { escape?: (s: string) => string } }).CSS;
if (!C.escape) C.escape = (s: string) => s.replace(/[^\w-]/g, (c) => "\\" + c);
URL.createObjectURL ??= () => "blob:x";
URL.revokeObjectURL ??= () => {};

afterEach(() => { cleanup(); localStorage.clear(); sessionStorage.clear(); });
import { configure } from "@testing-library/react";
// 两核沙盒上并行跑时渲染慢：异步查询放宽到 5 秒
configure({ asyncUtilTimeout: 5000 });

// jsdom 的 AbortSignal 与 Node undici 的 Request 不是同一个类：react-router 每次导航都
// new Request(url, { signal })，会抛 TypeError 让导航静默失败并留下未处理的 rejection
// （vitest 因此即便全部用例通过也以 1 退出）。路由表（src/app/App.tsx）没有 loader/action，
// 没有消费者读这个 signal，去掉它不影响被测行为。
import { vi } from "vitest";
vi.stubGlobal("Request", class extends globalThis.Request {
  constructor(input: RequestInfo | URL, init?: RequestInit) { super(input, { ...init, signal: undefined }); }
});

// 菜单 / 对话框的 Radix 实现是懒加载块（首屏瘦身）；测试里先加载好，渲染与线上「已预取」状态一致、保持同步。
import { menuModule } from "@/components/ui/menu";
import { dialogModule } from "@/components/ui/dialog";
await Promise.all([menuModule.load(), dialogModule.load()]);
