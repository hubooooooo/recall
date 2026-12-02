import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { fileURLToPath } from "node:url";

// The Recall web service serves the build: /app is the page, /static/app/assets/* the hashed files.
export default defineConfig({
  base: "/static/app/",
  plugins: [react(), tailwindcss()],
  resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },
  build: {
    outDir: "../static/app",
    // Keep the previous build's hashed files: a page opened before a deploy still loads its pages.
    // scripts/prune-assets.mjs removes the ones nothing has referenced for a week.
    emptyOutDir: false,
    modulePreload: { polyfill: false },  // no inline script in the page
    chunkSizeWarningLimit: 1200,
  },
  server: {
    port: 5180,
    proxy: { "/api": "http://127.0.0.1:8787" },  // dev only: talk to the running Recall
  },
});
