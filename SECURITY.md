# Security policy

AeroGraph handles a live camera feed of someone's home, where they are, what
they said, and the phone numbers of the people who come when they need help.
Please treat security problems seriously and report them privately.

## Reporting a vulnerability

Use GitHub's [private vulnerability reporting](https://github.com/anascherif/AeroGraph/security/advisories/new).
Please don't open a public issue or pull request for a vulnerability.

Include what you found, how to reproduce it, and what an attacker could do with
it. We aim to acknowledge reports within 7 days and to agree a disclosure date
with you once a fix is ready.

Anything that could stop a safety alert from going out, or cancel one by
mistake, counts as a security problem, even without an attacker.

## Supported versions

Only the latest release on `main` gets security fixes.

## What AeroGraph protects against

The backend is meant to run on the user's own computer or home network. With
`AEROGRAPH_AUTH_TOKEN` set (strongly recommended):

- Every `/v1` endpoint and WebSocket requires the token; WebSockets carry it as
  a subprotocol, never in the URL.
- Writes and WebSockets from other websites are refused (Origin checks, and a
  DNS-rebinding guard for host names).
- Ids are validated before they reach the file system; request bodies are
  size-checked before they are read.
- Every answer carries a content security policy (this server only), and
  refuses to be framed or sniffed; `/v1` answers are never cached.
- In phone mode each phone has its own key, got with a code that works once, for
  ten minutes. Only hashes of the keys are kept (`data/devices.json`), and
  removing a phone closes its open connections. A phone's key can do everything
  except pair or remove phones.
- Repeated wrong tokens are logged with the address they come from. They are
  not locked out, because that could also stop a call for help: use a long
  random token (phone mode makes one).
- Logs leave out transcripts, answers, tokens and phone numbers.
- The WhatsApp bridge listens on `127.0.0.1` only and requires a shared secret.

Without the token, any program or user that can reach the backend can read the
camera and location and interfere with safety alerts. The server logs a warning
at startup in that case.

## Out of scope

- Exposing the backend directly to the internet. Put it behind a VPN (for
  example WireGuard or Tailscale) or an authenticating reverse proxy with TLS.
- The privacy policies of the optional cloud services (NVIDIA NIM, Groq,
  Telegram, WhatsApp, Twilio). Turning one on sends data to that provider; the
  README says what goes where.
