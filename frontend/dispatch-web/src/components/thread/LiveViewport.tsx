import { useState, useEffect, useCallback, useRef } from "react";
import { Camera, Maximize2, Minimize2, RefreshCw, X, AlertCircle, Play, Pause } from "lucide-react";
import { viewportUrl, viewportStreamUrl } from "@/lib/api";
import { fetchDirectViewport } from "@/lib/direct";
import { IconBtn } from "@/components/ui/button";
import { cn } from "@/lib/util";
import { useUI } from "@/store/ui";
import { toast } from "@/lib/toast";

export { isShown, escBlocker, useEscViewportToggle } from "./esc";

export interface LiveViewportProps {
  isOpen: boolean;
  onClose: () => void;
  machineId?: string;
}

// 模块级全局持久内存快照（存帧的 blob objectURL）：在组件卸载或路由切换时保留上一帧
// 画面，实现 0ms 瞬间开窗，告别黑屏与「正在取画面」
const _SNAPSHOT_CACHE = new Map<string, string>();
const _ETAG_CACHE = new Map<string, string>();

function applyFrameBlob(mid: string, blob: Blob) {
  const objUrl = URL.createObjectURL(blob);
  const probe = new Image();
  probe.src = objUrl;
  try { void probe.decode(); } catch { /* 解码失败也照常替换 */ }
  const prev = _SNAPSHOT_CACHE.get(mid);
  _SNAPSHOT_CACHE.set(mid, objUrl);
  if (prev && prev !== objUrl && prev.startsWith("blob:")) {
    setTimeout(() => URL.revokeObjectURL(prev), 2000);
  }
}

/** 后台静默预热指定机器的视口快照（入内存，0ms 开窗） */
export function warmViewport(mid = "agent-alpha") {
  if (_SNAPSHOT_CACHE.has(mid)) return;
  const lastEtag = _ETAG_CACHE.get(mid);
  void (async () => {
    // 1. 直连预热（盒子节点）
    try {
      const direct = await fetchDirectViewport(mid, lastEtag);
      if (direct) {
        if (direct.status === 304 || !direct.blob) return;
        if (direct.etag) _ETAG_CACHE.set(mid, direct.etag);
        applyFrameBlob(mid, direct.blob);
        return;
      }
    } catch {
      /* direct 异常平滑回退网关 */
    }

    // 2. 网关预热回退（controller 账号或直连未通）
    const headers: Record<string, string> = {};
    if (lastEtag) headers["If-None-Match"] = lastEtag;
    try {
      const r = await fetch(viewportUrl(mid), { cache: "no-store", headers });
      if (r.status === 304 || !r.ok) return;
      const etag = r.headers.get("ETag");
      if (etag) _ETAG_CACHE.set(mid, etag);
      const blob = await r.blob();
      applyFrameBlob(mid, blob);
    } catch {
      /* 静默失败 */
    }
  })();
}

export function LiveViewport({ isOpen, onClose, machineId }: LiveViewportProps) {
  const targetMid = machineId || "agent-alpha";

  // 0ms 秒开保温缓存：取当前机器历史快照，没有则取任一可用快照
  const [cachedFrame, setCachedFrame] = useState<string | null>(
    () => _SNAPSHOT_CACHE.get(targetMid) ?? _SNAPSHOT_CACHE.get("agent-alpha") ?? null
  );

  // 默认快照模式：每秒拉一帧单帧快照，不长期占用一条连接（HTTP/1.1 每源 6 连接上限是黑屏主因）。
  // 需要 4fps 原生视频流时可手动点「启动推流」切回 MJPEG。
  const [streamActive, setStreamActive] = useState(false);
  const [streamKey, setStreamKey] = useState(0);

  // 单帧快照降级模式
  const [snapshotSrc, setSnapshotSrc] = useState<string | null>(
    () => _SNAPSHOT_CACHE.get(targetMid) ?? null
  );
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [hasCanvasFrame, setHasCanvasFrame] = useState(false);
  const [loading, setLoading] = useState(false);
  const [expanded, setExpanded] = useState(true); // 默认全屏打开
  const [err, setErr] = useState<string | null>(null);

  const inFlightRef = useRef(false);
  const failCountRef = useRef(0);

  // 1. 抓取单帧快照（首屏保温 + 视频流降级兜底）
  // 帧必须走 fetch→blob→objectURL 再整帧替换：接口带 _t 时间戳且响应头是 no-store，
  // 若把 URL 直接给 <img>，预载的那份下载无法复用，显示层会再全量下载一次并在下载
  // 过程中自上而下渐进绘制（肉眼就是「从上往下加载」）。blob 已在本地内存里，
  // 解码完成后一次性整帧上屏，不下载两次、不渐进绘制；模块缓存里存的也是 blob URL，
  // 再次开窗时连网络都不走，真正的 0ms。
  const loadSingleFrame = useCallback(async () => {
    if (inFlightRef.current) return;
    inFlightRef.current = true;
    if (!_SNAPSHOT_CACHE.has(targetMid)) setLoading(true);
    try {
      const lastEtag = _ETAG_CACHE.get(targetMid);
      let blob: Blob | undefined;
      let newEtag: string | null | undefined;
      let is304 = false;

      // 1. 直连优先：盒子节点直接从美西拉取，砍掉 controller 跨洋折返链路
      try {
        const direct = await fetchDirectViewport(targetMid, lastEtag);
        if (direct) {
          if (direct.status === 304) {
            is304 = true;
          } else if (direct.blob) {
            blob = direct.blob;
            newEtag = direct.etag;
          }
        }
      } catch {
        /* direct 异常平滑回退网关 */
      }

      // 2. 网关回退：直连未命中（本机账号如 agent-alpha 或直连熔断）走后端网关
      if (!is304 && !blob) {
        const headers: Record<string, string> = {};
        if (lastEtag) headers["If-None-Match"] = lastEtag;
        const resp = await fetch(viewportUrl(targetMid), { cache: "no-store", headers });
        if (resp.status === 304) {
          is304 = true;
        } else if (resp.ok) {
          newEtag = resp.headers.get("ETag");
          blob = await resp.blob();
        } else {
          throw new Error(`HTTP ${resp.status}`);
        }
      }

      if (is304) {
        failCountRef.current = 0;
        setErr(null);
        return;
      }

      if (!blob) return;

      if (newEtag) _ETAG_CACHE.set(targetMid, newEtag);

      // 硬件级加速：优先通过 createImageBitmap (Worker/Offscreen) 解码并在 Canvas 绘制，0ms 零 DOM 抖动
      if (typeof createImageBitmap !== "undefined" && canvasRef.current) {
        try {
          const bmp = await createImageBitmap(blob);
          const cvs = canvasRef.current;
          if (cvs) {
            if (cvs.width !== bmp.width || cvs.height !== bmp.height) {
              cvs.width = bmp.width;
              cvs.height = bmp.height;
            }
            const ctx = cvs.getContext("2d");
            if (ctx) {
              ctx.drawImage(bmp, 0, 0);
              setHasCanvasFrame(true);
            }
          }
          bmp.close();
        } catch {
          // 降级到常规 probe.decode() + img
        }
      }

      const objUrl = URL.createObjectURL(blob);
      const probe = new Image();
      probe.src = objUrl;
      try { await probe.decode(); } catch { /* 解码失败也照常替换 */ }
      const prev = _SNAPSHOT_CACHE.get(targetMid);
      _SNAPSHOT_CACHE.set(targetMid, objUrl);
      setSnapshotSrc(objUrl);
      setCachedFrame(objUrl);
      if (prev && prev !== objUrl && prev.startsWith("blob:")) {
        setTimeout(() => URL.revokeObjectURL(prev), 2000);
      }
      failCountRef.current = 0;
      setErr(null);
    } catch {
      failCountRef.current += 1;
      if (failCountRef.current >= 3) {
        setErr("画面建立连接中，正在自动重试…");
      }
    } finally {
      inFlightRef.current = false;
      setLoading(false);
    }
  }, [targetMid]);

  // 当 machineId 改变时更新 cachedFrame
  useEffect(() => {
    setHasCanvasFrame(false);
    const cached = _SNAPSHOT_CACHE.get(targetMid) ?? _SNAPSHOT_CACHE.get("agent-alpha");
    if (cached) {
      setCachedFrame(cached);
      setSnapshotSrc(cached);
    }
  }, [targetMid]);

  // 视口打开时：立刻抓一帧快照保底，并保证流与快照同步
  useEffect(() => {
    if (!isOpen) return;
    loadSingleFrame();
  }, [isOpen, targetMid, loadSingleFrame]);

  // 快照轮询（默认模式）：视口打开且非 MJPEG 流时，每秒拉一帧快照；标签页隐藏时暂停，
  // 回到可见立即刷新一帧。快照是短请求，用完即释放，不长期占用连接。
  useEffect(() => {
    if (!isOpen || streamActive) return;
    const tick = () => {
      if (!document.hidden) loadSingleFrame();
    };
    const onVisible = () => {
      if (!document.hidden) loadSingleFrame();
    };
    const timer = setInterval(tick, 1000);
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [isOpen, streamActive, loadSingleFrame]);

  // 手动刷新：流模式则重连视频流；快照模式则抓取单帧
  const handleRefresh = useCallback(() => {
    setLoading(true);
    setErr(null);
    loadSingleFrame();
    if (streamActive) {
      setStreamKey((k) => k + 1);
    }
  }, [streamActive, loadSingleFrame]);

  // 全局键盘热键支持：F 切换全屏、R 手动刷新（ESC 开关由 useEscViewportToggle 统一处理）
  useEffect(() => {
    if (!isOpen) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement) return;
      if (e.key === "f" || e.key === "F") {
        e.preventDefault();
        setExpanded((prev) => !prev);
      } else if (e.key === "r" || e.key === "R") {
        e.preventDefault();
        handleRefresh();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [isOpen, onClose, handleRefresh]);

  if (!isOpen) return null;

  const currentStreamUrl = streamActive
    ? `${viewportStreamUrl(targetMid)}?_k=${streamKey}`
    : null;

  return (
    <div
      role="region"
      aria-label="无头浏览器实时视口"
      className={cn(
        "select-none",
        expanded
          ? "fixed inset-0 z-50 flex flex-col bg-black/80 p-1 backdrop-blur-sm sm:p-2 animate-[dsp-fade_var(--dur-2)_var(--ease-out)]"
          : "border-b border-line bg-panel/95 backdrop-blur p-3"
      )}
      onClick={(e) => {
        // 全屏模式下点击外部阴影背景关闭
        if (expanded && e.target === e.currentTarget) {
          onClose();
        }
      }}
    >
      <div
        className={cn(
          "mx-auto flex flex-col gap-2",
          expanded
            ? "h-full w-full rounded-2xl border border-line bg-panel p-2 sm:p-2.5 shadow-pop overflow-hidden"
            : "max-w-[860px]"
        )}
      >
        {/* 顶部控制栏 */}
        <div className="flex shrink-0 items-center justify-between text-body-sm">
          <div className="flex items-center gap-2">
            <Camera className="size-4 text-accent-ink" />
            <span className="font-semibold text-fg">浏览器实时视口 · {targetMid}</span>

            {/* 实时视频流状态浮标 */}
            <span
              className={cn(
                "inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-caption font-medium transition-colors",
                streamActive ? "bg-ok-soft text-ok-ink" : "bg-active text-muted"
              )}
            >
              <span
                className={cn(
                  "size-1.5 rounded-full",
                  streamActive ? "bg-dot-ok dot-live" : "bg-faint"
                )}
              />
              {streamActive ? "实时视频推流 (4 fps)" : "快照刷新 (1 fps)"}
            </span>

            <kbd className="hidden sm:inline-block rounded-[5px] border border-line-2 bg-panel px-1.5 py-0.5 text-caption font-mono text-muted">
              ESC 开/关
            </kbd>
          </div>

          <div className="flex items-center gap-1.5">
            {/* 实时推流 / 暂停开关 */}
            <button
              type="button"
              onClick={() => {
                if (streamActive) {
                  setStreamActive(false);
                  loadSingleFrame();
                } else {
                  setStreamActive(true);
                  setStreamKey((k) => k + 1);
                }
              }}
              className={cn(
                "tap inline-flex items-center gap-1 rounded-md px-2 py-1 text-caption font-medium transition-colors duration-[var(--dur-1)]",
                streamActive ? "bg-accent-soft text-accent-ink" : "text-muted hover:bg-hover hover:text-fg"
              )}
              title={streamActive ? "点击暂停视频推流（节省流量与性能）" : "点击启动 4 fps 原生视频推流"}
            >
              {streamActive ? (
                <>
                  <Pause className="size-3" />
                  <span>暂停推流</span>
                </>
              ) : (
                <>
                  <Play className="size-3" />
                  <span>启动推流</span>
                </>
              )}
            </button>

            <IconBtn
              s="iconSm"
              label="立即刷新画面 (R)"
              onClick={handleRefresh}
            >
              <RefreshCw className={cn("size-3.5", loading && "animate-spin text-accent-ink")} />
            </IconBtn>

            <IconBtn
              s="iconSm"
              label={expanded ? "还原小窗 (F)" : "放大全屏 (F)"}
              onClick={() => setExpanded(!expanded)}
            >
              {expanded ? <Minimize2 className="size-3.5" /> : <Maximize2 className="size-3.5" />}
            </IconBtn>

            <IconBtn s="iconSm" label="关闭视口 (ESC)" onClick={onClose}>
              <X className="size-3.5" />
            </IconBtn>
          </div>
        </div>

        {/* 视口渲染主体：原生 MJPEG 极速推流 + 0ms 历史帧保温底图 */}
        <div className="relative flex min-h-0 flex-1 items-center justify-center overflow-hidden rounded-xl border border-line bg-black/95 shadow-inner">
          {/* Canvas 硬件加速渲染层：利用 createImageBitmap 异步解码，零 DOM 重排，GPU 纹理加速 */}
          <canvas
            ref={canvasRef}
            className={cn(
              "absolute inset-0 h-full w-full rounded-lg object-contain",
              !hasCanvasFrame && "hidden"
            )}
          />

          {/* 快照兜底层（已解码的 Blob URL / 历史快照）：Canvas 尚未就绪或环境不支持时自动回退 */}
          {(cachedFrame || snapshotSrc) && !hasCanvasFrame && (
            <img
              src={snapshotSrc || cachedFrame || ""}
              alt="浏览器网页端视口画面"
              className="absolute inset-0 h-full w-full rounded-lg object-contain"
            />
          )}

          {/* 表层原生视频流：streamActive 时自然流式呈现 4~6 fps 动效，无需 onLoad */}
          {streamActive && currentStreamUrl && (
            <img
              key={`stream-${targetMid}-${streamKey}`}
              src={currentStreamUrl}
              alt="浏览器网页端实时视频流"
              className="relative z-10 h-full w-full rounded-lg object-contain shadow-sm"
              onError={() => {
                setStreamActive(false);
                loadSingleFrame();
                setErr("视频流直连异常，已自动切换为单帧模式");
              }}
            />
          )}

          {/* 仅在首次进入且完全没有快照时提示 */}
          {!cachedFrame && !snapshotSrc && (
            <div className="flex items-center gap-2 text-body text-white/70">
              <RefreshCw className="size-4 animate-spin text-accent-ink" />
              <span>正在获取浏览器视口画面…</span>
            </div>
          )}

          {loading && (
            <div className="absolute top-3 right-3 z-20 flex items-center gap-1.5 rounded-full bg-black/60 px-2.5 py-1 text-caption font-medium text-white/90 backdrop-blur">
              <RefreshCw className="size-3 animate-spin text-accent-ink" />
              <span>同步中…</span>
            </div>
          )}

          {err && (
            <div className="absolute bottom-3 left-1/2 z-20 -translate-x-1/2 flex items-center gap-2 rounded-lg border border-warn/30 bg-warn-soft px-3 py-1.5 text-body-sm text-warn-ink shadow-pop">
              <AlertCircle className="size-3.5" />
              <span>{err}</span>
              <button
                type="button"
                onClick={handleRefresh}
                className="ml-1 font-medium underline underline-offset-2"
              >
                重试
              </button>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
