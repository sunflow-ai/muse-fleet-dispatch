import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "@fontsource-variable/inter";
import "./styles/app.css";
import { App } from "./app/App";
import { makeClient, takePre } from "./data/queries";
import { loadSession } from "./lib/api";
import { applyTheme, useUI } from "./store/ui";

/** 旧版（ui3）地址 ?task=…&m=…&v=… 映射到新路由，已分享出去的链接继续能用。 */
export function legacyHash(search: string, hash: string): string | null {
  if (hash && hash !== "#" && hash !== "#/") return null;
  const q = new URLSearchParams(search);
  const task = q.get("task");
  const m = q.get("m");
  if (task) return "#/t/" + encodeURIComponent(task);
  if (m) return "#/m/" + encodeURIComponent(m);
  return null;
}

export function boot(el: HTMLElement) {
  const h = legacyHash(location.search, location.hash);
  if (h) history.replaceState(null, "", location.pathname + h);
  applyTheme(useUI.getState().theme);
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => applyTheme(useUI.getState().theme));
  void loadSession(takePre("s")).catch(() => undefined);
  const qc = makeClient();
  createRoot(el).render(<StrictMode><App qc={qc} /></StrictMode>);
  return qc;
}

/** 旧版 ui3：用部署前的 index.html 原样（classic.html）整页替换当前文档，版本号取页面里 dsp-classic 标记。 */
export function classicHtml(html: string, doc: Document = document): string {
  const v = (doc.querySelector('meta[name="dsp-classic"]')?.getAttribute("content") ?? "").replace(/^.*[?&]v=/, "");
  const ver = /^[0-9a-z]+$/.test(v) ? v : "classic";
  const bar = `<a href="?ui=new" id="dspNewUi" style="position:fixed;left:12px;bottom:12px;z-index:70;padding:6px 10px;border-radius:999px;font:12px/1.2 system-ui,sans-serif;background:#2f5bd3;color:#fff;text-decoration:none;box-shadow:0 4px 14px rgb(0 0 0 / .2)">旧版 · 切回新版</a>`;
  return html.replace(/__V__/g, ver).replace(/<\/body>/i, bar + "</body>");
}

export async function start(doc: Document = document) {
  const classic = (window as unknown as { __DSP_CLASSIC?: Promise<string> }).__DSP_CLASSIC;
  if (classic) {
    try {
      const html = classicHtml(await classic, doc);
      doc.open();
      doc.write(html);
      doc.close();
      return "classic";
    } catch {
      try { localStorage.removeItem("dispatch-ui"); } catch { /* ignore */ }
    }
  }
  const el = doc.getElementById("root");
  if (el) boot(el);
  return "react";
}

void start();
