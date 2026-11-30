import { cva, type VariantProps } from "class-variance-authority";
import { forwardRef, type InputHTMLAttributes, type ReactNode } from "react";
import { Search } from "lucide-react";
import { cn } from "@/lib/util";

/* 输入框：聚焦时描边转强调色 + 3px 柔光环（Radix Themes / Vercel 同款），不跳尺寸。 */
export const inputCls = cva(
  "w-full min-w-0 rounded-lg border border-line-2 bg-panel text-fg shadow-xs outline-none transition-[border-color,box-shadow] duration-[var(--dur-1)] placeholder:text-faint hover:border-line-strong focus:border-accent focus:shadow-[0_0_0_3px_color-mix(in_srgb,var(--accent)_18%,transparent)] disabled:cursor-not-allowed disabled:opacity-50",
  { variants: { s: { sm: "h-7 px-2 text-body", md: "h-8 px-2.5 text-body", lg: "h-10 px-3 text-body-lg" } }, defaultVariants: { s: "md" } },
);

export type InputProps = InputHTMLAttributes<HTMLInputElement> & VariantProps<typeof inputCls>;
export const Input = forwardRef<HTMLInputElement, InputProps>(({ className, s, ...p }, ref) => (
  <input ref={ref} className={cn(inputCls({ s }), className)} {...p} />
));
Input.displayName = "Input";

/** 带放大镜与可选快捷键提示的搜索框（整块 label 可点）。 */
export const SearchField = forwardRef<HTMLInputElement, InputHTMLAttributes<HTMLInputElement> & { s?: "sm" | "md"; hint?: ReactNode; wrapClassName?: string }>(
  ({ s = "md", hint, wrapClassName, className, ...p }, ref) => (
    <label className={cn("group/search flex min-w-0 items-center gap-2 rounded-lg border border-line-2 bg-panel px-2.5 shadow-xs transition-[border-color,box-shadow] duration-[var(--dur-1)] hover:border-line-strong focus-within:border-accent focus-within:shadow-[0_0_0_3px_color-mix(in_srgb,var(--accent)_18%,transparent)]",
      s === "sm" ? "h-7" : "h-8", wrapClassName)}>
      <Search className="size-3.5 shrink-0 text-faint" aria-hidden />
      <input ref={ref} className={cn("h-full min-w-0 flex-1 bg-transparent text-body outline-none placeholder:text-faint", className)} {...p} />
      {hint}
    </label>
  ),
);
SearchField.displayName = "SearchField";
