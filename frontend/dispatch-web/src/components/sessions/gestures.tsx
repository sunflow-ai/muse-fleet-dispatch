// 触屏手势：会话行左滑露出操作；列表顶部下拉刷新。只响应 touch，不影响鼠标。
import { useRef, useState, type CSSProperties, type MouseEvent, type RefObject, type TouchEvent } from "react";
import { Loader2, ArrowDown } from "lucide-react";

const OPEN_W = 192;

export function useSwipe() {
  const [dx, setDx] = useState(0);
  const [open, setOpen] = useState(false);
  const s = useRef<{ x: number; y: number; base: number; lock: "h" | "v" | null; moved: boolean } | null>(null);
  const bind = {
    onTouchStart: (e: TouchEvent) => { const t = e.touches[0]; if (t) s.current = { x: t.clientX, y: t.clientY, base: open ? -OPEN_W : 0, lock: null, moved: false }; },
    onTouchMove: (e: TouchEvent) => {
      const c = s.current; const t = e.touches[0];
      if (!c || !t) return;
      const mx = t.clientX - c.x, my = t.clientY - c.y;
      if (!c.lock && (Math.abs(mx) > 8 || Math.abs(my) > 8)) c.lock = Math.abs(mx) > Math.abs(my) ? "h" : "v";
      if (c.lock !== "h") return;
      c.moved = true;
      setDx(Math.max(-OPEN_W - 24, Math.min(0, c.base + mx)));
    },
    onTouchEnd: () => {
      const c = s.current;
      if (c?.lock === "h") { const o = dx < -OPEN_W / 3; setOpen(o); setDx(o ? -OPEN_W : 0); }
      if (s.current) s.current.lock = null;
    },
  };
  return {
    bind, open,
    style: { transform: dx ? `translateX(${dx}px)` : undefined, transition: s.current?.lock === "h" ? "none" : "transform .18s ease" } as CSSProperties,
    close: () => { setOpen(false); setDx(0); },
    /** 刚滑过或已展开时点一下只是收起，不打开会话 */
    guard: (e: MouseEvent) => { if (open || s.current?.moved) { e.preventDefault(); if (s.current) s.current.moved = false; setOpen(false); setDx(0); } },
  };
}

export function usePullRefresh(ref: RefObject<HTMLElement | null>, onRefresh: () => Promise<unknown> | void) {
  const [dy, setDy] = useState(0);
  const [busy, setBusy] = useState(false);
  const start = useRef<number | null>(null);
  const bind = {
    onTouchStart: (e: TouchEvent) => { start.current = (ref.current?.scrollTop ?? 1) <= 0 && e.touches[0] ? e.touches[0].clientY : null; },
    onTouchMove: (e: TouchEvent) => {
      if (start.current == null || busy || !e.touches[0]) return;
      const d = e.touches[0].clientY - start.current;
      setDy(d > 0 ? Math.min(96, d * 0.5) : 0);
    },
    onTouchEnd: async () => {
      if (start.current == null) return;
      start.current = null;
      if (dy >= 56) {
        setBusy(true);
        setDy(48);
        try { await onRefresh(); } finally { setBusy(false); setDy(0); }
      } else setDy(0);
    },
  };
  const indicator = dy > 0 || busy ? (
    <div className="flex items-center justify-center overflow-hidden text-body-sm text-muted" style={{ height: dy }} role="status" aria-label={busy ? "正在刷新" : "下拉刷新"}>
      {busy ? <Loader2 className="size-4 animate-spin" /> : <span className="flex items-center gap-1"><ArrowDown className="size-3.5" style={{ transform: dy >= 56 ? "rotate(180deg)" : undefined }} />{dy >= 56 ? "松开刷新" : "下拉刷新"}</span>}
    </div>
  ) : null;
  return { bind, indicator, busy };
}
