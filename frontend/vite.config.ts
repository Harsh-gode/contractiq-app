import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// On Vercel the backend has its own address. Without it the site would build but never work.
if (process.env.VERCEL && !/^https:\/\/[^/]+\/?$/.test(process.env.VITE_API_BASE_URL ?? "")) {
  throw new Error("Set VITE_API_BASE_URL to the backend address, such as https://example.onrender.com");
}

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: { port: 5173, strictPort: true, proxy: { "/api": "http://127.0.0.1:8000" } },
});
