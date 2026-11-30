import { api, env } from "./api";

const orig = { ...env };
afterEach(() => { Object.assign(env, orig); });

describe("api.thread 窗口参数", () => {
  it("tail / before / since+after_turn 拼进 query，无参数时保持原路径", async () => {
    const urls: string[] = [];
    env.fetchFn = (async (u: string) => {
      urls.push(String(u));
      return new Response(JSON.stringify({ thread_id: "t", turns: [], cursor: 0 }), { headers: { "Content-Type": "application/json" } });
    }) as typeof fetch;
    await api.thread("thr 1", { tail: 10 });
    await api.thread("t2", { since: 5, afterTurn: "a b" });
    await api.thread("t3", { before: "x" });
    await api.thread("t4");
    expect(urls[0]).toContain("/threads/thr%201?tail=10");
    expect(urls[1]).toContain("/threads/t2?since=5&after_turn=a+b");
    expect(urls[2]).toContain("/threads/t3?before=x");
    expect(urls[3]).toContain("/threads/t4");
    expect(urls[3]).not.toContain("?");
  });
});
