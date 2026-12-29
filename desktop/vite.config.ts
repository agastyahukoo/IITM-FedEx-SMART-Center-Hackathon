import { fileURLToPath } from "node:url";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

const shared = (name: string) => fileURLToPath(new URL(`../ui/node_modules/${name}`, import.meta.url));

export default defineConfig(({ mode }) => ({
  plugins: [react()],
  resolve: {
    alias: [
      { find: /^react$/, replacement: shared("react") },
      { find: /^react-dom$/, replacement: shared("react-dom") },
      { find: /^react-dom\/client$/, replacement: shared("react-dom/client.js") },
      { find: /^react\/jsx-runtime$/, replacement: shared("react/jsx-runtime.js") },
      { find: /^react\/jsx-dev-runtime$/, replacement: shared("react/jsx-dev-runtime.js") },
      { find: /^@radix-ui\/react-dialog$/, replacement: shared("@radix-ui/react-dialog") },
      { find: /^lucide-react$/, replacement: shared("lucide-react") },
    ],
  },
  server: { fs: { allow: [".."] }, port: 5199, strictPort: true },
  build: {
    outDir: mode === "html" ? "dist-html" : "dist",
    emptyOutDir: true,
    chunkSizeWarningLimit: 6000,
    assetsInlineLimit: mode === "html" ? Number.MAX_SAFE_INTEGER : 4096,
    modulePreload: mode === "html" ? false : undefined,
    rollupOptions: { output: { inlineDynamicImports: true } },
  },
  test: { environment: "node", include: ["src/**/*.test.ts"] },
}));
