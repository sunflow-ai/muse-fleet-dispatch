// 附件白名单：与后端 dispatch/server/files.py 的 sniff 一致（真正的类型以服务端魔数嗅探为准，这里只做前置过滤）。
export const MAX_FILE_BYTES = 25 * 1024 * 1024;
export const MAX_FILES = 10;

const IMAGE_EXT = ["png", "jpg", "jpeg", "gif", "webp"];
const DOC_EXT = ["pdf"];
const TEXT_EXT = ["txt", "md", "markdown", "json", "csv", "log", "py", "js", "ts", "sh", "yaml", "yml", "toml", "ini",
  "sql", "xml", "html", "htm", "svg", "css", "diff", "patch"];
const ARCHIVE_EXT = ["zip", "docx", "xlsx", "pptx", "gz", "tgz"];
export const ALLOWED_EXT: readonly string[] = [...IMAGE_EXT, ...DOC_EXT, ...TEXT_EXT, ...ARCHIVE_EXT];
const ALLOWED_MIME = new Set(["image/png", "image/jpeg", "image/gif", "image/webp", "application/pdf",
  "application/zip", "application/gzip", "application/x-gzip"]);

/** <input type=file accept>：扩展名 + 常见 MIME（手机相册给图片时常没有扩展名）。 */
export const ACCEPT = [...ALLOWED_EXT.map((e) => "." + e), "image/png", "image/jpeg", "image/gif", "image/webp", "application/pdf"].join(",");

export const extOf = (name: string): string => { const i = name.lastIndexOf("."); return i > 0 ? name.slice(i + 1).toLowerCase() : ""; };

/** 只用于决定待发送区画缩略图还是文件条；svg 归文本（后端也按文本处理）。 */
export const isImage = (f: { name: string; type: string }): boolean =>
  /^image\/(png|jpeg|gif|webp)$/.test(f.type) || IMAGE_EXT.includes(extOf(f.name));

export function allowed(f: { name: string; type: string; size: number }): boolean {
  if (!(f.size > 0 && f.size <= MAX_FILE_BYTES)) return false;
  return ALLOWED_EXT.includes(extOf(f.name)) || ALLOWED_MIME.has(f.type) || f.type.startsWith("text/");
}

/** 分出可收的和被拒的（超 25MB、类型不支持、超过 10 个）。 */
export function pickFiles(list: File[], have: number): { ok: File[]; rejected: { f: File; why: string }[] } {
  const ok: File[] = [];
  const rejected: { f: File; why: string }[] = [];
  for (const f of list) {
    if (!(f.size > 0)) rejected.push({ f, why: "空文件" });
    else if (f.size > MAX_FILE_BYTES) rejected.push({ f, why: "超过 25MB" });
    else if (!allowed(f)) rejected.push({ f, why: "类型不支持" });
    else if (have + ok.length >= MAX_FILES) rejected.push({ f, why: `最多 ${MAX_FILES} 个` });
    else ok.push(f);
  }
  return { ok, rejected };
}

export function fmtSize(n: number): string {
  if (n < 1024) return n + " B";
  if (n < 1024 * 1024) return (n / 1024).toFixed(n < 10 * 1024 ? 1 : 0) + " KB";
  return (n / 1024 / 1024).toFixed(1) + " MB";
}

/** 纯附件消息的配文：全是图片用 📷，否则 📎。 */
export function filesCaption(files: { name: string; type: string }[]): string {
  if (!files.length) return "";
  const allImg = files.every(isImage);
  return `${allImg ? "📷 图片" : "📎 文件"}：${files.map((f) => f.name).join("、")}`;
}
