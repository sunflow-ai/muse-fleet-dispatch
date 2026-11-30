// scen8f：PdfView 渲染兜底分支——没有 2D 上下文、devicePixelRatio 为 0、卸载后页面才到、正常渲染并取消。
import { act, render as rtl, screen, waitFor } from "@testing-library/react";
import * as Tip from "@radix-ui/react-tooltip";
import type { ReactElement } from "react";
import PdfView from "./PdfView";
import type { FileMeta } from "@/lib/types";

let pageDelay: Promise<void> = Promise.resolve();
const cancel = vi.fn();
vi.mock("pdfjs-dist", () => ({
  GlobalWorkerOptions: { workerSrc: "" },
  getDocument: () => ({
    promise: Promise.resolve({
      numPages: 2, destroy: async () => undefined,
      getPage: async () => {
        await pageDelay;
        return { getViewport: ({ scale }: { scale: number }) => ({ width: 300 * scale, height: 400 * scale }),
          render: () => ({ promise: Promise.resolve(), cancel }) };
      },
    }),
  }),
}));

const render = (el: ReactElement) => rtl(<Tip.Provider>{el}</Tip.Provider>);
const f = { id: "f_pdf", name: "a.pdf", size: 10, mime: "application/pdf", kind: "pdf" } as unknown as FileMeta;
const okFetch = (async () => ({ ok: true, status: 200, arrayBuffer: async () => new Uint8Array([37, 80, 68, 70, 45]).buffer })) as unknown as typeof fetch;

describe("PdfView 兜底分支", () => {
  const oldFetch = globalThis.fetch;
  const oldCtx = HTMLCanvasElement.prototype.getContext;
  const oldDpr = window.devicePixelRatio;
  beforeEach(() => { globalThis.fetch = okFetch; });
  afterEach(() => {
    globalThis.fetch = oldFetch;
    HTMLCanvasElement.prototype.getContext = oldCtx;
    Object.defineProperty(window, "devicePixelRatio", { value: oldDpr, configurable: true });
    pageDelay = Promise.resolve();
  });

  it("没有 2D 上下文：不渲染也不报错；devicePixelRatio 为 0 按 1 算", async () => {
    Object.defineProperty(window, "devicePixelRatio", { value: 0, configurable: true });
    HTMLCanvasElement.prototype.getContext = (() => null) as unknown as typeof oldCtx;
    render(<PdfView f={f} />);
    const c = await screen.findByLabelText("第 1 页");
    await waitFor(() => expect((c as HTMLCanvasElement).width).toBeGreaterThan(0));
    expect((c as HTMLCanvasElement).style.width).toMatch(/px$/);
  });

  it("有上下文：渲染；卸载时取消渲染任务", async () => {
    HTMLCanvasElement.prototype.getContext = (() => ({})) as unknown as typeof oldCtx;
    const r = render(<PdfView f={f} />);
    await screen.findByLabelText("第 1 页");
    await waitFor(() => expect(screen.queryByLabelText("第 1 页")).toBeTruthy());
    await act(async () => { await Promise.resolve(); });
    r.unmount();
    expect(cancel).toHaveBeenCalled();
  });

  it("页面还没到就卸载：到了也不画", async () => {
    let open!: () => void;
    pageDelay = new Promise<void>((res) => { open = res; });
    HTMLCanvasElement.prototype.getContext = vi.fn(() => ({})) as unknown as typeof oldCtx;
    const r = render(<PdfView f={f} />);
    await screen.findByLabelText("第 1 页");
    r.unmount();
    await act(async () => { open(); await Promise.resolve(); await Promise.resolve(); });
    expect(HTMLCanvasElement.prototype.getContext).not.toHaveBeenCalled();
  });
});
