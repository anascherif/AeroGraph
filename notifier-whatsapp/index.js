// AeroGraph WhatsApp bridge (whatsapp-web.js)
// -------------------------------------------
// Small local HTTP service that lets the Python backend send WhatsApp
// messages (text + up to 3 JPEG photos) through WhatsApp Web, driven by
// whatsapp-web.js in headless Chromium.
//
// Contract:
//   POST /send     (requires X-Bridge-Secret)
//     body: { phone: "21612345678", text: "...", images_base64: ["...", ...] }
//     resp: { ok: true | false, detail: string }
//
//   GET  /qr       (requires X-Bridge-Secret)
//     resp: { qr: "<data-uri>" | null, authenticated: bool }
//
//   GET  /health
//     resp: { ok: true, ready_to_send: bool }
//
// Security:
//   - Listens on 127.0.0.1 only and rejects requests whose Host header is
//     not localhost, so a web page cannot reach it via DNS rebinding.
//   - Every request except /health must carry X-Bridge-Secret matching
//     WHATSAPP_BRIDGE_SECRET (read from the environment or ../.env). The
//     bridge refuses to start without one.
//
// Linking: on first run a QR code is written to ./qr.png; scan it from the
// phone (WhatsApp > Settings > Linked devices > Link a device). The session
// is kept in ./auth/ (gitignored) so later runs start without a QR.

import express from "express"
import pkg from "whatsapp-web.js"
import QRCode from "qrcode"
import { createHash, timingSafeEqual } from "node:crypto"
import { existsSync, readFileSync, unlinkSync } from "node:fs"
import { dirname, join } from "node:path"
import { fileURLToPath } from "node:url"

const { Client, LocalAuth, MessageMedia } = pkg

const HERE = dirname(fileURLToPath(import.meta.url))

// --- Configuration -----------------------------------------------------------
// Fill in values missing from the environment from ./.env, then ../.env (the
// backend's), so one .env file can configure both sides.
function loadDotEnv(path) {
  if (!existsSync(path)) return
  for (const line of readFileSync(path, "utf8").split(/\r?\n/)) {
    const m = line.match(/^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$/)
    if (!m || line.trimStart().startsWith("#")) continue
    const [, key, raw] = m
    if (process.env[key] !== undefined) continue
    process.env[key] = raw.replace(/^(['"])(.*)\1$/, "$2")
  }
}
loadDotEnv(join(HERE, ".env"))
loadDotEnv(join(HERE, "..", ".env"))

const SECRET = process.env.WHATSAPP_BRIDGE_SECRET || ""
const PORT = Number(process.env.WA_BRIDGE_PORT || 7878)
const HOST = "127.0.0.1"
const QR_PNG_PATH = join(HERE, "qr.png")

if (SECRET.length < 16) {
  console.error(
    "[whatsapp] WHATSAPP_BRIDGE_SECRET is missing or shorter than 16 characters.\n" +
      "[whatsapp] Generate one with:  node -e \"console.log(require('crypto').randomBytes(24).toString('hex'))\"\n" +
      "[whatsapp] and put the same value in the project .env for the backend.",
  )
  process.exit(1)
}

// --- Helpers -----------------------------------------------------------------
const digest = (s) => createHash("sha256").update(String(s)).digest()
const SECRET_DIGEST = digest(SECRET)

function secretMatches(supplied) {
  // Compare fixed-length digests so the comparison time does not depend on
  // where the strings first differ (or on their lengths).
  return typeof supplied === "string" && timingSafeEqual(digest(supplied), SECRET_DIGEST)
}

function maskPhone(digits) {
  const d = String(digits)
  return d.length > 3 ? `${"*".repeat(d.length - 3)}${d.slice(-3)}` : "***"
}

const MAX_TEXT_CHARS = 4000
const MAX_IMAGES = 3
const MAX_IMAGE_B64_CHARS = 3 * 1024 * 1024
const ALLOWED_HOSTS = new Set([`127.0.0.1:${PORT}`, `localhost:${PORT}`, `[::1]:${PORT}`])

// --- WhatsApp client -------------------------------------------------------
let qrDataUri = null
let ready = false

const client = new Client({
  authStrategy: new LocalAuth({ dataPath: join(HERE, "auth") }),
  puppeteer: {
    headless: true,
    args: ["--no-sandbox", "--disable-setuid-sandbox", "--disable-dev-shm-usage", "--disable-gpu"],
  },
})

client.on("qr", async (qr) => {
  try {
    qrDataUri = await QRCode.toDataURL(qr, { width: 480, margin: 2 })
    await QRCode.toFile(QR_PNG_PATH, qr, { width: 480, margin: 2 })
    console.log(`[whatsapp] QR code saved to ${QR_PNG_PATH}. Scan it from WhatsApp > Linked devices.`)
  } catch (e) {
    console.error("[whatsapp] Failed to render QR:", e.message)
  }
})

client.on("ready", () => {
  ready = true
  qrDataUri = null
  if (existsSync(QR_PNG_PATH)) {
    try {
      unlinkSync(QR_PNG_PATH)
    } catch {}
  }
  console.log("[whatsapp] Linked and ready to send.")
})

client.on("authenticated", () => console.log("[whatsapp] Authenticated; session saved."))
client.on("auth_failure", (msg) => console.error("[whatsapp] Auth failure:", msg))
client.on("disconnected", (reason) => {
  ready = false
  console.warn("[whatsapp] Disconnected:", reason)
})

client.initialize().catch((e) => console.error("[whatsapp] initialize() failed:", e))

// --- HTTP server -------------------------------------------------------------
const app = express()
app.disable("x-powered-by")

app.use((req, res, next) => {
  if (!ALLOWED_HOSTS.has(String(req.headers.host || "").toLowerCase())) {
    return res.status(403).json({ ok: false, detail: "forbidden host" })
  }
  next()
})

app.get("/health", (req, res) => {
  res.json({ ok: true, ready_to_send: ready })
})

app.use((req, res, next) => {
  if (!secretMatches(req.get("X-Bridge-Secret"))) {
    return res.status(401).json({ ok: false, detail: "missing or wrong X-Bridge-Secret" })
  }
  next()
})

app.use(express.json({ limit: "12mb" }))

app.get("/qr", (req, res) => {
  res.json({ qr: ready ? null : qrDataUri, authenticated: ready })
})

app.post("/send", async (req, res) => {
  const { phone, text, images_base64 } = req.body || {}
  const digits = String(phone || "").replace(/[^0-9]/g, "")
  if (!/^[0-9]{5,15}$/.test(digits)) {
    return res.status(400).json({ ok: false, detail: "phone must be 5-15 digits" })
  }
  if (typeof text !== "string" || !text.trim() || text.length > MAX_TEXT_CHARS) {
    return res.status(400).json({ ok: false, detail: `text must be 1-${MAX_TEXT_CHARS} characters` })
  }
  const images = Array.isArray(images_base64) ? images_base64.slice(0, MAX_IMAGES) : []
  if (images.some((b64) => typeof b64 !== "string" || b64.length > MAX_IMAGE_B64_CHARS)) {
    return res.status(400).json({ ok: false, detail: "images must be base64 JPEG strings under 3 MB" })
  }
  if (!ready) {
    return res.status(503).json({ ok: false, detail: "WhatsApp is not linked yet (scan the QR code)" })
  }

  const chatId = `${digits}@c.us`
  try {
    await client.sendMessage(chatId, text)
  } catch (e) {
    console.error(`[whatsapp] text to ${maskPhone(digits)} failed:`, e?.message || e)
    return res.status(502).json({ ok: false, detail: "WhatsApp refused the message" })
  }

  let imagesSent = 0
  for (let i = 0; i < images.length; i++) {
    try {
      const raw = images[i].includes(",") ? images[i].split(",")[1] : images[i]
      const media = new MessageMedia("image/jpeg", raw, `frame${i}.jpg`)
      await client.sendMessage(chatId, media, {
        caption: i === 0 ? "Recent camera frames" : undefined,
      })
      imagesSent++
    } catch (e) {
      console.warn(`[whatsapp] image ${i} to ${maskPhone(digits)} failed:`, e?.message || e)
    }
  }

  console.log(`[whatsapp] alert sent to ${maskPhone(digits)} (${imagesSent} image(s))`)
  return res.json({ ok: true, detail: `sent (text + ${imagesSent} image(s))` })
})

app.use((err, req, res, next) => {
  // Body-parser errors (bad JSON, too large) end up here.
  const status = err?.status && err.status < 500 ? err.status : 500
  res.status(status).json({ ok: false, detail: status === 413 ? "request too large" : "bad request" })
})

app.listen(PORT, HOST, () => {
  console.log(`[whatsapp] bridge listening on http://${HOST}:${PORT}`)
  if (!ready) console.log("[whatsapp] Waiting for the device link (see qr.png)...")
})
