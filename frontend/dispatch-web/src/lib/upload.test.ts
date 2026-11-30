import { createHash } from "node:crypto";
import { install } from "@/test/server";
import { uploadImage } from "./api";

describe("uploadImage 不依赖 crypto.subtle（内网 http）", () => {
  it("crypto.subtle 为 undefined 时仍能算出 sha256 并完成 init", async () => {
    const srv = install();
    let initBody: Record<string, unknown> | null = null;
    srv.routes.unshift(["POST", /\/files\/init$/, (_m, body) => { initBody = body; return { ok: true, complete: true, file: { id: "f_0123456789abcdef" } }; }]);
    const desc = Object.getOwnPropertyDescriptor(globalThis.crypto, "subtle");
    Object.defineProperty(globalThis.crypto, "subtle", { configurable: true, get: () => undefined });
    try {
      const bytes = new TextEncoder().encode("hello dispatch");
      const r = await uploadImage("t_x", new File([bytes], "a.md", { type: "text/markdown" }));
      expect(r.id).toBe("f_0123456789abcdef");
      expect(initBody).toMatchObject({ name: "a.md", size: bytes.length, sha256: createHash("sha256").update(bytes).digest("hex") });
    } finally {
      if (desc) Object.defineProperty(globalThis.crypto, "subtle", desc);
    }
  });
});
