import { Skel } from "@/components/ui/misc";

/** 路由懒加载时的骨架（与会话页同版式，避免空白闪一下）。 */
export function ThreadSkeleton() {
  return (
    <div className="flex h-full flex-col" aria-busy="true" aria-label="加载中">
      <div className="flex h-14 shrink-0 items-center gap-3 border-b border-line px-4"><Skel className="size-8 rounded-full" /><div className="flex-1 space-y-1.5"><Skel className="h-3.5 w-40" /><Skel className="h-3 w-64" /></div></div>
      <div className="mx-auto w-full max-w-[860px] flex-1 space-y-5 px-6 py-6">
        <div className="flex justify-end"><Skel className="h-10 w-2/5 rounded-2xl" /></div>
        <div className="flex gap-2.5"><Skel className="size-7 rounded-full" /><div className="flex-1 space-y-2"><Skel className="h-3 w-24" /><Skel className="h-20 w-3/4 rounded-2xl" /></div></div>
        <div className="flex gap-2.5"><Skel className="size-7 rounded-full" /><Skel className="h-12 w-1/2 rounded-2xl" /></div>
      </div>
      <div className="border-t border-line p-3"><Skel className="mx-auto h-11 max-w-[860px] rounded-2xl" /></div>
    </div>
  );
}

