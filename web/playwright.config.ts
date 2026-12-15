import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { defineConfig, devices } from "@playwright/test";

const port = Number(process.env.DROP_E2E_PORT ?? 8760);
// The server's mutation guard compares the browser's Origin with this exactly (127.0.0.1, not localhost).
const origin = `http://127.0.0.1:${port}`;
// Listener T, for the machine helpers in `e2e/agent.ts`, which compute the same port.
const tailnetPort = port + 1;

// One fresh, empty data directory per run. The config is also loaded by every worker process, which
// inherits the variable and so reuses the directory instead of making its own.
if (!process.env.DROP_E2E_DATA_DIR) {
  const dir = mkdtempSync(join(tmpdir(), "drop-e2e-"));
  process.env.DROP_E2E_DATA_DIR = dir;
  process.on("exit", () => rmSync(dir, { recursive: true, force: true }));
}

// The web app is built first unless the caller already built it (the CI job does, as its own step).
const build = process.env.DROP_E2E_WEB_BUILT ? "" : "pnpm -s -C web build --logLevel warn && ";

export default defineConfig({
  testDir: "e2e",
  globalSetup: "./e2e/global-setup.ts",
  // One server, one feed: tests run one after another and each starts from an empty feed.
  fullyParallel: false,
  workers: 1,
  retries: 0,
  forbidOnly: !!process.env.CI,
  reporter: process.env.CI ? [["list"], ["html", { open: "never" }]] : [["list"]],
  use: {
    baseURL: origin,
    trace: "retain-on-failure",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: {
    // Run from the repository root, so the server finds `web/dist` as the brief names it.
    cwd: "..",
    // All three listeners, as in production (M on the web port + 2): `main` binds loopback outside
    // prod. Its access log (paths and ids only) is on outside prod and lands in the piped output.
    command: `${build}uv run python -m drop.server.main`,
    url: `${origin}/healthz`,
    reuseExistingServer: false,
    timeout: 180_000,
    // Build errors (stdout) and server warnings and tracebacks (stderr) show.
    stdout: "pipe",
    stderr: "pipe",
    env: {
      DROP_ENV: "test",
      DROP_AUTH_MODE: "dev",
      DROP_OWNER_EMAILS: "owner@example.com",
      DROP_PUBLIC_ORIGIN: origin,
      DROP_WEB_DIST: "web/dist",
      DROP_DATA_DIR: process.env.DROP_E2E_DATA_DIR,
      DROP_WEB_PORT: String(port),
      DROP_TAILNET_PORT: String(tailnetPort),
      DROP_MCP_PORT: String(port + 2),
      DROP_TAILNET_USERS: "owner@example.com",
      DROP_LOG_LEVEL: "WARNING",
    },
  },
});
