import { bytes, cn, download, hashStr, hueOf, idemKey, initials, isMac, safeJson, str, typingIn } from "./util";

describe("util", () => {
  it("cn 合并并去冲突", () => { expect(cn("px-2", false && "x", "px-4")).toBe("px-4"); });
  it("idemKey 满足服务端 8–80 位字母数字 ._:-", () => {
    const k = idemKey("msg");
    expect(k).toMatch(/^[A-Za-z0-9._:-]{8,80}$/);
    expect(idemKey()).toMatch(/^web-/);
    expect(idemKey()).not.toBe(idemKey());
  });
  it("bytes", () => {
    expect(bytes(-1)).toBe("");
    expect(bytes("x")).toBe("");
    expect(bytes(12)).toBe("12 B");
    expect(bytes(2048)).toBe("2.0 KB");
    expect(bytes(20480)).toBe("20 KB");
    expect(bytes(3 * 1024 * 1024)).toBe("3.0 MB");
  });
  it("safeJson / str", () => {
    expect(safeJson('{"a":1}')).toEqual({ a: 1 });
    expect(safeJson("[1]")).toEqual([1]);
    expect(safeJson("1")).toBeNull();
    expect(safeJson("{bad")).toBeNull();
    expect(safeJson(5)).toBeNull();
    expect(str("a")).toBe("a");
    expect(str(3)).toBe("3");
    expect(str(null)).toBe("");
  });
  it("头像：哈希稳定、色相来自色板、首字规则与 ui3 一致", () => {
    expect(hashStr("hatch")).toBe(hashStr("hatch"));
    expect([281, 250, 222, 196, 172, 148, 96, 64, 38, 14, 352, 322]).toContain(hueOf("hatch"));
    expect(initials("")).toBe("?");
    expect(initials("主力机")).toBe("主");
    expect(initials("🚀 rocket")).toBe("🚀");
    expect(initials("hark-cloud-1")).toBe("HC");
    expect(initials("muse")).toBe("MU");
    expect(initials("--")).toBe("-");
    expect(initials("é")).toBe("é");
  });
  it("download 建一次性链接", () => {
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    URL.createObjectURL = vi.fn(() => "blob:x");
    URL.revokeObjectURL = vi.fn();
    vi.useFakeTimers();
    download("a.md", "# x");
    vi.runAllTimers();
    expect(click).toHaveBeenCalled();
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:x");
    download("b.txt", "x", "text/plain");
    vi.useRealTimers();
    click.mockRestore();
  });
  it("isMac / typingIn", () => {
    expect(typeof isMac()).toBe("boolean");
    expect(typingIn(null)).toBe(false);
    expect(typingIn({} as EventTarget)).toBe(false);
    expect(typingIn(document.createElement("input"))).toBe(true);
    expect(typingIn(document.createElement("div"))).toBe(false);
    const d = document.createElement("div");
    Object.defineProperty(d, "isContentEditable", { value: true });
    expect(typingIn(d)).toBe(true);
  });
});
