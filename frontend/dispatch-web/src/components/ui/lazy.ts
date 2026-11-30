// 首屏瘦身：重的交互件（Radix 菜单 / 对话框、TanStack Virtual）不进入口块。
// 页面空闲时预取（Root 里 requestIdleCallback），用户真正点开时通常已就绪；没就绪时首次打开晚几十毫秒。
import { useEffect, useState } from "react";

export function lazyModule<T>(loader: () => Promise<T>) {
  let mod: T | null = null;
  let p: Promise<T> | null = null;
  const load = (): Promise<T> => (p ??= loader().then((m) => (mod = m)));
  function use(enabled = true): T | null {
    const [m, set] = useState<T | null>(mod);
    useEffect(() => {
      if (m || !enabled) return;
      let live = true;
      void load().then((x) => { if (live) set(x); });
      return () => { live = false; };
    }, [m, enabled]);
    return m ?? mod;
  }
  return { load, use, get: () => mod };
}
