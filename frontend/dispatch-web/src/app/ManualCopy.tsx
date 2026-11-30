// 复制降级第 ③ 步：浏览器不允许自动复制时，弹框全选让用户按 ⌘C / Ctrl+C（手机长按「拷贝」）。
import { useEffect, useRef } from "react";
import { toast } from "@/lib/toast";
import { setManualCopy } from "@/lib/copy";
import { isMac } from "@/lib/util";
import { useUI } from "@/store/ui";
import { Dialog } from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Kbd } from "@/components/ui/misc";

export function ManualCopy() {
  const v = useUI((s) => s.manualCopy);
  const set = useUI((s) => s.setManualCopy);
  const ta = useRef<HTMLTextAreaElement>(null);
  useEffect(() => { setManualCopy((text, label) => set({ text, label })); }, [set]);
  const sel = () => { const t = ta.current; if (t) { t.focus({ preventScroll: true }); t.select(); t.setSelectionRange(0, t.value.length); } };
  useEffect(() => { if (v) setTimeout(sel, 30); }, [v]);
  return (
    <Dialog open={!!v} onOpenChange={(o) => { if (!o) set(null); }} title="浏览器不允许自动复制"
      desc={<>内容已全选，请按 <Kbd>{isMac() ? "⌘" : "Ctrl"}</Kbd> + <Kbd>C</Kbd> 复制{v?.label ? `（${v.label}）` : ""}；手机上长按选中区域选「拷贝」。</>}>
      <textarea ref={ta} readOnly value={v?.text ?? ""} spellCheck={false} aria-label="要复制的内容"
        onCopy={() => setTimeout(() => { toast.success((v?.label || "内容") + "已复制"); set(null); }, 60)}
        className="min-h-40 w-full resize-y rounded-lg border border-line bg-code p-2 font-mono text-body-sm text-fg outline-none" />
      <div className="mt-3 flex justify-end gap-2"><Button onClick={() => set(null)}>关闭</Button><Button v="primary" onClick={sel}>重新全选</Button></div>
    </Dialog>
  );
}
