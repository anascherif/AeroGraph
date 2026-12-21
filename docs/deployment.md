# Deploying AeroGraph

AeroGraph is self-hosted: it runs on a laptop, a mini PC or a home server, and
the person using it reaches it over the home network. There is no hosted
version, by design: the camera feed and the memory of someone's home stay with
them.

Pick one of:

- **Docker Compose**, the simplest way to keep it running on a home server.
- **Native install**, for development, or to use the computer's own speaker
  and webcam directly (Windows and macOS).

## Before you start

You need a camera AeroGraph can read:

- A phone running an IP camera app on the same Wi-Fi (for example "IP Webcam"
  on Android), giving a URL like `http://192.168.1.20:8080/video`.
- A USB webcam (`CAMERA_SOURCE=0`). In Docker this works on Linux only.
- A video file, for trying it out. It plays in a loop.

Then make a settings file and an access token:

```bash
cp .env.example .env
python -c "import secrets; print(secrets.token_hex(24))"   # paste into AEROGRAPH_AUTH_TOKEN
```

Set `CAMERA_SOURCE` in `.env`. Everything else is optional; see the comments
in `.env.example`.

## Docker Compose

```bash
docker compose up --build -d
```

- Dashboard: <http://localhost:3000>. Paste the token in **Connection settings**.
- Backend health: <http://localhost:8000/health>.

The first start downloads the YOLO weights and exports them to ONNX, which
takes a minute or two. The model, sessions, keyframes and safety contacts are
kept in the `aerograph-models` and `aerograph-data` volumes, so they survive
rebuilds.

The containers have no speaker, so the dashboard reads prompts and alerts
aloud. Keep it open on the wearer's phone or computer.

### Using it from a phone

The compose file publishes both ports on `127.0.0.1` only. To open the
dashboard from a phone on the same Wi-Fi:

1. In `docker-compose.yml`, change `"127.0.0.1:8000:8000"` and
   `"127.0.0.1:3000:3000"` to `"8000:8000"` and `"3000:3000"`.
2. In `.env`, set `AEROGRAPH_AUTH_TOKEN` (required once the API is reachable
   from the network) and add the dashboard's address to
   `AEROGRAPH_CORS_ORIGINS`, for example `http://192.168.1.10:3000`.
3. Rebuild the dashboard so it calls the backend at its LAN address:

   ```bash
   AEROGRAPH_PUBLIC_API=http://192.168.1.10:8000 docker compose up --build -d
   ```

   You can also change the address later in the dashboard's Connection
   settings, without a rebuild.
4. On the phone, open `http://192.168.1.10:3000` and use the browser's
   **Add to Home Screen** to install it as an app.

Don't expose AeroGraph to the internet. To reach it from outside the home, use
a VPN such as WireGuard or Tailscale.

### Alerts in Docker

Telegram and Twilio work from the container. The WhatsApp bridge only listens
on `127.0.0.1` of the machine it runs on, so the backend container can't reach
it yet; use a native install if you need WhatsApp alerts (tracked in the
[roadmap](ROADMAP.md)).

## Native install

```bash
python -m venv .venv
source .venv/bin/activate              # Windows: .venv\Scripts\activate
pip install -r backend/requirements-visual.txt   # CPU torch first
pip install -r backend/requirements.txt
uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

In a second terminal:

```bash
cd frontend
corepack enable
pnpm install
pnpm build && pnpm start               # or `pnpm dev` while developing
```

To use it from a phone, start uvicorn with `--host 0.0.0.0` and follow steps 2
to 4 above. The README covers the WhatsApp bridge, Telegram and Twilio.

## Keeping data under control

- Delete a session from the **Sessions** tab (it must be stopped first), or
  with `DELETE /v1/session/{id}`.
- Set `AEROGRAPH_RETENTION_DAYS` to delete old sessions automatically.
- Back up `data/` (or the `aerograph-data` volume) to keep memories and
  contacts when you move machines.

## Upgrading

```bash
git pull
docker compose up --build -d           # Docker
pip install -r backend/requirements.txt && (cd frontend && pnpm install && pnpm build)   # native
```

Read [CHANGELOG.md](../CHANGELOG.md) first for settings that changed.
