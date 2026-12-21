import type { MetadataRoute } from "next"

// Built once, so `pnpm build:static` can export it as a file.
export const dynamic = "force-static"

export default function manifest(): MetadataRoute.Manifest {
  return {
    name: "AeroGraph",
    short_name: "AeroGraph",
    description:
      "Spatial memory for blind and low-vision people: obstacle alerts, \"where is my…\" answers and a safety check.",
    // Installed on a phone, it opens the walking screen.
    start_url: "/phone/",
    display: "standalone",
    orientation: "any",
    background_color: "#1a1d24",
    theme_color: "#1a1d24",
    icons: [
      { src: "/icon-192x192.png", sizes: "192x192", type: "image/png" },
      { src: "/icon-512x512.png", sizes: "512x512", type: "image/png" },
      { src: "/icon-512x512.png", sizes: "512x512", type: "image/png", purpose: "maskable" },
    ],
  }
}
