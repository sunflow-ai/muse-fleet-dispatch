import type { ReactNode } from "react";
import { cn } from "@/lib/util";
import { lazyModule } from "./lazy";

export interface MenuItem { label: string; icon?: ReactNode; onSelect: () => void; danger?: boolean; hidden?: boolean; kbd?: string }

/* 下拉菜单与右键菜单共用同一套浮层样式（海拔/圆角/动效/行高只有一份，不许分叉）。Raycast / Linear 式：行高 32、圆角 6、内边距 4。 */
export const menuContentCls = "z-50 min-w-52 rounded-xl border border-line bg-panel p-1 shadow-pop data-[state=open]:animate-[dsp-menu-in_var(--dur-1)_var(--ease-out)] data-[state=closed]:animate-[dsp-menu-out_90ms_ease-in]";
export const menuSepCls = "-mx-1 my-1 h-px bg-line";
export const menuItemCls = (danger?: boolean) => cn(
  "tap flex h-8 cursor-default items-center gap-2.5 rounded-md px-2 text-body text-fg-2 outline-none select-none data-[highlighted]:bg-hover data-[highlighted]:text-fg [&_svg]:size-4 [&_svg]:shrink-0 [&_svg]:text-muted",
  danger && "text-bad-ink data-[highlighted]:bg-bad-soft data-[highlighted]:text-bad-ink [&_svg]:text-bad-ink",
);

/** Radix 菜单实现单独成块（≈60KB 源码），空闲预取；加载前触发器照常渲染。 */
export const menuModule = lazyModule(() => import("./menu-impl"));

export function Menu(p: { trigger: ReactNode; items: (MenuItem | "sep")[]; align?: "start" | "end" }) {
  const m = menuModule.use();
  return m ? <m.MenuImpl {...p} /> : <>{p.trigger}</>;
}

/** 右键上下文菜单：与 ⋯ 下拉菜单同一组操作项、同一套视觉。包住整行即可（移动端不触发，长按/左滑保持现状）。 */
export function RowContextMenu(p: { items: (MenuItem | "sep")[]; children: ReactNode }) {
  const m = menuModule.use();
  return m ? <m.RowContextMenuImpl {...p} /> : <>{p.children}</>;
}
