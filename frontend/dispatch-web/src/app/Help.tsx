import { useQuery } from "@tanstack/react-query";
import { api, env } from "@/lib/api";
import { protoLabel } from "@/lib/machine";
import { ago } from "@/lib/time";
import { str } from "@/lib/util";
import { useNames } from "@/data/queries";
import { useUI } from "@/store/ui";
import { Dialog } from "@/components/ui/dialog";
import { Kbd, Pill } from "@/components/ui/misc";

export const KEYS: [string[], string][] = [
  [["⌘", "K"], "搜索 / 跳转"], [["/"], "搜会话"], [["n"], "给当前机器开新会话"], [["j"], "下一个会话"], [["k"], "上一个会话"],
  [["["], "上一台机器"], [["]"], "下一台机器"], [["g", "o"], "回总览"], [["t"], "切换主题"], [["r"], "刷新"], [["Esc"], "关闭预览 / 对话框"], [["?"], "本帮助"],
  [["⌘", "B"], "收起 / 展开导航栏"], [["⌘", "⇧", "B"], "收起 / 展开会话列表"], [["⇧", "Esc"], "当前列表全部标已读"], [["Esc"], "会话页：开 / 关实时浏览器视口"],
];

export default function Help() {
  const open = useUI((s) => s.helpOpen);
  const setOpen = useUI((s) => s.setHelp);
  const names = useNames();
  const p = useQuery({ queryKey: ["protocol"], queryFn: api.protocol, enabled: open, staleTime: 300_000 });
  const reg = names.list.filter((m) => m.registered);
  return (
    <Dialog open={open} onOpenChange={setOpen} wide title="快捷键与接入协议">
      <div className="grid gap-6 md:grid-cols-2">
        <section>
          <h3 className="mb-2 text-body-sm font-semibold text-muted">快捷键</h3>
          <ul className="divide-y divide-line rounded-xl border border-line text-body">
            {KEYS.map(([k, d]) => <li key={d} className="flex items-center gap-3 px-3 py-1.5"><span className="min-w-0 flex-1 text-fg-2">{d}</span><span className="flex shrink-0 gap-1">{k.map((x, i) => <Kbd key={x + i}>{x}</Kbd>)}</span></li>)}
          </ul>
          <p className="mt-3 text-body-sm text-muted">输入框里 <Kbd>Enter</Kbd> 发送，<Kbd>⇧</Kbd>+<Kbd>Enter</Kbd> 换行；中文输入法选词时的 Enter 不会发送。</p>
        </section>
        <section>
          <h3 className="mb-2 text-body-sm font-semibold text-muted">各机器协议</h3>
          <ul className="space-y-1.5 text-body">
            {reg.map((m) => (
              <li key={m.id} className="flex items-center gap-2"><span className="min-w-0 flex-1 truncate">{names.name(m.id)}</span>
                <Pill tone={m.protocol === 2 || m.upgraded ? "ok" : "warn"}>{protoLabel(m)}</Pill><span className="text-caption text-faint">{m.protocol_at ? ago(m.protocol_at) : ""}</span></li>
            ))}
          </ul>
          <p className="mt-3 text-body-sm text-muted">
            服务端协议 v{str(p.data?.server_protocol) || "2"}。v1 机器照常可用，只是消息要等下一轮轮询；升级到 v2（长轮询）后秒级送达。
            文档：<a className="text-accent-ink underline underline-offset-2" href={env.root + "/v1/dispatch/docs/PROTOCOL.md"} target="_blank" rel="noopener">PROTOCOL.md</a> ·{" "}
            <a className="text-accent-ink underline underline-offset-2" href={env.root + "/v1/dispatch/docs/SOP.md"} target="_blank" rel="noopener">SOP.md</a>
          </p>
        </section>
      </div>
    </Dialog>
  );
}
