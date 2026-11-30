// 实时连接层（与框架无关）：SSE 优先（Last-Event-ID / ?after= 续传）→ 6 秒无 hello 或连续失败降级长轮询 → 5 分钟后重试 SSE。
// 保证：按全局事件 id 去重、游标只进不退；断线后从游标补齐（离线补齐）；服务端 reset 时通知上层整页重拉。
import type { ConnMode, DEvent, DeltaData } from "./types";

export interface LiveOpts {
  base: string; onEvent: (e: DEvent) => void; onDelta?: (d: DeltaData) => void; onStatus: (m: ConnMode, detail?: string) => void; onReset: () => void;
  /** 机器列表有不进事件流的变化（如 Hark 账号上报）：SSE `machines` 事件 / 长轮询 machines_rev 变化时调用。 */
  onMachines?: () => void;
  ES?: typeof EventSource | null; fetchFn?: typeof fetch; helloMs?: number; retrySseMs?: number; sleep?: (ms: number) => Promise<void>;
}
export class Live {
  cursor = 0;
  mode: ConnMode = "connecting";
  fails = 0;
  stopped = false;
  private es: EventSource | null = null;
  private seen = new Set<number>();
  private ctrl: AbortController | null = null;
  private timer: ReturnType<typeof setTimeout> | undefined;
  private again: ReturnType<typeof setTimeout> | undefined;
  private wake: (() => void) | null = null;
  private gen = 0;
  private mrev: number | null = null;
  constructor(private o: LiveOpts) {}
  start(cursor: number) { this.cursor = Math.max(this.cursor, cursor); this.stopped = false; this.sse(); }
  stop() { this.stopped = true; this.es?.close(); this.es = null; this.ctrl?.abort(); clearTimeout(this.timer); clearTimeout(this.again); }
  private status(m: ConnMode, d?: string) { this.mode = m; this.o.onStatus(m, d); }
  deliver(e: DEvent) {
    if (typeof e?.id !== "number" || this.seen.has(e.id)) return;
    this.seen.add(e.id);
    if (this.seen.size > 4000) this.seen = new Set([...this.seen].slice(-2000));
    if (e.id > this.cursor) this.cursor = e.id;
    this.o.onEvent(e);
  }
  /** 系统报告断网（window offline）：现有长连接多半已失效但不会立刻报错（TCP 不一定收到 FIN），主动断开并显示离线；恢复由 kick() 从游标续传。 */
  offline() {
    if (this.stopped) return;
    this.es?.close();
    this.es = null;
    this.gen++;
    this.ctrl?.abort();
    this.wake?.();
    this.wake = null;
    clearTimeout(this.timer);
    clearTimeout(this.again);
    this.status("offline", "网络已断开");
  }
  /** 网络恢复 / 标签页回到前台：离线或退避中立即重连。 */
  kick() {
    if (this.stopped) return;
    if (this.mode === "offline" || this.mode === "reconnecting") {
      if (this.wake) { this.wake(); return; }
      if (!this.es) { clearTimeout(this.again); this.sse(); }
    }
  }
  sse() {
    if (this.stopped) return;
    const ES = this.o.ES === undefined ? globalThis.EventSource : this.o.ES;
    if (!ES) { this.toPoll("浏览器不支持 SSE"); return; }
    this.status(this.fails ? "reconnecting" : "connecting");
    let hello = false;
    const es = (this.es = new ES(`${this.o.base}/stream?after=${this.cursor}`, { withCredentials: true }));
    const t = setTimeout(() => { if (!hello) { es.close(); this.es = null; this.fails++; this.toPoll("SSE 被代理缓冲或打不开"); } }, this.o.helloMs ?? 6000);
    es.addEventListener("hello", () => { hello = true; clearTimeout(t); this.fails = 0; this.status("sse"); });
    es.addEventListener("ev", (m) => { try { this.deliver(JSON.parse((m as MessageEvent).data) as DEvent); } catch { /* 坏包忽略 */ } });
    es.addEventListener("delta", (m) => { try { this.o.onDelta?.(JSON.parse((m as MessageEvent).data) as DeltaData); } catch { /* 坏包忽略 */ } });
    es.addEventListener("machines", () => { this.o.onMachines?.(); });
    es.addEventListener("reset", () => { es.close(); this.es = null; clearTimeout(t); this.o.onReset(); });
    es.onerror = () => {
      if (this.stopped || this.es !== es) return;
      if (es.readyState === 2) {
        clearTimeout(t);
        this.es = null;
        this.fails++;
        if (this.fails >= 3 || !hello) { this.toPoll(hello ? "SSE 连续断开" : "SSE 连不上"); return; }
        this.status("reconnecting", "SSE 断开，正在重连");
        this.again = setTimeout(() => this.sse(), Math.min(15000, 1000 * 2 ** this.fails));
      } else this.status("reconnecting", "SSE 断开，正在重连");
    };
  }
  toPoll(why: string) {
    this.es?.close();
    this.es = null;
    this.status("poll", why);
    void this.poll();
    clearTimeout(this.timer);
    this.timer = setTimeout(() => { if (!this.stopped && this.mode !== "sse") { this.ctrl?.abort(); this.fails = 0; this.sse(); } }, this.o.retrySseMs ?? 300000);
  }
  async poll() {
    const f = this.o.fetchFn ?? fetch;
    const sleep = this.o.sleep ?? ((ms: number) => new Promise<void>((r) => { const h = setTimeout(r, ms); this.wake = () => { clearTimeout(h); r(); }; }));
    let errs = 0;
    const g = this.gen;
    while (!this.stopped && !this.es && g === this.gen) {
      const ctrl = (this.ctrl = new AbortController());
      try {
        const r = await f(`${this.o.base}/poll?after=${this.cursor}&wait=20`, { credentials: "same-origin", signal: ctrl.signal });
        if (r.status === 401) { this.status("offline", "需要登录"); this.o.onReset(); return; }
        if (!r.ok) throw new Error("HTTP " + r.status);
        const d = (await r.json()) as { events?: DEvent[]; reset?: boolean; machines_rev?: number };
        (d.events ?? []).forEach((e) => this.deliver(e));
        if (typeof d.machines_rev === "number") {
          if (this.mrev !== null && d.machines_rev !== this.mrev) this.o.onMachines?.();
          this.mrev = d.machines_rev;
        }
        if (g !== this.gen) return;
        errs = 0;
        if (this.mode !== "poll") this.status("poll");
        if (d.reset) { this.o.onReset(); return; }
      } catch (e) {
        if ((e as Error).name === "AbortError") return;
        if (g !== this.gen) return;
        errs++;
        this.status("offline", (e as Error).message);
        await sleep(Math.min(20000, 1000 * 2 ** errs));
        this.wake = null;
        if (g !== this.gen) return;
      }
    }
  }
}
