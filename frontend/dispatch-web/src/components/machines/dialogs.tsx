import { cn } from "@/lib/util";
import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Copy, KeyRound } from "lucide-react";
import { toast } from "@/lib/toast";
import type { Machine } from "@/lib/types";
import { api } from "@/lib/api";
import { copyText } from "@/lib/copy";
import { setAlias } from "@/data/actions";
import { qk } from "@/data/queries";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { inputCls } from "@/components/ui/input";

export function AliasDialog({ m, onClose }: { m: Machine | null; onClose: () => void }) {
  const qc = useQueryClient();
  const [v, setV] = useState("");
  useEffect(() => { setV(m?.alias ?? ""); }, [m]);
  return (
    <Dialog open={!!m} onOpenChange={(o) => { if (!o) onClose(); }} title={`给 ${m?.display_name ?? ""} 设置别名`} desc="别名存在服务端，所有设备、所有标签页都会看到；留空清除。最多 40 字。">
      <form onSubmit={(e) => { e.preventDefault(); if (m) void setAlias(qc, m.id, v.trim()); onClose(); }} className="space-y-3">
        <input autoFocus value={v} maxLength={40} onChange={(e) => setV(e.target.value)} placeholder="例如：云端 VM、主力机" aria-label="别名" autoComplete="off"
          className={cn(inputCls(), "h-9 text-body-lg")} />
        <div className="flex justify-end gap-2">
          {m?.alias ? <Button onClick={() => { void setAlias(qc, m.id, ""); onClose(); }}>清除别名</Button> : null}
          <Button onClick={onClose}>取消</Button><Button type="submit" v="primary">保存</Button>
        </div>
      </form>
    </Dialog>
  );
}

const mcpUrl = () => `${location.protocol}//${location.host}${location.pathname.replace(/dispatch\/?$/, "")}mcp/dispatch`;

export function TokenDialog({ m, onClose }: { m: Machine | null; onClose: () => void }) {
  const qc = useQueryClient();
  const [tok, setTok] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => { setTok(null); setBusy(false); }, [m]);
  const gen = async () => {
    if (!m) return;
    setBusy(true);
    try {
      const r = await api.register(m.id);
      setTok(r.token);
      void qc.invalidateQueries({ queryKey: qk.machines });
    } catch (e) {
      toast.error("生成令牌失败：" + (e as Error).message);
    } finally { setBusy(false); }
  };
  const cp = async (t: string, what: string) => { const how = await copyText(t, what); if (how !== "manual") toast.success(what + "已复制"); };
  return (
    <Dialog open={!!m} onOpenChange={(o) => { if (!o) onClose(); }} wide title={(m?.registered ? "重置 " : "生成 ") + (m?.display_name ?? "") + " 的接入令牌"}
      desc={tok ? "令牌只显示这一次，关掉就看不到了。放到那台机器的 ~/.config/dispatch/token（权限 600），不要贴进会话回复或日志。" : m?.registered ? "重置后旧令牌立即失效，这台机器要换上新令牌才能继续接入。" : "生成后把令牌放到那台机器上，它就会接入调度；controller 从不主动连机器。"}>
      {tok ? (
        <div className="space-y-3">
          <div className="flex items-center gap-2 rounded-lg border border-line bg-code p-2.5 font-mono text-body-sm break-all"><span className="flex-1">{tok}</span><Button s="sm" onClick={() => void cp(tok, "令牌")}><Copy />复制</Button></div>
          <div className="text-body-sm text-muted">MCP 地址：<code className="font-mono">{mcpUrl()}</code> <button type="button" className="underline" onClick={() => void cp(mcpUrl(), "MCP 地址")}>复制</button></div>
          <div className="flex justify-end"><Button v="primary" onClick={onClose}>我已保存好</Button></div>
        </div>
      ) : (
        <div className="flex justify-end gap-2"><Button onClick={onClose}>取消</Button><Button v={m?.registered ? "dangerSolid" : "primary"} onClick={() => void gen()} disabled={busy}><KeyRound />{busy ? "生成中…" : m?.registered ? "重置令牌" : "生成令牌"}</Button></div>
      )}
    </Dialog>
  );
}
