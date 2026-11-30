import { useUI } from "@/store/ui";
import { cn } from "@/lib/util";
import { Tooltip } from "@/components/ui/tooltip";

const L = {
  sse: { t: "实时", c: "bg-dot-ok", d: "SSE 实时推送：事件秒级到达" },
  poll: { t: "长轮询", c: "bg-dot-warn", d: "SSE 不可用，已降级为长轮询（每 5 分钟重试 SSE）" },
  connecting: { t: "连接中", c: "bg-faint anim-pulse", d: "正在建立实时连接" },
  reconnecting: { t: "重连中", c: "bg-dot-warn anim-pulse", d: "连接断开，正在自动重连；恢复后自动补齐离线期间的事件" },
  offline: { t: "离线", c: "bg-dot-bad", d: "连不上服务器；网络恢复后自动重连并补齐" },
} as const;

export function ConnBadge({ compact }: { compact?: boolean }) {
  const c = useUI((s) => s.conn);
  const x = L[c.mode];
  return (
    <Tooltip content={<>{x.d}{c.detail ? <div className="opacity-75">{c.detail}</div> : null}</>}>
      <span role="status" aria-live="polite" aria-label={`连接状态：${x.t}${c.detail ? "（" + c.detail + "）" : ""}`} data-conn={c.mode} tabIndex={0}
        className={cn("inline-flex h-6 shrink-0 items-center gap-1.5 rounded-full text-caption font-medium text-muted outline-none focus-visible:shadow-[var(--ring)]", compact ? "justify-center px-1.5" : "border border-line-2 bg-panel px-2 shadow-xs")}>
        <span className={cn("size-1.5 rounded-full", x.c, c.mode === "sse" && "shadow-[0_0_0_3px_color-mix(in_srgb,var(--dot-ok)_22%,transparent)]")} />{compact ? null : x.t}
      </span>
    </Tooltip>
  );
}
