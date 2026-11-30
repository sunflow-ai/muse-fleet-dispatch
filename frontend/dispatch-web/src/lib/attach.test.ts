import { ACCEPT, allowed, filesCaption, fmtSize, isImage, pickFiles, MAX_FILE_BYTES } from "./attach";

const mk = (name: string, type = "", size = 10) => new File([new Uint8Array(size)], name, { type });

describe("附件白名单", () => {
  it("后端支持的类型都放行", () => {
    for (const n of ["a.png", "a.JPG", "a.gif", "a.webp", "a.pdf", "a.md", "a.json", "a.html", "a.svg", "a.txt", "a.py", "a.zip", "a.docx", "a.xlsx", "a.pptx", "a.gz", "a.csv"]) expect(allowed(mk(n))).toBe(true);
  });
  it("不支持的类型、空文件、超 25MB 拒收", () => {
    expect(allowed(mk("a.exe", "application/x-msdownload"))).toBe(false);
    expect(allowed(mk("a.doc", "application/msword"))).toBe(false);
    expect(allowed(mk("a.txt", "text/plain", 0))).toBe(false);
    expect(allowed({ name: "a.pdf", type: "application/pdf", size: MAX_FILE_BYTES + 1 })).toBe(false);
  });
  it("无扩展名时按 MIME：粘贴截图 image/png、text/*", () => {
    expect(allowed(mk("image", "image/png"))).toBe(true);
    expect(allowed(mk("clip", "text/plain"))).toBe(true);
  });
  it("最多 10 个，超出的给原因", () => {
    const r = pickFiles([mk("a.pdf"), mk("b.pdf"), mk("c.exe")], 9);
    expect(r.ok.map((f) => f.name)).toEqual(["a.pdf"]);
    expect(r.rejected.map((x) => x.why)).toEqual(["最多 10 个", "类型不支持"]);
  });
  it("缩略图只给位图；svg 走文件条", () => {
    expect(isImage(mk("a.png", "image/png"))).toBe(true);
    expect(isImage(mk("a.svg", "image/svg+xml"))).toBe(false);
    expect(isImage(mk("a.pdf", "application/pdf"))).toBe(false);
  });
  it("accept 含 pdf/docx/md，不再只有 image/*", () => {
    expect(ACCEPT).toContain(".pdf");
    expect(ACCEPT).toContain(".docx");
    expect(ACCEPT).toContain(".md");
    expect(ACCEPT).not.toContain("image/*");
  });
  it("大小与配文", () => {
    expect(fmtSize(512)).toBe("512 B");
    expect(fmtSize(2048)).toBe("2.0 KB");
    expect(fmtSize(3 * 1024 * 1024)).toBe("3.0 MB");
    expect(filesCaption([mk("a.png", "image/png")])).toBe("📷 图片：a.png");
    expect(filesCaption([mk("a.png", "image/png"), mk("b.pdf")])).toBe("📎 文件：a.png、b.pdf");
  });
});
