// 长串换行策略（2026-11-06 线上发现：实时事件里 tiger-smartbroproton 被 flex 压缩后在连字符处断成两行）。
// jsdom 不排版，这里锁 class 与 title；真实排版（单行高度、无横向溢出）由 e2e/longnames.spec.ts 量。
import { screen, within } from "@testing-library/react";
import { renderApp } from "@/test/render";
import { install } from "@/test/server";
import { fx } from "@/test/data";

const LONG = "tiger-smartbroproton-workstation-01";
const TASK = "tsk_0123456789abcdef0123456789abcdef";

function setup() {
  const s = install();
  const m0 = s.machines.machines.find((m) => m.id === "muse-3")!;
  m0.alias = LONG;
  const ov = fx.overview();
  ov.feed = [{ ...ov.feed[0]!, id: 9001, machine_id: "muse-3", kind: "system", title: "[测试] 一个非常非常长的任务标题，后面还有路径 ~/hark-jobs/dispatch-proposals/muse-3/proposal.md",
    text: `由 agent-zeta 委托（父任务 ${TASK}），等待 muse-3 认领 https://dispatch.example.com/workbench/dispatch/#/t/${TASK}`, thread_id: TASK, task_id: TASK }];
  s.routes.unshift(["GET", /\/overview$/, () => ov]);
  return s;
}

describe("长机器名 / 长 id / 路径 / URL 不折行", () => {
  it("实时事件：机器名单行省略 + title 带全名与 id；标签不收缩；标题与预览单行省略并带 title", async () => {
    renderApp("/", setup());
    const feed = await screen.findByRole("list", { name: "实时事件" });
    const name = await within(feed).findByTestId("feed-name");
    expect(name).toHaveTextContent(LONG);
    expect(name).toHaveAttribute("title", `${LONG}（muse-3）`);
    expect(name.className).toMatch(/\btruncate\b/);
    expect(name.className).toMatch(/\bshrink-0\b/);
    expect(name.className).toMatch(/max-w-\[45%\]/);
    const line = name.parentElement!;
    expect(line.className).toMatch(/whitespace-nowrap/);
    expect(line.className).toMatch(/\bmin-w-0\b/);
    const pill = name.nextElementSibling!;
    expect(pill.className).toMatch(/\bshrink-0\b/);
    const title = pill.nextElementSibling!;
    expect(title.className).toMatch(/\btruncate\b/);
    expect(title.getAttribute("title")).toContain("~/hark-jobs/dispatch-proposals/muse-3/proposal.md");
    const preview = line.nextElementSibling!;
    expect(preview.className).toMatch(/\btruncate\b/);
    expect(preview.getAttribute("title")).toContain(TASK);
  });

  it("没有别名的机器：title 只放 id 本身", async () => {
    const s = setup();
    s.machines.machines.find((m) => m.id === "muse-3")!.alias = null;
    renderApp("/", s);
    const feed = await screen.findByRole("list", { name: "实时事件" });
    const name = await within(feed).findByTestId("feed-name");
    expect(name.getAttribute("title")).toBe(name.textContent);
  });
});
