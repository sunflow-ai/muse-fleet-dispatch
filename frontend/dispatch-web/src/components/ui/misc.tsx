import { cva } from "class-variance-authority";
import type { ReactNode } from "react";
import { cn, hueOf, initials } from "@/lib/util";
import type { Dot as DotT } from "@/lib/machine";

/* 状态圆点：颜色只表达状态；运行中用一圈淡出光环（.dot-live），不整颗闪烁。 */
const DOT: Record<string, string> = {
  run: "bg-dot-run", ok: "bg-dot-ok", poll: "bg-dot-ok/50 ring-1 ring-dot-ok/70", idle: "bg-faint", stale: "bg-dot-warn", off: "bg-line-strong",
  running: "bg-dot-run", queued: "bg-dot-warn", done: "bg-dot-ok", failed: "bg-dot-bad", cancelled: "bg-faint", awaiting: "bg-accent",
};
export function Dot({ s, pulse, className }: { s: DotT | string; pulse?: boolean; className?: string }) {
  return <span aria-hidden className={cn("inline-block size-2 shrink-0 rounded-full", DOT[s] ?? "bg-faint", pulse && "dot-live", className)} />;
}

const SZ = { xs: "size-5 text-[10px]", sm: "size-6 text-caption", md: "size-8 text-body-sm", lg: "size-10 text-body-lg", xl: "size-14 text-headline" };
/** 机器头像：按 id 哈希出稳定色相（与 ui3 同算法）+ 首字（别名优先）；右下角状态点。柔和渐变 + 内描边，深浅色都不刺眼。 */
export function Avatar({ id, name, size = "md", st, kind }: { id: string; name: string; size?: keyof typeof SZ; st?: DotT | null; kind?: "me" | "hark" }) {
  const h = hueOf(id || "?");
  const style = kind ? undefined : { backgroundImage: `linear-gradient(140deg, oklch(0.6 0.13 ${h}), oklch(0.48 0.13 ${h}))` };
  return (
    <span aria-hidden className={cn("relative inline-flex shrink-0 select-none items-center justify-center rounded-full font-semibold text-white shadow-[inset_0_0_0_1px_rgb(255_255_255/0.14)]", SZ[size],
      kind === "me" && "bg-me text-me-fg", kind === "hark" && "bg-hark")} style={style}>
      {kind === "me" ? "我" : kind === "hark" ? "H" : initials(name || id)}
      {st ? <span className="absolute -right-0.5 -bottom-0.5 rounded-full border-2 border-panel"><Dot s={st} pulse={st === "run"} className="block size-2" /></span> : null}
    </span>
  );
}

export function Kbd({ children, className }: { children: ReactNode; className?: string }) {
  return <kbd className={cn("inline-flex h-5 min-w-5 items-center justify-center rounded-[5px] border border-line-2 border-b-2 bg-panel px-1 font-mono text-caption leading-none text-muted", className)}>{children}</kbd>;
}

export function Skel({ className }: { className?: string }) {
  return <div aria-hidden className={cn("sk", className)} />;
}

export function Spinner({ className }: { className?: string }) {
  return <span role="status" aria-label="加载中" className={cn("inline-block size-4 animate-spin rounded-full border-2 border-line-2 border-t-accent", className)} />;
}

/** 空状态（Linear 式）：浅色图标底座 + 标题 + 说明 + 主操作。 */
export function Empty({ icon, title, sub, action, className }: { icon?: ReactNode; title: string; sub?: ReactNode; action?: ReactNode; className?: string }) {
  return (
    <div className={cn("flex flex-col items-center justify-center gap-1.5 px-6 py-12 text-center", className)}>
      {icon ? <div className="mb-2 inline-flex size-11 items-center justify-center rounded-xl border border-line bg-panel text-muted shadow-xs [&_svg]:size-5">{icon}</div> : null}
      <div className="text-title font-semibold text-fg">{title}</div>
      {sub ? <div className="max-w-sm text-body text-muted">{sub}</div> : null}
      {action ? <div className="mt-3">{action}</div> : null}
    </div>
  );
}

/* 徽标（cva）：soft 底 + ink 字，高 20；状态名与语义色一一对应。 */
export const pillCls = cva("inline-flex h-5 items-center gap-1 rounded-full px-2 text-caption font-medium whitespace-nowrap", {
  variants: {
    tone: {
      running: "bg-run-soft text-run-ink", queued: "bg-warn-soft text-warn-ink", done: "bg-ok-soft text-ok-ink", failed: "bg-bad-soft text-bad-ink",
      cancelled: "bg-active text-muted", awaiting: "bg-accent-soft text-accent-ink", closed: "bg-active text-muted", hark: "bg-hark-soft text-hark-ink",
      info: "bg-active text-fg-2", warn: "bg-warn-soft text-warn-ink", ok: "bg-ok-soft text-ok-ink", bad: "bg-bad-soft text-bad-ink", run: "bg-run-soft text-run-ink",
    },
  },
  defaultVariants: { tone: "info" },
});
type Tone = NonNullable<Parameters<typeof pillCls>[0]>["tone"];
export const STATUS: Record<string, string> = { queued: "待收取", running: "执行中", done: "已完成", failed: "失败", cancelled: "已取消" };
export function Pill({ tone, children, className }: { tone: string; children: ReactNode; className?: string }) {
  const t = (tone in TONES ? tone : "info") as Tone;
  return <span className={cn(pillCls({ tone: t }), className)}>{children}</span>;
}
const TONES: Record<string, 1> = { running: 1, queued: 1, done: 1, failed: 1, cancelled: 1, awaiting: 1, closed: 1, hark: 1, info: 1, warn: 1, ok: 1, bad: 1, run: 1 };

/** 卡片：1px 描边 + 轻阴影；interactive 时 hover 抬升描边。 */
export const cardCls = cva("rounded-xl border border-line bg-panel", {
  variants: {
    interactive: { true: "tap transition-[border-color,background-color,box-shadow] duration-[var(--dur-1)] hover:border-line-2 hover:shadow-card focus-visible:shadow-[var(--ring)] outline-none", false: "" },
    elevated: { true: "shadow-card", false: "shadow-xs" },
  },
  defaultVariants: { interactive: false, elevated: false },
});

/** 分组标题（列表 / 总览区块共用） */
export function SectionLabel({ children, className, extra }: { children: ReactNode; className?: string; extra?: ReactNode }) {
  return <h2 className={cn("mb-2 flex items-center gap-2 text-body-sm font-semibold text-muted", className)}><span className="min-w-0 flex-1 truncate">{children}</span>{extra}</h2>;
}
