import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import type { Machine } from "@/lib/types";
import { full } from "@/lib/time";
import { cn } from "@/lib/util";
import { setHarkAccount } from "@/data/actions";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { inputCls } from "@/components/ui/input";

const SRC: Record<string, string> = { agent: "机器上报", relay: "Hark 中继回填", user: "手动填写" };
export const EMAIL_RE = /^[^\s@<>"'`;,:/\\]{1,64}@[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}[A-Za-z0-9])?)+$/;

export function harkTitle(m: Machine): string {
  if (!m.hark_account) return "这台机器浏览器里登录的 Hark 账号还没上报（可在机器详情里手动填写）";
  return `Hark 账号：${m.hark_account}${m.hark_account_src ? ` · ${SRC[m.hark_account_src] ?? m.hark_account_src}` : ""}${m.hark_account_at ? ` · ${full(m.hark_account_at)}` : ""}`;
}

export type RelayStatus = "own" | "main_confirm" | "main_allowed" | "unreported" | "disabled";
export interface RelayInfo { status: RelayStatus; label: string; short: string; tone: "ok" | "warn" | "faint"; title: string }

const LABEL: Record<RelayStatus, [string, string, RelayInfo["tone"], string]> = {
  own: ["可中继本机", "可中继", "ok", "会话明确让 Hark 做时，这台机器用它自己浏览器里的这个 Hark 中继"],
  main_allowed: ["主账号·已允许", "可中继", "ok", "这台机器的 Hark 是你的主账号，已配置允许直接中继（会出现在你的主 Hark 对话里）"],
  main_confirm: ["主账号需确认", "需确认", "warn", "这台机器的 Hark 是你的主账号：会话要让 Hark 做时，先发决策卡问你（这次允许 / 让它自己做 / 取消）"],
  unreported: ["未上报", "未上报", "faint", "这台机器还没上报浏览器里登录的 Hark 账号，不能中继 Hark"],
  disabled: ["已禁用", "已禁用", "faint", "这台机器的 Hark 中继已在开关文件里手动禁用"],
};

/** 中继状态（SOP §C.0 v1.2.0：只用本机自己的 Hark，不跨机改派）。老服务端没有 hark_relay_status 时按 ok/原因推断；推断不出 → null。 */
export function relayInfo(m: Machine): RelayInfo | null {
  let st = m.hark_relay_status ?? null;
  if (!st) {
    if (!m.hark_account) st = "unreported";
    else if ((m.hark_relay_reason ?? "").includes("主账号")) st = "main_confirm";
    else if (m.hark_relay_ok === true) st = "own";
  }
  if (!st || !LABEL[st]) return null;
  const [label, short, tone, title] = LABEL[st];
  return { status: st, label, short, tone, title };
}

/** 机器名下方：「Hark：<账号>（可中继本机 / 主账号需确认 / 未上报）」。账号过长省略、状态不省略；放不下时状态换到下一行。
 *  compact（左侧窄列表）：不换行，状态用短词；两个绿灯状态 own / main_allowed 都显示「可中继」（对用户动作完全一样，都是直接问、不弹决策卡），全称区分只在详情页保留。title 全文（来源、时间、说明）。 */
export function HarkLine({ m, className, compact }: { m: Machine; className?: string; compact?: boolean }) {
  if (!m.hark_account) return null;
  const r = relayInfo(m);
  const title = harkTitle(m) + (r ? `。${r.label}：${r.title}` : "");
  return (
    <span data-testid="hark-account" data-relay={r?.status ?? ""} title={title}
      className={cn("flex min-w-0 items-baseline text-body-sm leading-4 text-hark-ink", !compact && "flex-wrap", className)}>
      <span className="min-w-0 max-w-full truncate">Hark：{m.hark_account}</span>
      {r ? (
        <span data-testid="relay-status" className={cn("shrink-0 whitespace-nowrap",
          compact ? "inline-flex items-center ml-0.5" : "",
          r.tone === "ok" ? "text-ok-ink" : r.tone === "warn" ? "text-warn-ink" : "text-faint")}>
          {compact ? (r.tone === "ok" ? <span className="inline-block text-caption" title={r.short}>⚡</span> : `（${r.short}）`) : `（${r.label}）`}
        </span>
      ) : null}
    </span>
  );
}

export function HarkDialog({ m, onClose }: { m: Machine | null; onClose: () => void }) {
  const qc = useQueryClient();
  const [v, setV] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => { setV(m?.hark_account ?? ""); setErr(""); setBusy(false); }, [m]);
  const save = async (val: string) => {
    if (!m) return;
    if (val && !EMAIL_RE.test(val)) { setErr("要填 Hark 账号邮箱，例如 name@example.com"); return; }
    setBusy(true);
    const ok = await setHarkAccount(qc, m.id, val);
    setBusy(false);
    if (ok) onClose();
  };
  return (
    <Dialog open={!!m} onOpenChange={(o) => { if (!o) onClose(); }} title={`${m?.display_name ?? ""} 的 Hark 账号`}
      desc="这台 agent 自己浏览器里登录的 Hark 账号邮箱。机器按新协议上报时会自动更新；这里手填用于还没上报的机器。只填邮箱，不要填任何令牌。">
      <form noValidate onSubmit={(e) => { e.preventDefault(); void save(v.trim()); }} className="space-y-3">
        <input autoFocus type="email" inputMode="email" value={v} maxLength={254} onChange={(e) => { setV(e.target.value); setErr(""); }}
          placeholder="name@example.com" aria-label="Hark 账号邮箱" aria-invalid={!!err} autoComplete="off" spellCheck={false}
          className={cn(inputCls(), "h-9 text-body-lg aria-[invalid=true]:border-bad")} />
        {err ? <div role="alert" className="text-body-sm text-bad">{err}</div> : null}
        <div className="flex justify-end gap-2">
          {m?.hark_account ? <Button disabled={busy} onClick={() => void save("")}>清除</Button> : null}
          <Button onClick={onClose}>取消</Button><Button type="submit" v="primary" disabled={busy}>保存</Button>
        </div>
      </form>
    </Dialog>
  );
}
