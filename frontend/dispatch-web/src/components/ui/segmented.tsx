import type { ReactNode } from "react";
import { cn } from "@/lib/util";

/** 分段控件（Radix Themes SegmentedControl 的视觉；语义用 role=tablist/tab + aria-selected，方向键切换）。 */
export function Segmented<T extends string>({ value, onChange, items, label, className, size = "sm" }: {
  value: T; onChange: (v: T) => void; items: { value: T; label: ReactNode; title?: string }[]; label: string; className?: string; size?: "xs" | "sm";
}) {
  const move = (d: number) => {
    const i = items.findIndex((x) => x.value === value);
    const n = items[(i + d + items.length) % items.length];
    if (n) onChange(n.value);
  };
  return (
    <div role="tablist" aria-label={label} className={cn("inline-flex items-center rounded-lg bg-active/70 p-0.5", className)}
      onKeyDown={(e) => { if (e.key === "ArrowRight") { e.preventDefault(); move(1); } else if (e.key === "ArrowLeft") { e.preventDefault(); move(-1); } }}>
      {items.map((it) => {
        const on = it.value === value;
        return (
          <button key={it.value} type="button" role="tab" aria-selected={on} tabIndex={on ? 0 : -1} title={it.title} onClick={() => onChange(it.value)}
            className={cn("tap inline-flex items-center justify-center gap-1 rounded-md font-medium whitespace-nowrap outline-none transition-[background-color,color,box-shadow] duration-[var(--dur-1)] focus-visible:shadow-[var(--ring)]",
              size === "xs" ? "h-5 px-1.5 text-caption" : "h-6 px-2 text-body-sm",
              on ? "bg-panel text-fg shadow-sm" : "text-muted hover:text-fg")}>
            {it.label}
          </button>
        );
      })}
    </div>
  );
}
