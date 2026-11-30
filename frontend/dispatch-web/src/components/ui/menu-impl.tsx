import * as M from "@radix-ui/react-dropdown-menu";
import * as CM from "@radix-ui/react-context-menu";
import type { ReactNode } from "react";
import { cn } from "@/lib/util";

import type { MenuItem } from "./menu";

// Radix 实现（懒加载块）；对外 API 与样式常量在 ./menu。
import { menuContentCls, menuItemCls, menuSepCls } from "./menu";

function itemBody(i: MenuItem) {
  return <>{i.icon}<span className="flex-1 truncate">{i.label}</span>{i.kbd ? <span className="ml-3 font-mono text-caption text-faint">{i.kbd}</span> : null}</>;
}

export function MenuImpl({ trigger, items, align = "end" }: { trigger: ReactNode; items: (MenuItem | "sep")[]; align?: "start" | "end" }) {
  const shown = items.filter((i) => i === "sep" || !i.hidden);
  return (
    <M.Root>
      <M.Trigger asChild>{trigger}</M.Trigger>
      <M.Portal>
        <M.Content align={align} sideOffset={6} collisionPadding={8} className={cn(menuContentCls, "origin-[var(--radix-dropdown-menu-content-transform-origin)]")}>
          {shown.map((i, n) => i === "sep" ? <M.Separator key={"s" + n} className={menuSepCls} /> : (
            <M.Item key={i.label} onSelect={i.onSelect} className={menuItemCls(i.danger)}>{itemBody(i)}</M.Item>
          ))}
        </M.Content>
      </M.Portal>
    </M.Root>
  );
}

/** 右键上下文菜单：与 ⋯ 下拉菜单同一组操作项、同一套视觉。包住整行即可（移动端不触发，长按/左滑保持现状）。 */
export function RowContextMenuImpl({ items, children }: { items: (MenuItem | "sep")[]; children: ReactNode }) {
  const shown = items.filter((i) => i === "sep" || !i.hidden);
  if (!shown.length) return <>{children}</>;
  return (
    <CM.Root>
      <CM.Trigger asChild>{children}</CM.Trigger>
      <CM.Portal>
        <CM.Content collisionPadding={8} className={cn(menuContentCls, "origin-[var(--radix-context-menu-content-transform-origin)]")}>
          {shown.map((i, n) => i === "sep" ? <CM.Separator key={"s" + n} className={menuSepCls} /> : (
            <CM.Item key={i.label} onSelect={i.onSelect} className={menuItemCls(i.danger)}>{itemBody(i)}</CM.Item>
          ))}
        </CM.Content>
      </CM.Portal>
    </CM.Root>
  );
}
