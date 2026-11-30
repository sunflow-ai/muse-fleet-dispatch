import type { ComponentProps } from "react";
import { lazyModule } from "./lazy";
import type { DialogImpl, DrawerImpl } from "./dialog-impl";

/** Radix Dialog（焦点陷阱、滚动锁、aria-hidden）单独成块：首屏不需要，空闲预取，打开时渲染。 */
export const dialogModule = lazyModule(() => import("./dialog-impl"));

export function Dialog(p: ComponentProps<typeof DialogImpl>) {
  const m = dialogModule.use(p.open);
  return m ? <m.DialogImpl {...p} /> : null;
}

/** 抽屉（移动端侧栏 / 底部面板）：同一套 Radix Dialog 焦点管理与 Esc，滑入动效。 */
export function Drawer(p: ComponentProps<typeof DrawerImpl>) {
  const m = dialogModule.use(p.open);
  return m ? <m.DrawerImpl {...p} /> : null;
}
