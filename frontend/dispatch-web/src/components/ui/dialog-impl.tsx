// Radix Dialog 实现（懒加载块）；对外 API 在 ./dialog。
import * as D from "@radix-ui/react-dialog";
import { X } from "lucide-react";
import type { ReactNode } from "react";
import { cn } from "@/lib/util";

const overlayCls = "fixed inset-0 z-50 bg-[var(--overlay)] backdrop-blur-[2px] data-[state=open]:animate-[dsp-fade-in_var(--dur-2)_var(--ease-out)] data-[state=closed]:animate-[dsp-fade-out_var(--dur-1)_ease-in]";

export function DialogImpl({ open, onOpenChange, title, desc, children, wide, className, motion = true }: {
  open: boolean; onOpenChange: (v: boolean) => void; title: ReactNode; desc?: ReactNode; children: ReactNode; wide?: boolean; className?: string;
  /** false = 不播缩放动效（如 ⌘K 顶部面板：位置靠上，只统一视觉令牌）。 */
  motion?: boolean;
}) {
  return (
    <D.Root open={open} onOpenChange={onOpenChange}>
      <D.Portal>
        <D.Overlay className={overlayCls} />
        <D.Content
          className={cn("fixed top-1/2 left-1/2 z-50 max-h-[88vh] w-[calc(100vw-24px)] -translate-x-1/2 -translate-y-1/2 overflow-auto rounded-2xl border border-line bg-panel p-5 shadow-pop outline-none scroll-thin sm:p-6",
            motion && "data-[state=open]:animate-[dsp-pop-in_var(--dur-2)_var(--ease-out)] data-[state=closed]:animate-[dsp-pop-out_var(--dur-1)_ease-in]",
            wide ? "max-w-2xl" : "max-w-md", className)}
        >
          <div className="mb-4 flex items-start gap-3">
            <div className="min-w-0 flex-1">
              <D.Title className="text-title font-semibold tracking-tight">{title}</D.Title>
              {desc ? <D.Description className="mt-1 text-body whitespace-pre-line text-muted">{desc}</D.Description> : <D.Description className="sr-only">对话框</D.Description>}
            </div>
            <D.Close className="tap -m-1.5 inline-flex size-8 shrink-0 items-center justify-center rounded-lg text-muted transition-colors duration-[var(--dur-1)] hover:bg-hover hover:text-fg focus-visible:shadow-[var(--ring)] focus-visible:outline-none" aria-label="关闭"><X className="size-4" /></D.Close>
          </div>
          {children}
        </D.Content>
      </D.Portal>
    </D.Root>
  );
}

/** 抽屉（移动端侧栏 / 底部面板）：同一套 Radix Dialog 焦点管理与 Esc，滑入动效。 */
export function DrawerImpl({ open, onOpenChange, title, side = "left", children, className }: {
  open: boolean; onOpenChange: (v: boolean) => void; title: string; side?: "left" | "bottom"; children: ReactNode; className?: string;
}) {
  return (
    <D.Root open={open} onOpenChange={onOpenChange}>
      <D.Portal>
        <D.Overlay className={overlayCls} />
        <D.Content aria-describedby={undefined}
          className={cn("fixed z-50 flex flex-col bg-panel shadow-pop outline-none",
            side === "left"
              ? "inset-y-0 left-0 w-[min(320px,86vw)] border-r border-line safe-t data-[state=open]:animate-[dsp-drawer-in_var(--dur-3)_var(--ease-out)] data-[state=closed]:animate-[dsp-drawer-out_var(--dur-2)_ease-in]"
              : "inset-x-0 bottom-0 max-h-[85vh] rounded-t-2xl border-t border-line safe-b data-[state=open]:animate-[dsp-sheet-in_var(--dur-3)_var(--ease-out)] data-[state=closed]:animate-[dsp-sheet-out_var(--dur-2)_ease-in]",
            className)}>
          <D.Title className="sr-only">{title}</D.Title>
          {side === "bottom" ? <span aria-hidden className="mx-auto mt-2 mb-1 h-1 w-9 shrink-0 rounded-full bg-line-2" /> : null}
          {children}
        </D.Content>
      </D.Portal>
    </D.Root>
  );
}
