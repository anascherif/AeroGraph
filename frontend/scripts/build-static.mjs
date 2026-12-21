// Builds the dashboard as static files in out/, for the backend to serve
// (AEROGRAPH_DASHBOARD_DIR=frontend/out): one HTTPS address for page and API,
// which a phone needs to use its camera and microphone.
import { spawnSync } from "node:child_process"

const result = spawnSync("next", ["build"], {
  stdio: "inherit",
  shell: process.platform === "win32",
  env: {
    ...process.env,
    AEROGRAPH_STATIC_EXPORT: "1",
    NEXT_PUBLIC_AEROGRAPH_API: process.env.NEXT_PUBLIC_AEROGRAPH_API || "same-origin",
  },
})
process.exit(result.status ?? 1)
