import { cva, type VariantProps } from "class-variance-authority";
import { forwardRef, type ButtonHTMLAttributes, type ReactNode } from "react";
import { cn } from "@/lib/util";
import { Tooltip } from "./tooltip";

/* 按钮（shadcn/ui 变体命名 + Radix Themes 尺寸阶梯）：高度 28 / 32 / 40，图标 16，按下 1px 下沉反馈。 */
export const buttonCls = cva(
  "tap relative inline-flex items-center justify-center gap-1.5 whitespace-nowrap rounded-lg text-body font-medium select-none outline-none transition-[background-color,border-color,color,box-shadow,opacity,transform] duration-[var(--dur-1)] ease-out focus-visible:shadow-[var(--ring)] focus-visible:outline-none active:translate-y-px disabled:pointer-events-none disabled:opacity-45 [&_svg]:size-4 [&_svg]:shrink-0",
  {
    variants: {
      v: {
        default: "border border-line-2 bg-panel text-fg shadow-xs hover:border-line-strong hover:bg-hover",
        primary: "bg-accent text-accent-fg shadow-sm hover:bg-accent-hover",
        ghost: "text-fg-2 hover:bg-hover hover:text-fg data-[state=open]:bg-hover",
        danger: "border border-line-2 bg-panel text-bad-ink shadow-xs hover:border-bad/40 hover:bg-bad-soft",
        dangerSolid: "bg-bad text-bad-fg shadow-sm hover:opacity-90",
        subtle: "bg-active/70 text-fg-2 hover:bg-active hover:text-fg",
      },
      s: { sm: "h-7 rounded-md px-2.5 text-body-sm", md: "h-8 px-3", lg: "h-10 px-4 text-body-lg", icon: "size-8", iconSm: "size-7 rounded-md" },
    },
    defaultVariants: { v: "default", s: "md" },
  },
);

export type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & VariantProps<typeof buttonCls>;
export const Button = forwardRef<HTMLButtonElement, ButtonProps>(({ className, v, s, type = "button", ...p }, ref) => (
  <button ref={ref} type={type} className={cn(buttonCls({ v, s }), className)} {...p} />
));
Button.displayName = "Button";

/** 图标按钮：必须有 label（同时做 aria-label 与 tooltip）。 */
export const IconBtn = forwardRef<HTMLButtonElement, ButtonProps & { label: string; kbd?: string; children: ReactNode }>(
  ({ label, kbd, s = "icon", v = "ghost", children, ...p }, ref) => (
    <Tooltip content={label} kbd={kbd}>
      <Button ref={ref} v={v} s={s} aria-label={label} {...p}>{children}</Button>
    </Tooltip>
  ),
);
IconBtn.displayName = "IconBtn";
