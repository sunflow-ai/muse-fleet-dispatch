/// <reference types="vitest" />
import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";
import tailwind from "@tailwindcss/vite";
import { fileURLToPath } from "node:url";

// 产物：dist/index.html + dist/app/**（带 hash）。部署到 controller static/dispatch/：index.html 由 dispatch.page() 下发（/dispatch/ 与 /workbench/dispatch/），
// 资源走 server.py 的 /static/ → 页面里统一写成 ../static/dispatch/app/…（相对页面，内网 / 公网两种前缀都对）。controller 不装 node、不构建。
// pdf.js worker 原名 .mjs：server.py 的 MIME 表只认 .js（未知扩展 octet-stream + nosniff 会让浏览器拒绝执行）→ 统一输出为 .js。
const APP = "../static/dispatch/app/";
function htmlBase(): Plugin {
  return {
    name: "dsp-html-base", apply: "build", enforce: "post",
    transformIndexHtml: (html) => html.replace(/(src|href)="\.\/app\//g, `$1="${APP}`),
  };
}

export default defineConfig({
  base: "./",
  plugins: [react(), tailwind(), htmlBase()],
  resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },
  build: {
    outDir: "dist", assetsDir: "app/assets", sourcemap: false, target: "es2022", modulePreload: false, cssCodeSplit: true,
    chunkSizeWarningLimit: 900, reportCompressedSize: false,
    rollupOptions: {
      output: {
        entryFileNames: "app/assets/[name]-[hash].js", chunkFileNames: "app/assets/[name]-[hash].js",
        assetFileNames: (a) => (/\.mjs$/.test(a.names?.[0] ?? "") ? "app/assets/[name]-[hash].js" : "app/assets/[name]-[hash][extname]"),
        manualChunks: (id) => {
          if (/node_modules\/(react|react-dom|scheduler)\//.test(id)) return "react";
          if (/node_modules\/(@tanstack\/(react-query|query-core)|zustand)\//.test(id)) return "data";
          if (/node_modules\/lucide-react\//.test(id)) return "icons";
          if (/node_modules\/(streamdown|remark|rehype|unified|micromark|mdast|unist|remend)\//.test(id)) return "streamdown";
          return undefined;
        },
      },
    },
  },
  test: {
    environment: "jsdom", globals: true, include: ["src/**/*.test.{ts,tsx}"], setupFiles: ["src/test/setup.ts"], css: false, testTimeout: 15000,
    coverage: {
      provider: "v8", include: ["src/**/*.{ts,tsx}"], exclude: ["src/**/*.test.{ts,tsx}", "src/test/**", "src/**/*.d.ts"],
      reporter: ["text", "json-summary", "html"], reportsDirectory: "coverage",
    },
  },
});
