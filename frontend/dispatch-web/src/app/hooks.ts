import { useEffect, useRef, useSyncExternalStore } from "react";
import { typingIn } from "@/lib/util";

export function useMedia(q: string): boolean {
  return useSyncExternalStore(
    (cb) => { const m = matchMedia(q); m.addEventListener("change", cb); return () => m.removeEventListener("change", cb); },
    () => matchMedia(q).matches,
    () => false,
  );
}

/** 键盘不遮挡输入框：把可视视口高度写进 --app-h（iOS Safari 弹键盘时 100dvh 不变）。 */
export function useViewportHeight() {
  useEffect(() => {
    const vv = window.visualViewport;
    if (!vv) return;
    const set = () => document.documentElement.style.setProperty("--app-h", Math.round(vv.height) + "px");
    set();
    vv.addEventListener("resize", set);
    return () => vv.removeEventListener("resize", set);
  }, []);
}

export type KeyMap = Record<string, (e: KeyboardEvent) => void>;
/** 全局快捷键：单键（n j k t r / ? [ ]）、组合（mod+k）、两键序列（g o）。输入框里不触发（mod 组合除外）。
 *  监听只注册一次，键位表放 ref：路由 / 数据变化重建键位表时，两键序列按到一半也不会被打断。 */
export function useHotkeys(map: KeyMap) {
  const ref = useRef(map);
  ref.current = map;
  useEffect(() => {
    let prefix = "";
    let t: ReturnType<typeof setTimeout> | undefined;
    const on = (e: KeyboardEvent) => {
      const m = ref.current;
      const mod = e.metaKey || e.ctrlKey;
      if (mod && e.key.toLowerCase() === "k") { e.preventDefault(); m["mod+k"]?.(e); return; }
      if (mod || e.altKey || typingIn(e.target) || e.defaultPrevented) return;
      if (document.querySelector("[role=dialog][data-state=open]")) return;
      const k = e.key;
      if (e.shiftKey && !mod && !e.altKey) {
        const f = m["shift+" + k];
        if (f) { e.preventDefault(); f(e); return; }
      }
      if (prefix) {
        const f = m[prefix + " " + k];
        prefix = "";
        clearTimeout(t);
        if (f) { e.preventDefault(); f(e); }
        return;
      }
      if (Object.keys(m).some((x) => x.startsWith(k + " "))) { prefix = k; t = setTimeout(() => { prefix = ""; }, 1200); return; }
      const f = m[k];
      if (f) { e.preventDefault(); f(e); }
    };
    window.addEventListener("keydown", on);
    return () => { window.removeEventListener("keydown", on); clearTimeout(t); };
  }, []);
}
