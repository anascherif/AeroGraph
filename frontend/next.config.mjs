import path from 'node:path'
import { fileURLToPath } from 'node:url'

/** @type {import('next').NextConfig} */
const nextConfig = {
  // The repo root has its own package.json (pitch deck tooling); pin the
  // app root so Next doesn't pick the wrong workspace.
  turbopack: {
    root: path.dirname(fileURLToPath(import.meta.url)),
  },
  images: {
    unoptimized: true,
  },
}

export default nextConfig
