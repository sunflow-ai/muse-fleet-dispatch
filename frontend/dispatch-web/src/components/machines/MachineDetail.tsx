import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { useQueryClient } from "@tanstack/react-query";
import { AtSign, Bell, BellOff, ChevronLeft, KeyRound, Pencil, Pin, PinOff, Server, SquarePen, Trash2 } from "lucide-react";
import { mState, osName, protoLabel } from "@/lib/machine";
import { ago, full } from "@/lib/time";
import { useNames, useThreads } from "@/data/queries";
import { muteMachine, pinMachine, removeMachine } from "@/data/actions";
import { Avatar, Dot, Empty, Pill, STATUS } from "@/components/ui/misc";
import { Button, IconBtn } from "@/components/ui/button";
import { AliasDialog, TokenDialog } from "./dialogs";
import { HarkDialog, HarkLine } from "./HarkAccount";

export function MachineDetail() {
  const { mid = "" } = useParams();
  const nav = useNavigate();
  const qc = useQueryClient();
  const names = useNames();
  const rows = useThreads();
  const [alias, setAlias] = useState(false);
  const [token, setToken] = useState(false);
  const [hark, setHark] = useState(false);
  const m = names.get(mid);
  if (!m) return <Empty className="h-full" icon={<Server />} title="机器不存在" sub={`列表里找不到「${mid}」，可能已被移除。`} action={<Button onClick={() => nav("/")}>回总览</Button>} />;
  const st = mState(m, names.fetchedAt);
  const nm = names.name(mid);
  const mine = (rows.data ?? []).filter((r) => r.machine_id === mid).slice(0, 8);
  const c = m.current ?? {};
  const kv: [string, string][] = [
    ["机器 id", m.id], ["主机名", m.display_name], ["状态", st.label], ["协议", protoLabel(m) + (m.protocol_at ? ` · ${ago(m.protocol_at)}识别` : "")],
    ["调度模式", "自动化浏览器常驻守护 (web-auto)"],
    ["接入时间", m.created_at ? full(m.created_at) : "—"],
  ];
  return (
    <div className="scroll-thin h-full overflow-y-auto">
      <div className="flex h-12 items-center px-2 md:hidden"><IconBtn label="返回" onClick={() => nav(`/m/${encodeURIComponent(mid)}`)}><ChevronLeft /></IconBtn></div>
      <div className="mx-auto max-w-3xl space-y-6 p-4 md:p-8">
        <div className="flex flex-wrap items-center gap-4">
          <Avatar id={m.id} name={nm} size="xl" st={st.dot} />
          <div className="min-w-0 flex-1">
            <h1 className="flex min-w-0 items-center gap-2 text-headline font-semibold"><span className="min-w-0 [overflow-wrap:anywhere]">{nm}</span>{m.pinned ? <Pin className="size-4 text-accent-ink" aria-label="已置顶" /> : null}{m.muted ? <BellOff className="size-4 text-faint" aria-label="已静音" /> : null}</h1>
            {m.registered ? <HarkLine m={m} className="mb-0.5 text-body leading-5" /> : null}
            <div className="flex flex-wrap items-center gap-2 text-body text-muted">
              {m.alias ? <span>{m.display_name}</span> : null}<span className="flex items-center gap-1.5"><Dot s={st.dot} pulse={st.dot === "run"} />{st.label}</span>
              <Pill tone={m.protocol === 2 || m.upgraded ? "ok" : "warn"}>{protoLabel(m)}</Pill>
            </div>
          </div>
          {m.registered ? <Button v="primary" onClick={() => nav(`/m/${encodeURIComponent(mid)}/new`)}><SquarePen />新会话</Button> : null}
        </div>
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
          {[["工作中", c.running ?? 0], ["发送中", c.queued ?? 0], ["已完成", c.done ?? 0], ["失败", c.failed ?? 0]].map(([k, v]) => (
            <div key={k} className="rounded-xl border border-line bg-panel p-3.5 shadow-xs"><div className="text-body-sm text-muted">{k}</div><div className="tnum text-display font-semibold">{v}</div></div>
          ))}
        </div>
        <div className="flex flex-wrap gap-2">
          <Button onClick={() => setAlias(true)}><Pencil />{m.alias ? "改别名" : "设置别名"}</Button>
          {m.registered ? <Button onClick={() => setHark(true)}><AtSign />{m.hark_account ? "改 Hark 账号" : "填写 Hark 账号"}</Button> : null}
          <Button onClick={() => void pinMachine(qc, m.id, !m.pinned)}>{m.pinned ? <PinOff /> : <Pin />}{m.pinned ? "取消置顶" : "置顶"}</Button>
          <Button onClick={() => void muteMachine(qc, m.id, !m.muted)}>{m.muted ? <Bell /> : <BellOff />}{m.muted ? "取消静音" : "静音"}</Button>
          <Button onClick={() => setToken(true)}><KeyRound />{m.registered ? "重置令牌" : "生成令牌"}</Button>
          {m.registered ? <Button v="danger" onClick={() => void removeMachine(qc, m.id, nm, (c.running ?? 0) + (c.queued ?? 0)).then((ok) => { if (ok) nav("/"); })}><Trash2 />移除</Button> : null}
        </div>
        {m.registered && m.protocol !== 2 && !m.upgraded ? (
          <div className="rounded-xl border border-warn/30 bg-warn-soft p-3 text-body">这台机器还在 v1 轮询协议：消息要等它下一轮轮询（20 秒到几分钟）。升级到 v2（长轮询）后秒级送达——需要在那台机器的 agent 自己的聊天里确认升级（按 controller docs/dispatch/SOP.md）。</div>
        ) : null}
        <dl className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-2 rounded-xl border border-line bg-panel p-4 text-body shadow-xs">
          {kv.map(([k, v]) => <div key={k} className="contents"><dt className="text-muted">{k}</dt><dd className="min-w-0 font-mono text-body-sm break-words">{v}</dd></div>)}
        </dl>
        <section>
          <h2 className="mb-2 text-body font-semibold text-muted">最近会话</h2>
          {mine.length ? (
            <ul className="divide-y divide-line overflow-hidden rounded-xl border border-line bg-panel shadow-xs">
              {mine.map((r) => (
                <li key={r.thread_id}><Link to={`/t/${encodeURIComponent(r.thread_id)}`} className="tap flex items-center gap-2.5 px-3 py-2.5 hover:bg-hover">
                  <Dot s={r.awaiting ? "awaiting" : r.status} /><span className="min-w-0 flex-1 truncate text-body">{r.title}</span><span className="text-body-sm text-muted">{STATUS[r.status]}</span><time className="text-body-sm text-faint">{ago(r.last_activity)}</time>
                </Link></li>
              ))}
            </ul>
          ) : <div className="rounded-xl border border-dashed border-line p-6 text-center text-body text-muted">还没有会话</div>}
        </section>
      </div>
      <AliasDialog m={alias ? m : null} onClose={() => setAlias(false)} />
      <HarkDialog m={hark ? m : null} onClose={() => setHark(false)} />
      <TokenDialog m={token ? m : null} onClose={() => setToken(false)} />
    </div>
  );
}
