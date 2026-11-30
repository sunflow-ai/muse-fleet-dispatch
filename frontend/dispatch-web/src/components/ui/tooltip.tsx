import * as Tip from "@radix-ui/react-tooltip";
import type { ReactNode } from "react";
import { cn } from "@/lib/util";

/** 统一的 tooltip 浮层（Radix）：深色胶囊 + 可选快捷键，图标按钮 / 状态徽标共用一套视觉。 */
export const tipCls = "z-50 max-w-72 rounded-md bg-fg px-2 py-1 text-body-sm font-medium text-bg shadow-pop origin-[var(--radix-tooltip-content-transform-origin)] data-[state=delayed-open]:animate-[dsp-menu-in_var(--dur-1)_var(--ease-out)]";

export function Tooltip({ content, kbd, children, side, className }: { content: ReactNode; kbd?: string; children: ReactNode; side?: "top" | "bottom" | "left" | "right"; className?: string }) {
  return (
    <Tip.Root>
      <Tip.Trigger asChild>{children}</Tip.Trigger>
      <Tip.Portal>
        <Tip.Content side={side} sideOffset={6} collisionPadding={8} className={cn(tipCls, className)}>
          {content}{kbd ? <kbd className="ml-1.5 inline-flex rounded-[4px] bg-bg/15 px-1 font-mono text-caption font-normal">{kbd}</kbd> : null}
        </Tip.Content>
      </Tip.Portal>
    </Tip.Root>
  );
}
