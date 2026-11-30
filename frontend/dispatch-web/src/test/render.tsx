// 组件测试：用真实路由表 + 假服务端渲染整个应用（内存路由）。
import { render } from "@testing-library/react";
import { createMemoryRouter } from "react-router";
import { App, routes } from "@/app/App";
import { makeClient } from "@/data/queries";
import { install, FakeES, type FakeServer } from "./server";
import { useUI } from "@/store/ui";

export function renderApp(path = "/", srv: FakeServer = install()) {
  // 列表默认自动隐藏（产品行为）；测试从「用户已展开列表」的状态开始，需要验证自动隐藏的用例自行收起。
  useUI.setState({ preview: null, paletteOpen: false, helpOpen: false, pending: {}, drafts: {}, seen: {}, manualCopy: null, sessionsCollapsed: false });
  const qc = makeClient();
  qc.setDefaultOptions({ queries: { ...qc.getDefaultOptions().queries, retry: false } });
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  const r = render(<App qc={qc} router={router} />);
  return { ...r, srv, qc, router, es: () => FakeES.last() };
}
