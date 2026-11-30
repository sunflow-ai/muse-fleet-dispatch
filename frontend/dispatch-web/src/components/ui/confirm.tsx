// Promise 式确认框：confirm({...}) → true/false；带 input 时必须输入匹配文字才能确认（移除机器），带 choice 时返回 {choice}。
import { cn } from "@/lib/util";
import { useEffect, useState } from "react";
import { create } from "zustand";
import { Button } from "./button";
import { Dialog } from "./dialog";
import { inputCls } from "./input";

export interface ConfirmOpts {
  title: string; body?: string; ok?: string; danger?: boolean;
  input?: { label: string; expect: string };
  choice?: { label: string; options: { id: string; label: string }[]; value: string };
}
type Result = boolean | { choice: string };
interface S { cur: (ConfirmOpts & { resolve: (v: Result) => void }) | null }
const useConfirm = create<S>(() => ({ cur: null }));

export function confirm(o: ConfirmOpts): Promise<Result> {
  return new Promise((resolve) => {
    useConfirm.getState().cur?.resolve(false);
    useConfirm.setState({ cur: { ...o, resolve } });
  });
}

export function ConfirmHost() {
  const cur = useConfirm((s) => s.cur);
  const [typed, setTyped] = useState("");
  const [choice, setChoice] = useState("");
  useEffect(() => { setTyped(""); setChoice(cur?.choice?.value ?? ""); }, [cur]);
  const done = (v: boolean) => {
    if (!cur) return;
    cur.resolve(v && cur.choice ? { choice } : v);
    useConfirm.setState({ cur: null });
  };
  const ok = !cur?.input || typed.trim() === cur.input.expect;
  return (
    <Dialog open={!!cur} onOpenChange={(v) => { if (!v) done(false); }} title={cur?.title ?? ""} desc={cur?.body}>
      <form onSubmit={(e) => { e.preventDefault(); if (ok) done(true); }} className="space-y-3">
        {cur?.choice ? (
          <fieldset className="space-y-1.5">
            <legend className="mb-1 text-body-sm text-muted">{cur.choice.label}</legend>
            {cur.choice.options.map((o) => (
              <label key={o.id} className="tap flex cursor-pointer items-center gap-2 text-body">
                <input type="radio" name="cf-choice" value={o.id} checked={choice === o.id} onChange={() => setChoice(o.id)} />{o.label}
              </label>
            ))}
          </fieldset>
        ) : null}
        {cur?.input ? (
          <label className="block text-body-sm text-muted">{cur.input.label}
            <input autoFocus value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" spellCheck={false}
              className={cn(inputCls({ s: "lg" }), "mt-1.5 font-mono text-body")} />
          </label>
        ) : null}
        <div className="flex justify-end gap-2 pt-2">
          <Button s="lg" onClick={() => done(false)} autoFocus={!cur?.input}>取消</Button>
          <Button s="lg" type="submit" v={cur?.danger ? "dangerSolid" : "primary"} disabled={!ok}>{cur?.ok ?? "确定"}</Button>
        </div>
      </form>
    </Dialog>
  );
}
