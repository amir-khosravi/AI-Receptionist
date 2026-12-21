import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// `npm run dev` serves the page on 5173 and passes API calls on. 8788 is the simulated booking
// (demo/run.py); set API_URL=http://localhost:8787 for the chat API with the live agent.
export default defineConfig({
  plugins: [react()],
  server: { proxy: { "/api": process.env.API_URL ?? "http://localhost:8788" } },
  test: { include: ["src/**/*.test.ts"] },
});
