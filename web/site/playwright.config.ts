import { defineConfig, devices } from "@playwright/test";

const executablePath = process.env.CHROMIUM_PATH;

// Runs the built page on the simulated booking server. One worker: the server holds one booking at a time.
export default defineConfig({
  testDir: "tests",
  workers: 1,
  forbidOnly: !!process.env.CI,
  use: { baseURL: "http://localhost:8788", launchOptions: executablePath ? { executablePath } : {} },
  projects: [
    { name: "desktop", use: { viewport: { width: 1280, height: 900 } } },
    { name: "phone", use: { ...devices["Pixel 7"] } },
  ],
  webServer: {
    command: "uv run demo/run.py",
    cwd: "../..",
    url: "http://localhost:8788/healthz",
    reuseExistingServer: !process.env.CI,
  },
});
