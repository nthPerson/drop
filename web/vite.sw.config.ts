import { defineConfig } from "vite";

// The service worker, built after the app into the same `dist`: one classic script at the site root,
// `/sw.js`, its name never hashed (the page registers it by name, and the browser checks that URL for
// updates). It must not empty the app's build, nor copy `public/` a second time.
export default defineConfig({
  publicDir: false,
  build: {
    outDir: "dist",
    emptyOutDir: false,
    copyPublicDir: false,
    target: "es2022",
    lib: {
      entry: "src/sw/sw.ts",
      formats: ["iife"],
      name: "dropServiceWorker",
      fileName: () => "sw.js",
    },
  },
});
