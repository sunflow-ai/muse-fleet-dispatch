import { lazy, Suspense, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { useQueryClient } from "@tanstack/react-query";
import { ChevronLeft, KeyRound, Camera } from "lucide-react";
import { mState } from "@/lib/machine";
import { ago } from "@/lib/time";
import { idemKey } from "@/lib/util";
import { useNames, useThreads } from "@/data/queries";
import { createThread } from "@/data/actions";
import { Avatar, Dot, Empty } from "@/components/ui/misc";
import { Button, IconBtn } from "@/components/ui/button";
import { TokenDialog } from "@/components/machines/dialogs";
import { Composer } from "./Composer";
import { MeBubble } from "./Items";
import { useEscViewportToggle } from "./esc";

const LiveViewport = lazy(() => import("./LiveViewport").then((m) => ({ default: m.LiveViewport })));

export function NewSession() {
  const { mid = "" } = useParams();
  const nav = useNavigate();
  const qc = useQueryClient();
  const names = useNames();
  const rows = useThreads();
  const [pend, setPend] = useState<{ text: string; at: number; key: string; err?: string } | null>(null);
  const [token, setToken] = useState(false);
  const [viewportOpen, setViewportOpen] = useState(false);
  useEscViewportToggle(() => setViewportOpen((v) => !v));
  const m = names.get(mid);
  const st = mState(m, names.fetchedAt);
  const nm = names.name(mid);
  const recent = (rows.data ?? []).filter((r) => r.machine_id === mid).slice(0, 5);
  const send = async (text: string, key = idemKey("turn")) => {
    setPend({ text, at: Date.now(), key });
    try {
      const id = await createThread(qc, mid, text, key);
      setPend(null);
      nav(`/t/${encodeURIComponent(id)}`, { replace: true });
      return true;
    } catch (e) {
      setPend({ text, at: Date.now(), key, err: (e as Error).message });
      return true;
    }
  };
  if (!m && !names.list.length) return <div className="h-full" />;
  return (
    <div className="flex h-full min-h-0 flex-col">
      <header className="flex h-14 shrink-0 items-center gap-2 border-b border-line px-2 md:px-4">
        <IconBtn label="返回" className="md:hidden" onClick={() => nav(`/m/${encodeURIComponent(mid)}`)}><ChevronLeft /></IconBtn>
        <Avatar id={mid} name={nm} st={m ? st.dot : null} />
        <div className="min-w-0 flex-1"><h1 className="truncate text-title font-semibold">新会话 · {nm}</h1><div className="truncate text-body-sm text-muted">{m ? st.label : "不在机器列表"}</div></div>
        {m?.registered ? <IconBtn label="实时浏览器视口" aria-pressed={viewportOpen} onClick={() => setViewportOpen((v) => !v)} className="hidden sm:inline-flex"><Camera /></IconBtn> : null}
      </header>
      {viewportOpen ? (
        <Suspense fallback={null}>
          <LiveViewport isOpen={viewportOpen} onClose={() => setViewportOpen(false)} machineId={mid} />
        </Suspense>
      ) : null}
      <div className="scroll-thin min-h-0 flex-1 overflow-y-auto px-3 py-6 md:px-6">
        {pend ? (
          <div className="mx-auto max-w-[860px]">
            <MeBubble text={pend.text} at={pend.at} first pending={{ key: pend.key, text: pend.text, at: pend.at, state: pend.err ? "failed" : "sending", err: pend.err, target: mid, kind: "new" }}
              onRetry={() => void send(pend.text, pend.key)} onDrop={() => setPend(null)} onEdit={() => setPend(null)} />
          </div>
        ) : !m ? (
          <Empty title="机器不存在" sub={`列表里找不到「${mid}」`} action={<Button onClick={() => nav("/")}>回总览</Button>} />
        ) : (
          <div className="mx-auto flex max-w-lg flex-col items-center gap-3 pt-6 text-center">
            <Avatar id={mid} name={nm} size="xl" st={st.dot} />
            <h2 className="text-headline font-semibold">{m.registered ? `和 ${nm} 开始新会话` : `${nm} 还没接入`}</h2>
            <p className="text-body text-muted">{m.registered ? "自动化浏览器模式：消息秒级键入，回复实时逐字流式返回。"
              : "这台机器尚未接入。"}</p>
            <div className="flex items-center gap-1.5 text-body-sm text-muted"><Dot s={st.dot} />{st.label}</div>
            {!m.registered ? <Button v="primary" onClick={() => setToken(true)}><KeyRound />生成令牌</Button> : null}
            {recent.length ? (
              <div className="mt-4 w-full text-left">
                <div className="mb-1.5 text-body-sm font-semibold text-faint">最近会话</div>
                <ul className="divide-y divide-line overflow-hidden rounded-xl border border-line bg-panel shadow-xs">
                  {recent.map((r) => <li key={r.thread_id}><Link to={`/t/${encodeURIComponent(r.thread_id)}`} className="tap flex items-center gap-2 px-3 py-2 text-body hover:bg-hover"><Dot s={r.awaiting ? "awaiting" : r.status} /><span className="min-w-0 flex-1 truncate">{r.title}</span><time className="text-body-sm text-faint">{ago(r.last_activity)}</time></Link></li>)}
                </ul>
              </div>
            ) : null}
          </div>
        )}
      </div>
      <Composer draftKey={mid} max={20000} templates disabled={!m?.registered || !!(pend && !pend.err)} busy={!!pend && !pend.err} onSend={(t) => send(t)}
        disabledHint={m?.registered ? "发送中…" : "这台机器还没接入，先生成令牌"} placeholder={`给 ${nm} 发消息…（Enter 发送，Shift+Enter 换行）`}
        hint="Enter 发送，Shift+Enter 换行" />
      <TokenDialog m={token ? m ?? null : null} onClose={() => setToken(false)} />
    </div>
  );
}
