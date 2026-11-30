// InstaBox 舰队区（Overview 首页）：每台盒子一张卡，本轮进度条，冷却中 / 即将到顶的排前面。
// 数据来自 GET /api/v1/dispatch/instabox（服务端已排好序）；登录态走 daemon /api/status，绝不调 /api/accounts。
// 本区任何失败都只在本区显示（错误框 / 空状态），绝不拖垮整个 Overview。
import { AlertTriangle, RefreshCw } from "lucide-react";
import { useInstaboxFleet } from "@/data/queries";
import type { InstaboxAccount, InstaboxBox } from "@/lib/types";
import { cn } from "@/lib/util";
import { Button } from "@/components/ui/button";
import { cardCls, Dot, Pill, SectionLabel, Skel } from "@/components/ui/misc";

/** 秒数 → 中文时长（剩余 / 冷却倒计时用；分钟向上取整，避免剩 59 秒显示 0 分钟）。 */
export function fmtDur(sec: number | null | undefined): string {
  if (sec == null || !Number.isFinite(sec)) return "—";
  const s = Math.max(0, Math.round(sec));
  if (s < 60) return `${s} 秒`;
  if (s < 3600) return `${Math.ceil(s / 60)} 分钟`;
  if (s < 86400) {
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    return m ? `${h} 小时 ${m} 分` : `${h} 小时`;
  }
  return `${Math.floor(s / 86400)} 天`;
}

const PILL: Record<string, string> = { running: "run", cooling: "bad", paused: "warn", unknown: "info" };

/** 进度条颜色按剩余时间走：不足 10 分钟红、不足 30 分钟黄，其余绿。 */
function barTone(remaining: number | null): string {
  if (remaining == null) return "bg-dot-run";
  if (remaining < 600) return "bg-dot-bad";
  if (remaining < 1800) return "bg-dot-warn";
  return "bg-dot-run";
}

function AccountChip({ a }: { a: InstaboxAccount }) {
  const dot = !a.ok ? "idle" : a.logged_in ? "ok" : "failed";
  const label = !a.ok ? "不可达" : a.logged_in ? "已登录" : "已登出";
  return (
    <span className="inline-flex items-center gap-1.5 rounded-md bg-active px-2 py-1 text-caption text-fg-2" title={`${a.id}：${label}`}>
      <Dot s={dot} />
      <span className="truncate">{a.id}</span>
      <span className="text-faint">{label}</span>
    </span>
  );
}

function BoxCard({ b }: { b: InstaboxBox }) {
  return (
    <div data-testid="fleet-box" data-box-id={b.id} className={cn(cardCls(), "min-w-0 p-3.5")}>
      <div className="flex min-w-0 items-center gap-2">
        <span className="min-w-0 flex-1 truncate text-body-lg font-medium" title={b.id}>{b.id}</span>
        <Pill tone={PILL[b.state] ?? "info"}>{b.state_label}</Pill>
      </div>
      {b.state === "running" && b.progress != null ? (
        <div className="mt-3">
          <div className="h-1.5 overflow-hidden rounded-full bg-active" role="progressbar" aria-valuenow={Math.round(b.progress * 100)} aria-valuemin={0} aria-valuemax={100} data-testid="fleet-progress">
            <div className={cn("h-full rounded-full", barTone(b.remaining_sec))} style={{ width: `${Math.round(b.progress * 100)}%` }} />
          </div>
          <div className="tnum mt-1.5 flex justify-between text-caption text-muted">
            <span>已跑 {fmtDur(b.elapsed_sec)}</span>
            <span>剩余 {fmtDur(b.remaining_sec)}</span>
          </div>
        </div>
      ) : null}
      <dl className="mt-2.5 space-y-1 text-body-sm">
        {b.state === "running" ? (
          <>
            <div className="flex justify-between gap-2"><dt className="shrink-0 text-muted">本轮开始</dt><dd className="tnum truncate">{b.run_started_at ?? "—"}</dd></div>
            <div className="flex justify-between gap-2"><dt className="shrink-0 text-muted">上限 / 截止</dt><dd className="tnum truncate">{b.max_run_min != null ? `${b.max_run_min} 分钟` : "—"} / {b.deadline ?? "—"}</dd></div>
          </>
        ) : null}
        {b.state === "cooling" ? (
          <>
            <div className="flex justify-between gap-2"><dt className="shrink-0 text-muted">恢复时间</dt><dd className="tnum truncate">{b.cooldown_until ?? "—"}</dd></div>
            <div className="flex justify-between gap-2"><dt className="shrink-0 text-muted">冷却剩余</dt><dd className="tnum truncate">{fmtDur(b.cooldown_remaining_sec)}</dd></div>
          </>
        ) : null}
        {b.state === "paused" ? <div className="text-muted">已暂停{b.last_decision ? ` · ${b.last_decision}` : ""}</div> : null}
        {b.state === "unknown" ? <div className="text-muted">状态未知（调度器状态文件里没有这台盒子）</div> : null}
      </dl>
      <div className="mt-3 flex flex-wrap gap-1.5">
        {b.accounts.length ? b.accounts.map((a) => <AccountChip key={a.id} a={a} />)
          : <span className="text-body-sm text-faint">无 daemon 账号</span>}
      </div>
    </div>
  );
}

export function FleetSection() {
  const q = useInstaboxFleet();
  return (
    <section aria-label="舰队">
      <SectionLabel extra={q.data ? <span className="text-caption font-normal text-faint">更新于 {q.data.updated_at}</span> : undefined}>
        舰队 · InstaBox
      </SectionLabel>
      {q.data?.warning ? (
        <div className="mb-2 flex items-center gap-1.5 text-body-sm text-warn"><AlertTriangle className="size-3.5 shrink-0" />{q.data.warning}</div>
      ) : null}
      {q.isLoading ? (
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
          {[0, 1, 2, 3].map((i) => <Skel key={i} className="h-[150px] rounded-xl" />)}
        </div>
      ) : q.isError ? (
        <div className="flex items-center justify-center gap-2 rounded-xl border border-dashed border-line-2 px-4 py-5 text-center text-body-sm text-muted">
          <AlertTriangle className="size-4 shrink-0 text-faint" />舰队状态加载失败
          <Button s="sm" onClick={() => void q.refetch()}><RefreshCw />重试</Button>
        </div>
      ) : q.data && q.data.boxes.length ? (
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
          {q.data.boxes.map((b) => <BoxCard key={b.id} b={b} />)}
        </div>
      ) : (
        <div className="flex items-center justify-center gap-2 rounded-xl border border-dashed border-line-2 px-4 py-5 text-center text-body-sm text-muted">暂无盒子数据</div>
      )}
    </section>
  );
}
