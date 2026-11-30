// 会话顶部倒计时条：所在盒子本轮剩余不足 10 分钟时显示，每秒跳一次。
// 只读 useInstaboxFleet（与舰队区共享缓存，30 秒一刷）；controller 本机账号无盒子，不渲染。
import { useEffect, useState } from "react";
import { AlertTriangle } from "lucide-react";
import { useInstaboxFleet } from "@/data/queries";
import { deadlineBarState, findBoxForMachine, fmtCountdown } from "@/lib/boxDeadline";

export function BoxDeadlineBar({ machineId }: { machineId: string }) {
  const { data, dataUpdatedAt } = useInstaboxFleet();
  // 强制重渲染的 tick：只在显示倒计时期间每秒跑；隐藏时靠 30 秒查询刷新重渲染。
  const [, setTick] = useState(0);
  const box = findBoxForMachine(data?.boxes, machineId);
  const state = deadlineBarState(box, dataUpdatedAt, Date.now());
  const showing = state != null;
  useEffect(() => {
    if (!showing) return;
    const t = setInterval(() => setTick((x) => x + 1), 1000);
    return () => clearInterval(t);
  }, [showing]);
  if (!state) return null;
  return (
    <div role="status" data-testid="box-deadline-bar" className="flex items-center gap-2 border-b border-line bg-warn-soft/60 px-4 py-1.5 text-body-sm text-fg-2">
      <AlertTriangle className="size-3.5 shrink-0" />
      <span className="flex-1">
        本轮剩余 <span className="tnum font-medium">{fmtCountdown(state.secondsLeft)}</span>，调度器即将自动暂停换轮（约半分钟），期间发送会失败，可稍后点重试
      </span>
    </div>
  );
}
