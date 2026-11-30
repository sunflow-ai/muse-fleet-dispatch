import { useMemo, type ReactNode, type RefObject } from "react";
import { useVirtualizer } from "@tanstack/react-virtual";
import type { ThreadRow } from "@/lib/types";
import type { Sec } from "./SessionList";

type VItem = { k: string; head: Sec } | { k: string; row: ThreadRow; av: boolean };

/** 虚拟滚动版会话列表（TanStack Virtual）：分组标题与行拍平成一维，动态测高（行高随预览/徽标略有差异），只渲染可见区 ± overscan。 */
export function VirtualRows({ scroller, secs, closed, render, head }: { scroller: RefObject<HTMLDivElement | null>; secs: Sec[]; closed: Set<string>; render: (r: ThreadRow, av: boolean) => ReactNode; head: (g: Sec) => ReactNode }) {
  const flat = useMemo(() => {
    const out: VItem[] = [];
    for (const g of secs) {
      out.push({ k: "h:" + g.id, head: g });
      if (!closed.has(g.id)) for (const r of g.rows) out.push({ k: r.thread_id, row: r, av: g.av });
    }
    return out;
  }, [secs, closed]);
  const v = useVirtualizer({ count: flat.length, getScrollElement: () => scroller.current, estimateSize: (i) => ("head" in (flat[i] as VItem) ? 32 : 60), overscan: 10, initialRect: { width: 320, height: 800 }, getItemKey: (i) => (flat[i] as VItem).k });
  return (
    <div className="relative w-full" style={{ height: v.getTotalSize() }}>
      {v.getVirtualItems().map((vi) => {
        const it = flat[vi.index] as VItem;
        return (
          <div key={vi.key} data-index={vi.index} ref={v.measureElement} className="absolute top-0 left-0 w-full" style={{ transform: `translateY(${vi.start}px)` }}>
            {"head" in it ? head(it.head) : render(it.row, it.av)}
          </div>
        );
      })}
    </div>
  );
}
