# Phone mode

The person walking needs only their Android phone. The phone's browser is
the camera, the microphone and the speaker; the laptop on the same Wi-Fi
does the detection, the memory and the answers. No app to install.

## Start it

On the laptop, once:

```bash
pip install -r backend/requirements.txt -r backend/requirements-visual.txt -r backend/requirements-phone.txt
corepack enable && (cd frontend && pnpm install)
```

Then, every time:

```bash
python scripts/phone_mode.py
```

It builds the dashboard if needed, makes an HTTPS certificate for the
laptop's Wi-Fi address (in `data/tls/`), creates an access token if
`AEROGRAPH_AUTH_TOKEN` is not set (kept in `data/phone-token.txt`), prints a
pairing link and QR code, and serves everything at `https://<laptop-ip>:8443`.

On the phone, scan the QR code with the camera app (or open the link in
Chrome). The first time, Chrome says the connection is not private: tap
**Advanced**, then **Proceed**. The certificate is made on the laptop, not
bought, so Chrome cannot vouch for it; the connection is still encrypted.
Allow the camera and the microphone when asked.

To remove the warning for good, install the laptop's certificate on the
phone: copy `data/tls/aerograph-ca.crt` to it, then **Settings → Security
→ Encryption & credentials → Install a certificate → CA certificate**.

## Use it

The screen has four controls, in the order TalkBack reads them:

| Control | What it does |
|---|---|
| **Ask a question** | Tap, ask ("where are my keys?"), tap again. The answer is spoken and shown. |
| **What is around me?** | One tap: what the camera sees now, closest first. |
| **Where are you?** | The place name for this walk, remembered for next time. |
| **Start walking / Stop walking** | Turns the phone's camera on and records the walk. |

While walking, obstacle warnings are spoken ("Chair ahead, within reach")
and the phone vibrates: a long double buzz for something close in the way.
The screen stays on, because a locked phone stops its camera. If the
laptop or Wi-Fi drops, the phone says so and reconnects by itself.

The safety check works as on the dashboard: after a likely fall the phone
asks "Are you okay?", and contacts are alerted only if nobody answers.

## What runs where

| On the phone | On the laptop |
|---|---|
| Camera frames, about 6 a second, 640 px JPEG | Object detection (YOLO11n) and the walk's memory |
| Recording questions | Speech-to-text with Parakeet V3, the offline model from [Handy](https://github.com/cjpais/handy); Groq when it fails or for "Are you okay?" answers, which can be Arabic |
| Speaking answers and warnings | Answers: from memory, or Groq / NVIDIA for open questions |
| Vibration | Object identities ("chair 1", "chair 2"), after [REMIND](https://github.com/cvar-vision-dl/remind-reid-tracker), on CLIP |

Audio and pictures go only to the laptop, except: a question goes to Groq if
the offline model fails, and the text of an open question goes to the
language model. Set `AEROGRAPH_STT_ENGINE=local` to keep all audio on the
laptop.

## Object identities

With CLIP installed (`requirements-visual.txt`), objects of one kind are
told apart by how they look: the dashboard labels boxes "chair 1", "chair 2",
and "how many chairs are there?" can be answered. People are never given
an identity. The thresholds are starting points for CLIP RN50; if one object
keeps getting two numbers, lower `AEROGRAPH_REID_NEW_THRESHOLD` (default
0.80); if two objects share one, raise it. `AEROGRAPH_REID=0` turns it off.

## Troubleshooting

| What you see | What to do |
|---|---|
| The page never loads | Phone and laptop on the same Wi-Fi? Some routers isolate guests: use the main network. |
| "The camera is blocked" | Chrome → ⋮ → Settings → Site settings → Camera: allow the laptop's address. |
| "needs its secure https address" | You opened `http://`. Use the `https://` link from the laptop. |
| "The laptop refused this phone" | The token changed. Scan the new QR code. |
| Answers say "from memory" | No language model key works; see `.env`. Memory answers still work offline. |
