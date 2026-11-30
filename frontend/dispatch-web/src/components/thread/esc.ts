import { useRef, useEffect } from "react";
import { useUI } from "@/store/ui";
import { toast } from "@/lib/toast";

/**
 * 元素是否「真正可见」：连在文档里、自身（及祖先，浏览器的 checkVisibility 会看祖先）没有
 * display:none / visibility:hidden / opacity:0，有实际尺寸，并且至少有一部分落在视口里。
 * 藏起来的节点、零尺寸的壳、透明层、挪到屏幕外的节点都不算。
 */
export function isShown(el: Element | null | undefined): boolean {
  if (!el || !(el instanceof HTMLElement) || !el.isConnected) return false;
  const cv = (el as HTMLElement & { checkVisibility?: (o?: Record<string, boolean>) => boolean }).checkVisibility;
  if (typeof cv === "function" && !cv.call(el, { checkVisibilityCSS: true, visibilityProperty: true, opacityProperty: true })) return false;
  const cs = getComputedStyle(el);
  if (cs.display === "none" || cs.visibility !== "visible" || cs.opacity === "0") return false;
  const r = el.getBoundingClientRect();
  if (!(r.width > 0 && r.height > 0)) return false;
  const vw = window.innerWidth || document.documentElement.clientWidth, vh = window.innerHeight || document.documentElement.clientHeight;
  if (vw > 0 && vh > 0 && (r.right <= 0 || r.bottom <= 0 || r.left >= vw || r.top >= vh)) return false;
  return true;
}

/**
 * 是不是本应用自己的弹层：在 #root 里，或是 Radix 传送到 body 的内容（id 以 radix- 开头 / 在 popper 壳里）。
 * 浏览器插件、第三方脚本往页面里塞的 role=dialog（翻译、密码管理器、广告拦截提示等）不归我们管，不该挡 ESC。
 */
function ownLayer(el: Element): boolean {
  return !!(el.closest("#root") || el.closest('[id^="radix-"]') || el.closest("[data-radix-popper-content-wrapper]"));
}

/** 弹层是否真的盖在最上面：取它可见部分的中心点做命中测试；浏览器不支持（jsdom）时按「在上面」处理。 */
function onTop(el: HTMLElement): boolean {
  if (typeof document.elementFromPoint !== "function") return true;
  const r = el.getBoundingClientRect();
  const vw = window.innerWidth || 0, vh = window.innerHeight || 0;
  if (!vw || !vh) return true;
  const x = (Math.max(r.left, 0) + Math.min(r.right, vw)) / 2, y = (Math.max(r.top, 0) + Math.min(r.bottom, vh)) / 2;
  const hit = document.elementFromPoint(x, y);
  return !hit || el.contains(hit);
}

/** 给提示用的短描述：role + aria-label / id，便于定位到底是哪个元素。 */
function describe(el: Element, fallback: string): string {
  const name = el.getAttribute("aria-label") || el.getAttribute("aria-labelledby") && document.getElementById(el.getAttribute("aria-labelledby") as string)?.textContent?.trim() || el.id || "";
  return name ? `${fallback}「${name.slice(0, 24)}」` : fallback;
}

/**
 * ESC 的拦路者检测：只认本应用自己的、真正可见并且盖在最上面的弹窗/菜单/浮层。
 * - data-state="closed" 的一律不算（Radix 关闭动画/残留壳）；
 * - 没有 data-state 的（如 Preview 的 role=dialog）按可见性判断；
 * - 有 data-state 且非 closed 的，也必须真的可见才算（藏着的节点不拦）；
 * - 不在 #root / Radix 传送门里的（浏览器插件等注入的）不算；
 * - 被别的层盖住、透明、挪到屏幕外的不算。
 * 返回拦路者描述（用于提示），没有返回 null。
 */
export function escBlocker(): string | null {
  for (const el of document.querySelectorAll('[role="dialog"],[role="alertdialog"],[role="menu"],[role="listbox"]')) {
    if (el.getAttribute("data-state") === "closed" || !ownLayer(el) || !isShown(el) || !onTop(el as HTMLElement)) continue;
    return describe(el, `${el.getAttribute("role")}（弹窗/菜单开着）`);
  }
  for (const w of document.querySelectorAll("[data-radix-popper-content-wrapper]")) {
    const c = w.firstElementChild;
    if (!c || c.getAttribute("data-state") === "closed" || !isShown(c)) continue;
    return describe(c, "浮层（菜单/提示开着）");
  }
  return null;
}

/**
 * ESC 开关实时视口：在会话页/新会话页常驻监听，按一下开、再按一下关。
 * 输入框里打字时不触发；有可见的弹窗/菜单/下拉时 ESC 先关它们，不动视口。
 */
export function useEscViewportToggle(toggle: () => void) {
  const ref = useRef(toggle);
  ref.current = toggle;
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.repeat || e.defaultPrevented) return;
      // 专注模式下 ESC 先退出专注（Shell 的处理器负责），不顺手把视口弹出来
      if (useUI.getState().focus) return;
      const t = e.target as HTMLElement | null;
      if (t && (t instanceof HTMLInputElement || t instanceof HTMLTextAreaElement || t instanceof HTMLSelectElement || t.isContentEditable)) return;
      const blocker = escBlocker();
      if (blocker) {
        // 诊断提示：被拦时冒一条，免得「按了没反应」无从定位（同 id 合并，连按不刷屏）
        toast.message(`ESC 未打开视口：被${blocker}拦截`, { id: "esc-blocked" });
        return;
      }
      e.preventDefault();
      ref.current();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
}
