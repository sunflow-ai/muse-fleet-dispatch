import { createHash } from "node:crypto";
import { sha256Hex } from "./sha256";

const enc = (s: string) => new TextEncoder().encode(s);

describe("纯 JS SHA-256", () => {
  it("标准向量", () => {
    expect(sha256Hex(enc(""))).toBe("e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855");
    expect(sha256Hex(enc("abc"))).toBe("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
    expect(sha256Hex(enc("abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq"))).toBe("248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1");
  });
  it("0–300 字节每个长度都与 node crypto 一致（覆盖所有补位边界）", () => {
    for (let n = 0; n <= 300; n++) {
      const b = new Uint8Array(n).map((_, i) => (i * 31 + 7) & 0xff);
      expect(sha256Hex(b)).toBe(createHash("sha256").update(b).digest("hex"));
    }
  });
  it("ArrayBuffer、带偏移的子视图都行；3MB 随机数据与 node 一致", () => {
    const big = new Uint8Array(3 * 1024 * 1024 + 17);
    for (let i = 0; i < big.length; i++) big[i] = (i * 2654435761) >>> 24;
    expect(sha256Hex(big.buffer)).toBe(createHash("sha256").update(big).digest("hex"));
    const sub = big.subarray(5, 5 + 200);
    expect(sha256Hex(sub)).toBe(createHash("sha256").update(sub).digest("hex"));
  });
});
