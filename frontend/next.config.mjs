import path from 'node:path'
import { fileURLToPath } from 'node:url'

/** @type {import('next').NextConfig} */
const nextConfig = {
  // Other folders in the repo have their own package.json; pin the app root
  // so Next doesn't pick the wrong workspace.
  turbopack: {
    root: path.dirname(fileURLToPath(import.meta.url)),
  },
  images: {
    unoptimized: true,
  },
  // `pnpm build:static`: plain files the backend serves (see scripts/build-static.mjs).
  ...(process.env.AEROGRAPH_STATIC_EXPORT === '1' ? { output: 'export', trailingSlash: true } : {}),
}

export default nextConfig
