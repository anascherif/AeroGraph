# Changelog

All notable changes are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Fixed after the second test on a real phone
- Speech-to-text uses Parakeet V2, the English model of Handy, instead of V3.
  On 39 recordings of Arabic and French speakers with added noise it got 5.7%
  and 18.2% of the words wrong instead of 10.9% and 23.4%.
- The phone keeps recording 0.4 s after the tap, so the last word is not cut.
- A second opinion on unclear words is given up after 4 seconds.
- Misheard words that are only a name ("royal honey") no longer save anything.
- A room not visited before is named from what is in it ("This looks like the
  kitchen. I can see a refrigerator on your right.").
- Room recognition no longer stops for the whole walk after one error.
- Obstacles are measured before they are announced, the wearer's own legs and
  hands are not obstacles, and a bare floor is no longer "in the way".

### Fixed after the first test on a real phone
- Whole spoken sentences are understood: "this is my mouse, can you see it?"
  saved an object with that whole name, and "this is my kitchen" was saved as an
  object. A recording that makes no known command gets a second opinion from
  Groq, and words without sense are said back instead of answered.
- Things are remembered before the room is known, and another room is a new walk.
- A taught thing is learned from where it is in the picture, not from the middle.
- Tall phone pictures get their own detector (YOLO11s, 640x384): 44% of things
  found instead of 31%, and 23% of small ones instead of 10%, on 128 COCO pictures
  cut to 9:16.
- No more false "Are you okay?" from a phone held still, no more warnings about
  bottles and bowls, and the same obstacle is not repeated within 30 seconds.
- A quick tap on Ask no longer makes the phone wait for a model download.
- `AEROGRAPH_LOG_SPEECH=1` keeps what was heard and answered, to find mistakes.

### Added
- A blind-first phone (`docs/phone.md`): the camera starts with the page and
  walks start and stop by themselves; one large Ask button takes voice
  commands (where is, what changed, remember this as my X, forget, where am
  I, I am in the X, sonar on/off, be quiet, help, I'm okay); a help
  countdown that any tap cancels; spoken status ("AeroGraph ready").
- "Take me to my cup": spoken directions in steps, a beacon on the target's
  side, and a warning when something is in the way, from the single camera
  with Depth Anything V2 (`AEROGRAPH_DEPTH`, `AEROGRAPH_DEPTH_SCALE`).
- "Read this to me": letters, medicine boxes and signs read aloud offline
  (RapidOCR), with spoken help to frame the photo; it says when a dose or an
  expiry date can't be read, and never guesses one.
- "What did I do today?" and "where are my things?", answered from the
  recorded walks.
- "Forget today" and "forget everything", confirmed by voice.
- Voice controls on the phone: repeat, slower, faster, and "teach me", a
  spoken lesson with every sound.
- "I've fallen", "I can't get up" and "I'm in pain" call for help, "what time is
  it?" is answered, and more everyday wordings of the other commands work.
- Safer pairing: the QR code works once, for ten minutes, each phone gets its own
  key, and `scripts/pair_phone.py` lists phones and cuts off a lost one.
- Reminders by voice, for a time, a room or a thing ("remind me to take my
  pills when you see the kettle").
- Hand guidance: once a thing is within reach, "a little right, reach forward"
  until the hand is at it, with sharp and hot things said first.
- About 60 more kinds of things (glasses, doors, taps, kettle, bins...) from an
  optional second detector: `python scripts/get_wide_detector.py`
  (`AEROGRAPH_WIDE_DETECTOR`). Each name was tested on labelled photos first
  (`scripts/check_wide_detector.py`).
- "Shorter answers" and "tell me more", "practice help" (alerts nobody), and
  "did I leave anything behind?".
- "Find me a seat": directions to one that looks empty.
- Security headers on every answer (CSP, no framing, no sniffing), private
  answers never cached, a log line when someone keeps sending a wrong token,
  and a warning about a token that is easy to guess.
- `THIRD_PARTY_NOTICES.md`: what the AGPL detector asks of people who share
  or host AeroGraph, and the licence of every model.
- CI runs on feature branches and starts both Docker images.
- Lasting object memory across walks after REMIND, on DINOv3 (DINOv2 when
  its licence is not accepted; `AEROGRAPH_REID_MODEL`): the same mug is
  recognised on later days, with its usual place and history ("when did I
  last see my mug?").
- Room recognition from earlier visits (`AEROGRAPH_PLACE_MIN_SIM`,
  `AEROGRAPH_PLACE_MARGIN`), and the three most important changes said on
  arrival.
- Taught personal objects ("remember this as my keys"), spotted on every
  walk (`AEROGRAPH_PERSONAL_MATCH_SIM`).
- Fall detection from the phone's accelerometer, `POST /v1/safety/fall` and
  `POST /v1/safety/help`.
- Earcons, obstacle warnings panned to their side, and a distance sonar.
- The dashboard's Memory tab and `/v1/memory`: see, name and forget what is
  remembered.
- `AEROGRAPH_RECORD_WALK` saves walks as video for tuning thresholds.
- Phone mode (`python scripts/phone_mode.py`, `docs/phone.md`): an Android
  phone's browser is the camera, microphone and speaker, with a walking
  screen of four large controls, spoken status, vibration for close
  obstacles and the screen kept on. The laptop serves page and API at one
  HTTPS address with its own certificate and a pairing QR code.
- `CAMERA_SOURCE=phone` and `WS /v1/camera/push`: frames pushed by the phone
  feed the normal detection loop.
- Offline speech-to-text with Parakeet, the model Handy uses, via
  onnx-asr (`AEROGRAPH_STT_ENGINE`). Groq and faster-whisper remain fallbacks.
- Object identities after REMIND: "chair 1" and "chair 2" told apart by
  appearance and the objects around them, recognised when they come back,
  and "not sure yet" instead of a guess. People are never identified.
- Groq as the language model when NVIDIA refuses (`AEROGRAPH_LLM_PROVIDER`,
  `GROQ_LLM_MODEL`); a refusing provider is skipped until restart.
- `AEROGRAPH_DASHBOARD_DIR` and `pnpm build:static`: the backend can serve
  the dashboard itself.

### Fixed
- Models loading at the same moment could break each other: CLIP failed to
  load, or the weaker DINOv2 was used instead of DINOv3. They now load in turn.
- A call for help could be refused in a busy minute, because it shared one
  limit with other safety requests. It now counts alone.
- A viewer who opened the camera while it recovered from a crash got a dead
  stream.
- Deleting a walk left its recorded video behind, and a model still working
  on it could write part of it back. Deleted memories are now overwritten.
- On Windows, deleting a walk (or expiring an old one) failed while the
  dashboard was reading its file; it now waits a moment and deletes it.
- The Docker backend crashed at start because OpenCV needed libGL, and then
  ran without a detector because the model could not be moved to its volume.
- A fresh install had no object memory: ChromaDB 0.5 forced a version of
  tokenizers that transformers refuses. Now ChromaDB 0.6.3.
- `scipy` was used but not listed in the requirements; a clean dashboard
  install failed on pnpm 11.
- Answers no longer say a path is safe or clear: memory can be out of date.
- Public models (CLIP, Parakeet) failed to download when an invalid Hugging
  Face token was saved on the computer; they now download without it.
- Compare showed a raw error with a session id for a place visited once; it
  now says it is the only visit, before the button is pressed.
- The Safety tab kept showing "No active session" after a walk started.
- Server errors reached the browser as CORS failures; they are now plain
  JSON 500s with CORS headers.
- ChromaDB's anonymous telemetry is turned off, and its "Failed to send
  telemetry event" errors no longer fill the log.

## [0.3.0] - Open-source release

### Added
- Delete a session from the dashboard's Sessions tab, or with
  `DELETE /v1/session/{id}`. This removes its manifest and its visual search
  keyframes; recording sessions must be stopped first.
- `AEROGRAPH_RETENTION_DAYS`: stopped sessions older than this are deleted
  automatically at startup and then once an hour. Off by default.
- The dashboard can be installed on a phone's home screen (web app manifest).
- Docker images for the backend and dashboard, and `docker-compose.yml` for a
  self-hosted install.
- CI on every pull request: ruff and pytest on Python 3.10 and 3.12; ESLint,
  typecheck, tests and a production build for the dashboard; a syntax check of
  the WhatsApp bridge; and both Docker images built.
- `LICENSE` (MIT), `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `SECURITY.md`,
  issue and pull request templates, Dependabot, and docs for architecture,
  deployment and the roadmap.
- `backend/requirements-dev.txt`: what tests and linters need, without torch.

### Fixed
- A safety alert sent without the server's event loop could wait for a hung
  notifier thread long after its time limit, delaying the "please call for
  help" message to the wearer.
- The pnpm override pinning `hono` to a patched release was ignored by pnpm 11;
  it now lives in `frontend/pnpm-workspace.yaml`.
- Startup tests no longer load the real YOLO model when it is installed.
- On phones, the Live tab was wider than the screen and scrolled sideways; the
  dashboard's two-column panels now shrink to fit.

### Changed
- Hackathon material (pitch deck, demo script, Devpost story) moved to
  `docs/hackathon/`, with the deck tooling's `package.json`.
- The dashboard needs Node.js 22.6 or later.

## [0.2.0] - 2026-12-21

The reliability, accessibility and safety upgrade
([#1](https://github.com/anascherif/AeroGraph/pull/1)).

### Added
- Clock-direction answers ("at 2 o'clock, within reach, seen 40 s ago") from a
  local memory fast path, with the language model as a fallback.
- Spoken obstacle alerts while walking, and a hazards-first summary of what
  changed since the last visit.
- A safety banner on every tab, push-to-talk from every tab, and a speech queue
  that never talks over a safety check.
- Token auth on every route and WebSocket, cross-origin and DNS-rebinding
  guards, and request size limits.

### Fixed
- "I'm not okay" no longer cancels an alert: answers are judged against a
  closed vocabulary in English, French and Tunisian Arabic.
- The backend starts without torch, ultralytics or chromadb and reports what
  is missing.

## [0.1.0] - 2026-08-05

The prototype built for the Assistive Innovation Challenge 2026: object
detection, per-session spatial memory, temporal diffs, voice questions, and a
body-cam safety monitor with Telegram, WhatsApp and Twilio alerts.

[Unreleased]: https://github.com/anascherif/AeroGraph/compare/v0.3.0...HEAD
[0.3.0]: https://github.com/anascherif/AeroGraph/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/anascherif/AeroGraph/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/anascherif/AeroGraph/releases/tag/v0.1.0
