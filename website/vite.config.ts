import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// `base: './'` emits relative asset URLs, so the same dist/ works on a domain
// root, a GitHub Pages project subpath, Cloudflare Pages or Vercel.
export default defineConfig({
  base: "./",
  plugins: [react()],
  build: { outDir: "dist", sourcemap: false, chunkSizeWarningLimit: 600 },
});
