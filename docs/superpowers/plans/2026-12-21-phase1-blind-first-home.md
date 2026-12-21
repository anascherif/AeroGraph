# Phase 1: Blind-first experience at home — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A blind person opens the phone page and, by voice and sound alone, hears where they are and what changed, finds individual things remembered across days, teaches it their own things, and is checked on after a real (accelerometer) fall, with no sessions to manage.

**Architecture:** The laptop stays the brain. A lasting object memory (SQLite) extends the existing REMIND-style `IdentityTracker` across walks with DINOv3 fingerprints and room-anchored positions. Walks start and stop by themselves from phone frames; the phone's camera websocket also carries events back (place, changes, warnings). The phone adds an intent-routed voice command endpoint, earcons with stereo direction, sonar, and an accelerometer fall detector that reports to the existing safety monitor.

**Tech Stack:** FastAPI, SQLite (stdlib `sqlite3`), transformers (DINOv3 ViT-S/16, DINOv2-small fallback), open_clip CLIP RN50 + ChromaDB (existing), scipy; Next.js 16 static export, React 19, Web Audio, DeviceMotion, `node --test`.

**Spec:** `docs/superpowers/specs/2026-12-21-blind-first-phone-design.md` (phase 1 and the object memory section). Phases 2 and 3 get their own plans.

## Global Constraints

- English only for commands and speech.
- Never say a path is safe, clear or free of obstacles.
- Silence by default: one warning at a time, never repeat what was already said.
- People are never given an identity or a lasting memory (`EXCLUDED_CLASSES = {"person"}`).
- No step after pairing needs sight. Every result is spoken; every state has an earcon or vibration too.
- Video and photos never leave the laptop. Fingerprints and memory stay in `DATA_DIR`.
- DINOv3 weights are downloaded with the user's own Hugging Face login (`huggingface_hub.get_token()`), never shipped. No access: DINOv2-small, automatically. Embeddings record their model; two models are never compared.
- Uncertainty is spoken as uncertainty: "I think", "the last time I saw it", "I'm not sure it's the same".
- Comments only for the non-obvious "why" (user rule). No section banners.
- Commits: only once the user has agreed to commit; work then goes on branch `feature/blind-first-phone`. Commit messages never mention AI, Claude or Anthropic and carry no co-author lines.
- Backend tests: `.venv/Scripts/python.exe -m pytest <file> -q` from the repo root. Frontend tests: `pnpm test` in `frontend/` (runs `lib/**/*.test.mts`).
- Run `owlr preview FILE` before editing an existing file (user follows edits in Owlr).

## Review Focus

1. **The phone's socket drops and reconnects within 2 minutes** (Wi-Fi blip, screen briefly off): the same walk continues; no second walk, no repeated "You're in the kitchen", no repeated arrival changes. Test in Task 4.
2. **A place never visited before**, or with keyframes from only one other place: place recognition must not name the other place; it asks. Test in Task 5.
3. **Two identical objects in one room** (two matching chairs): the memory must not swap or merge them silently; when unsure it says "not sure" and never claims one "moved". Test in Task 3.
4. **The phone is put down hard or slides off a table while nobody carries it**: no fall check. Test in Task 11.
5. **"Help me find my keys"** and other sentences containing "help": routed as a search, never as an alert. Only a command that is just "help", "call for help", "I need help" or "get help" starts the countdown. Test in Task 8.

---

## File map

Backend (new): `pipeline/fingerprints.py`, `pipeline/object_memory.py`, `pipeline/memory_store.py`, `pipeline/personal_objects.py`, `pipeline/place_recognition.py`, `pipeline/auto_walk.py`, `pipeline/phone_link.py`, `pipeline/intents.py`, `api/memory.py`, `scripts/calibrate_reid.py`.
Backend (modify): `pipeline/identity.py`, `pipeline/spatial_graph.py`, `pipeline/safety_monitor.py`, `pipeline/query_engine.py`, `pipeline/retention.py`, `pipeline/registry.py`, `api/phone.py`, `api/safety.py`, `main.py`, `config.py`, `requirements-visual.txt`.
Frontend (new): `lib/aerograph/earcons.ts`, `lib/aerograph/sonar.ts`, `lib/aerograph/fall-detector.ts`, `lib/aerograph/use-fall-detection.ts`, `lib/aerograph/phone-events.ts`, `lib/aerograph/help-countdown.ts`, `components/aerograph/memory-panel.tsx`.
Frontend (modify): `lib/aerograph/use-phone-camera.ts`, `components/aerograph/phone-mode.tsx`, `lib/aerograph/types.ts`, `lib/aerograph/client.ts`, `components/aerograph/dashboard.tsx`.
Docs: `docs/phone.md`, `README.md`, `CHANGELOG.md`, `backend/API_REFERENCE.md`, `.env.example`.

---

### Task 1: Fingerprint model (DINOv3, DINOv2 fallback) and calibration

**Files:**
- Create: `backend/pipeline/fingerprints.py`, `scripts/calibrate_reid.py`
- Modify: `backend/config.py`, `backend/requirements-visual.txt`
- Test: `backend/test_fingerprints.py`

**Interfaces:**
- Produces: `class Fingerprinter(Protocol)`: `model_name: str`, `embed(crops_rgb: list[np.ndarray]) -> list[np.ndarray]` (L2-normalised float32, one per crop; `[]` if any crop is under 8 px on a side). `load_fingerprinter(preference: str = config.REID_MODEL) -> Optional[Fingerprinter]`. Model ids: `DINOV3_ID = "facebook/dinov3-vits16-pretrain-lvd1689m"`, `DINOV2_ID = "facebook/dinov2-small"`.
- Config: `REID_MODEL` from `AEROGRAPH_REID_MODEL` = `auto|dinov3|dinov2|clip` (default `auto`).

- [ ] **Step 1: Write failing tests** with a fake loader injected (no downloads in tests):
  - `test_auto_prefers_dinov3`: loader succeeds for both → `model_name == DINOV3_ID`.
  - `test_falls_back_to_dinov2_when_gated`: DINOv3 loader raises an error whose `response.status_code` is 401 or 403 → `model_name == DINOV2_ID`, and a warning mentions accepting the licence.
  - `test_embed_normalises_and_rejects_tiny_crops`: fake model returns `[3, 4]` → `[0.6, 0.8]`; a 5x5 crop → `[]`.
  - `test_clip_preference_returns_none`: `preference="clip"` → `None` (caller then uses CLIP crops as today).
- [ ] **Step 2: Run** `.venv/Scripts/python.exe -m pytest backend/test_fingerprints.py -q` → FAIL (module missing).
- [ ] **Step 3: Implement** `fingerprints.py`. `transformers.AutoModel` + `AutoImageProcessor.from_pretrained(id, token=huggingface_hub.get_token())`; embedding = `pooler_output` (CLS), `torch.inference_mode()`, batch of crops. Loader is a module-level function taking `(model_id) -> (processor, model)` so tests inject a fake.
- [ ] **Step 4: Run tests** → PASS.
- [ ] **Step 5: Add** `transformers>=4.56,<5` to `backend/requirements-visual.txt`, install into `.venv`, then pin the installed version exactly. Real smoke: `.venv/Scripts/python.exe -c "from backend.pipeline.fingerprints import load_fingerprinter as l; f=l(); print(f.model_name)"` → prints the DINOv3 id.
- [ ] **Step 6: Write `scripts/calibrate_reid.py VIDEO`**: runs the detector, pairs same-class boxes in consecutive frames by IoU ≥ 0.5 (same object) and same-class boxes in the same frame (different objects), embeds both, prints the 5th percentile of "same" and the 95th of "different" similarities and the midpoint. Run it on `demo.mp4` from the scratchpad and on a walk recorded with the phone (Task 4 records frames to a video when `AEROGRAPH_RECORD_WALK=1`; if it is not done yet, calibrate on the demo now and again after Task 4). Write the midpoint as the default of `REID_NEW_THRESHOLD` for DINO models in `config.py` (`AEROGRAPH_REID_NEW_THRESHOLD`), with a comment naming the clip and date.
- [ ] **Step 7: Commit** `feat: DINOv3 fingerprints for re-identification, DINOv2 fallback`.

### Task 2: Memory store (SQLite)

**Files:**
- Create: `backend/pipeline/memory_store.py`
- Modify: `backend/pipeline/retention.py`, `backend/config.py`
- Test: `backend/test_memory_store.py`

**Interfaces:**
- Produces `MemoryStore(path: Path)` (thread-safe, one connection guarded by a lock, `check_same_thread=False`, WAL):
  - `add_object(place: str, cls: str, label: str, model: str, ts: float) -> int`
  - `objects(place: str) -> list[StoredObject]` where `StoredObject` = dataclass `id, place, cls, label, name: Optional[str], model, first_seen, last_seen, usual_anchor: Optional[str]`
  - `add_embeddings(object_id: int, model: str, vecs: list[np.ndarray], keep: int = 16) -> None` (keeps the newest `keep`), `embeddings(object_id: int, model: str) -> list[np.ndarray]`
  - `add_sighting(object_id: int, session_id: str, ts: float, side: str, distance: str, anchors: list[str]) -> None`, `sightings(object_id: int, limit: int = 50) -> list[Sighting]` (newest first)
  - `bump_neighbours(object_id: int, other_ids: Iterable[int]) -> None`, `neighbours(object_id: int) -> Counter[int]`
  - `set_usual_anchor(object_id, anchor: Optional[str])`, `rename(object_id, name: Optional[str])`, `delete_object(object_id)`, `places() -> list[str]`
  - `delete_session(session_id: str) -> int` removes that walk's sightings, then objects left with no sightings.
- Config: `MEMORY_DB_PATH = DATA_DIR / "memory.sqlite3"`.

- [ ] **Step 1: Failing tests** (tmp_path DB): round-trip of objects, embeddings (`keep=16` keeps newest), sightings newest-first, neighbours counts, `delete_session` drops orphan objects but keeps objects seen in other walks, a second `MemoryStore` on the same file sees the data (persistence).
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement.** Embeddings as `float32` blobs (`vec.tobytes()`), schema created with `CREATE TABLE IF NOT EXISTS`, a `schema_version` pragma of 1.
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Retention:** `retention.delete_session_data` also calls `registry.memory_store.delete_session(sid)` when the store exists; extend `backend/test_retention*.py` (whichever file tests it) with one assertion that a deleted walk's sightings are gone.
- [ ] **Step 6: Commit** `feat: SQLite store for the lasting object memory`.

### Task 3: Lasting identities across walks (REMIND across days)

**Files:**
- Modify: `backend/pipeline/identity.py`, `backend/main.py`, `backend/pipeline/registry.py`
- Create: `backend/pipeline/object_memory.py`
- Test: `backend/test_object_memory.py`, extend `backend/test_identity.py`

**Interfaces:**
- Consumes: `Fingerprinter` (Task 1), `MemoryStore` (Task 2).
- `identity.py` changes: `Observation` gains `anchors: tuple[str, ...] = ()`, `side: str = ""`, `distance: str = ""`. `Assignment` gains `memory_id: Optional[int] = None`. New `RememberedObject` dataclass `memory_id: int, cls: str, label: str, bank: list[np.ndarray], neighbours: Counter`. `IdentityTracker.seed(remembered: list[RememberedObject]) -> None` adds them as tracks with `hits = 0` and status `"remembered"` until matched; matched twice → `"confirmed"`. Seeded labels keep their stored label and numbering continues after the highest seeded number per class.
- Produces `ObjectMemory(store: MemoryStore, model_name: str, tracker_factory)`:
  - `begin_walk(session_id: str, place: str) -> None` seeds that session's tracker from `store.objects(place)` (only embeddings of `model_name`).
  - `record(session_id: str, assignments: list[Assignment], observations: list[Observation], ts: float) -> None` writes new objects, embeddings, sightings, neighbours (by memory id) for `confirmed` assignments only.
  - `end_walk(session_id: str) -> None` recomputes `usual_anchor` per object: the most common anchor over its sightings in its last 5 walks, set only when the object has sightings in ≥ 3 walks and that anchor wins ≥ 60 % of them.
  - `changes(session_id: str) -> list[dict]`: each `{"label", "cls", "status": "moved"|"out_of_place"|"missing"|"new"|"back", "before": str, "now": str, "hazard": bool, "confidence": "sure"|"unsure"}`. "moved": its anchors this walk share none with its anchors last walk. "out_of_place": has `usual_anchor` and was seen this walk away from it. "missing": remembered, never matched, and `TemporalDiff._expected_in_view` says its spot was in view. "hazard": new or moved object whose last side is `ahead` and distance band is `within_reach` or `close`.
  - `story(label_or_name: str, limit: int = 5) -> list[Sighting]`, `usual_place(label_or_name) -> Optional[str]`.
- Anchors: `ANCHOR_CLASSES = {"bed", "couch", "dining table", "tv", "refrigerator", "oven", "sink", "toilet", "desk", "door"}` (non-COCO names only take effect after phase 2). An observation's anchors are the labels of confirmed anchor-class tracks in the same frame whose box centre is within 0.35 (normalised) of the object's centre, nearest first, at most 2.
- `IdentityWorker` uses the `Fingerprinter` for crops when one loaded (else CLIP, as today) and calls `ObjectMemory.record` after each `tracker.update`. It skips frames of a session until `ObjectMemory.is_walking(session_id) -> bool` is true (set by `begin_walk`), so remembered objects are seeded before any new track exists and nothing is duplicated. `main.py` builds `registry.memory_store` and `registry.object_memory` at startup when the fingerprinter or CLIP is available.

- [ ] **Step 1: Failing tests** with hand-made unit vectors (no models):
  - `test_remembered_object_is_matched_next_day`: walk 1 at "Bedroom" sees mug A near desk; end; walk 2 seeds; same vector → same label "cup 1", status goes `remembered` → `confirmed`.
  - `test_moved_between_walks`: walk 2 sees mug A near bed → `changes` has `moved`, `before "near the desk"`, `now "near the bed"`.
  - `test_usual_place_and_out_of_place`: 3 walks near desk, 4th near door → `out_of_place`.
  - `test_missing_only_when_spot_in_view`: unmatched and spot in view → `missing`; spot not in view → nothing.
  - `test_two_identical_chairs_never_swap_or_merge` (Review Focus 3): two chairs with near-equal vectors (cosine 0.99 to each other) at desk and at door; next walk both seen again in swapped positions → assignments status `ambiguous` for both, `changes` contains no `moved` with `confidence == "sure"`; the store still holds 2 chair objects.
  - `test_people_never_stored`: a person observation → nothing written.
  - extend `test_identity.py`: `seed` + numbering continues ("chair 3" after seeded "chair 2").
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** `seed` and statuses in `identity.py`; `object_memory.py`. Ambiguity uses the existing `ambiguity_margin`; an ambiguous match records no sighting.
- [ ] **Step 4: Run** both test files → PASS; then the whole suite `.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider --deselect backend/test_smoother_e2e.py::test_smoother_e2e_with_real_yolo` → all pass.
- [ ] **Step 5: Commit** `feat: lasting object memory across walks, after REMIND`.

### Task 4: Automatic walks and the phone event channel

**Files:**
- Create: `backend/pipeline/auto_walk.py`, `backend/pipeline/phone_link.py`
- Modify: `backend/pipeline/spatial_graph.py`, `backend/api/phone.py`, `backend/main.py`
- Test: `backend/test_auto_walk.py`, extend `backend/test_phone_camera.py`, `backend/test_spatial_graph*.py`

**Interfaces:**
- `SpatialGraph.rename_session(session_id: str, location_name: str) -> bool` (active or stopped; persists).
- `PhoneLink`: `publish(event: dict) -> None` (thread-safe, bounded deque of 32, oldest dropped), `drain() -> list[dict]`, `connected: bool`. Singleton `phone_link`.
- `/v1/camera/push` sends `drain()`ed events as JSON text messages after each ack and every 200 ms while idle. Existing ack shape is unchanged.
- `AutoWalk(spatial_graph, camera, object_memory, link, clock=time.time, idle_stop_s=120.0)`: `on_frame(ts) -> None` (called by the push handler per accepted frame), `tick(now) -> None` (called every second by a background thread), `session_id: str`, `place: str`, `set_place(name: str) -> None`.
  - First frame with no active walk → `start_session("Unknown place")`, `camera.start_recording(sid)`, `object_memory.begin_walk` is deferred until the place is known; publishes `{"type": "walk", "state": "started"}`.
  - No frame for `idle_stop_s` → stop recording and session, `object_memory.end_walk`, publish `{"type": "walk", "state": "ended"}`.
  - Frames resume within `idle_stop_s` → same walk, nothing published (Review Focus 1).
  - `set_place` renames the session, calls `object_memory.begin_walk(sid, name)`, publishes `{"type": "place", "name": name, "how": "told"}`.
- The phone page stops calling `/v1/session/start|stop` (Task 12).
- `AEROGRAPH_RECORD_WALK=1` writes accepted phone frames to `DATA_DIR/recordings/<session>.mp4` (for Task 1 calibration and Task 11 traces). Off by default; documented as a privacy-sensitive debug switch.

- [ ] **Step 1: Failing tests** with a fake clock, fake camera and the real `SpatialGraph` on tmp_path:
  - `test_first_frame_starts_one_walk`, `test_idle_two_minutes_ends_walk`, `test_reconnect_within_two_minutes_keeps_walk` (Review Focus 1: frames at t=0, gap to t=100, frames again → one session, events published once), `test_set_place_renames_and_seeds_memory`, `test_rename_session_persists`.
  - phone socket: events published before an ack arrive after it as text JSON; ack shape unchanged.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement**; wire in `main.py` lifespan when `CAMERA_SOURCE=phone` (start the tick thread, stop on shutdown).
- [ ] **Step 4: Run** tests and full suite → PASS.
- [ ] **Step 5: Commit** `feat: walks start and stop by themselves from phone frames`.

### Task 5: Where am I (place recognition)

**Files:**
- Create: `backend/pipeline/place_recognition.py`
- Modify: `backend/pipeline/auto_walk.py`, `backend/pipeline/keyframe_index.py`, `backend/config.py`
- Test: `backend/test_place_recognition.py`

**Interfaces:**
- `KeyframeIndex.place_scores(embeddings: list[np.ndarray], per_place: int = 20) -> dict[str, float]`: for each `location_name` with keyframes (excluding `""` and `"Unknown place"`), the mean over query frames of the best cosine similarity to that place's keyframes.
- `recognise(scores: dict[str, float], min_sim: float, margin: float) -> Optional[str]`: best place if `best >= min_sim` and `best - second >= margin` (`second = 0` when only one place exists, so a single place still needs `min_sim`).
- Config: `PLACE_MIN_SIM` (`AEROGRAPH_PLACE_MIN_SIM`, default 0.80), `PLACE_MARGIN` (`AEROGRAPH_PLACE_MARGIN`, default 0.03); both re-checked on the user's rooms in Task 14.
- `AutoWalk`: 3 s after the walk starts, with ≥ 3 frames, CLIP-embeds up to 5 of them; a recognised place → `set_place(name)` but published with `"how": "recognised"`; none → `{"type": "place_unknown"}`, once per walk.

- [ ] **Step 1: Failing tests:** `recognise` cases: clear winner; tie → None; single place under `min_sim` → None (Review Focus 2: one known place, unfamiliar room at 0.7 → None); empty → None. `AutoWalk` publishes `place_unknown` exactly once and `place` with `how: "recognised"` once.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: recognise the room from earlier visits`.

### Task 6: What changed, on arrival and on request, without sessions

**Files:**
- Modify: `backend/pipeline/auto_walk.py`, `backend/pipeline/object_memory.py`, `backend/pipeline/temporal_diff.py`
- Test: `backend/test_arrival_changes.py`

**Interfaces:**
- `spoken_memory_changes(changes: list[dict], max_items: int = 3, when: str) -> str`: order hazard → out_of_place → moved → missing → new → back; `unsure` items say "I think"; empty → `""`. Phrases: moved `"Your {label} moved: it was {before}, now it's {now}."`; out_of_place `"The {label} is not {usual} where it usually is; it's {now}."`; missing `"I don't see the {label} {before}."`; ends with `"Say what changed for more."` when more items exist.
- `AutoWalk`: 8 s after the place is known, if the place has an earlier walk, publish `{"type": "changes", "text": ...}` only when text is non-empty. Memory changes first; if the memory has no earlier walk at the place, fall back to `temporal_diff.spoken_summary(compare_live_to_location(...))`, which already never mentions out-of-view objects.
- `what_changed(session_id) -> str` on `AutoWalk` for the voice command (Task 8): same text with `max_items=6`, or `"This is my first visit here, so I have nothing to compare with yet."`.

- [ ] **Step 1: Failing tests:** ordering and wording above; "nothing changed" publishes nothing on arrival but answers `"Nothing has changed since {when} in what I can see."` on request; one publication per walk even if the place is set twice.
- [ ] **Step 2–4:** run → FAIL, implement, run → PASS.
- [ ] **Step 5: Commit** `feat: say what changed on arrival`.

### Task 7: Your own things (CLIP personal objects)

**Files:**
- Create: `backend/pipeline/personal_objects.py`
- Modify: `backend/pipeline/memory_store.py` (tables `personal`, `personal_embeddings`, `personal_sightings`), `backend/main.py`
- Test: `backend/test_personal_objects.py`

**Interfaces:**
- `PersonalObjects(store, encode_crops: Callable[[list[np.ndarray]], list[np.ndarray]], threshold: float = config.PERSONAL_MATCH_SIM)`:
  - `teach(name: str, frames_rgb: list[np.ndarray]) -> int`: centre crop of each frame (middle 50 % of width and height), store embeddings; re-teaching a name adds to it.
  - `scan(frame_rgb, detections: list[dict], session_id: str, place: str, ts: float) -> list[str]`: candidate crops = 3x3 grid tiles + detection boxes (people excluded); a name is "seen" when its best similarity ≥ threshold in 2 of the last 3 scans; records a sighting with side and distance of the best crop; returns names newly seen.
  - `last_seen(name: str) -> Optional[PersonalSighting]` (`place, ts, side, distance`), `names() -> list[str]`, `forget(name) -> bool`.
- Config: `PERSONAL_MATCH_SIM` (`AEROGRAPH_PERSONAL_MATCH_SIM`, default 0.80, re-checked in Task 14).
- A 1 Hz background scan beside the identity worker, only while a walk is active.
- Teaching takes 5 frames over 2 s from the live phone stream: `capture_frames(n=5, over_s=2.0) -> list[np.ndarray]` on `PushedFrames`.

- [ ] **Step 1: Failing tests** with a fake encoder returning designed vectors: teach then scan finds it in tile 3 → side `left`; one-off match (1 of 3) → not seen; `forget` removes; names are case-insensitive and trimmed.
- [ ] **Step 2–4:** run → FAIL, implement, run → PASS.
- [ ] **Step 5: Commit** `feat: teach it your own things`.

### Task 8: Voice commands

**Files:**
- Create: `backend/pipeline/intents.py`
- Modify: `backend/api/phone.py`, `backend/pipeline/query_engine.py`
- Test: `backend/test_intents.py`, `backend/test_phone_command.py`

**Interfaces:**
- `classify(text: str) -> Intent` with `Intent(kind: str, arg: str = "")`. Kinds and triggers (case-insensitive, punctuation stripped):
  - `around`: "what's around me", "what do you see", "what is in front of me", "describe"
  - `changed`: "what changed", "what's different", "anything new"
  - `where`: "where is/are (my) X", "have you seen (my) X", "find (my) X", "help me find X" → arg X
  - `story`: "when did I last see X", "where do I usually (leave|keep|put) X" → arg X
  - `remember`: "remember this as (my) X", "this is my X" → arg X
  - `forget`: "forget (my) X"
  - `where_am_i`: "where am I"
  - `set_place`: "I'm in (the) X", "I am in X", "this is the X" (only when X is not after "my") → arg X
  - `sonar_on` / `sonar_off`, `quieter` ("be quiet", "quieter", "less talking"), `louder` ("talk more", "more detail")
  - `help`: the whole utterance is one of "help", "help me", "call for help", "I need help", "get help", "emergency" (Review Focus 5)
  - `okay`: "I'm okay", "I am fine", "stop", "cancel"
  - otherwise `question` with the full text.
- `POST /v1/phone/command` (multipart `audio`) and `POST /v1/phone/command_text` (`{"text"}`) → `{"transcription", "intent", "arg", "speech", "client_action": null | "sonar_on" | "sonar_off" | "quieter" | "louder" | "help_countdown" | "ask_place"}`. Server-side: `around`/`question` → existing `QueryEngine.answer_detailed`; `changed` → `AutoWalk.what_changed`; `where` → personal objects first ("I think I saw your keys on your left in the kitchen, 10 minutes ago."), then lasting memory, then existing locate, then CLIP visual search by the words (`KeyframeIndex.search_by_text`, best hit ≥ `config` visual-search threshold): "I may have seen something like that in the {place}, {recency}."; `story` → `ObjectMemory.story/usual_place`; `remember` → `PersonalObjects.teach` with `capture_frames` and speech "Hold it in front of the camera." is spoken by the phone before the request (Task 12), result "Got it. I'll remember your {X}."; `set_place` → `AutoWalk.set_place`; `okay` → `SafetyMonitor` cancel when confirming, else stop speech (client); `help` → `client_action: "help_countdown"` (the phone counts down, Task 12).
- The `/v1/query/*` endpoints are unchanged for the dashboard.

- [ ] **Step 1: Failing tests:** a table test of ≥ 40 utterances → kinds and args, including `"help me find my keys" → where/keys`, `"can you help" → question`, `"help" → help`, `"this is my wallet" → remember/wallet`, `"this is the kitchen" → set_place/kitchen`. Endpoint tests with fakes for each kind's server action.
- [ ] **Step 2–4:** run → FAIL, implement, run → PASS.
- [ ] **Step 5: Commit** `feat: voice commands for the phone`.

### Task 9: Safety hooks for the phone

**Files:**
- Modify: `backend/pipeline/safety_monitor.py`, `backend/api/safety.py`
- Test: extend `backend/test_safety.py`

**Interfaces:**
- `SafetyMonitor.report_fall(source: str) -> bool`: begins the existing confirmation with trigger `f"fall reported by {source}"` (False if not monitoring).
- `SafetyMonitor.request_help(source: str) -> bool`: skips confirmation and escalates now, through the existing `_escalate`, marked not a test; the incident's trigger is `f"help requested by {source}"`.
- `POST /v1/safety/fall` `{"source": "phone-accelerometer"}` and `POST /v1/safety/help` `{"source": "phone-voice"}`, both rate-limited like `test_alert`.

- [ ] **Step 1: Failing tests:** fall → state `confirming` and a `confirming` event; second fall while confirming → False; help → alert sent through the fake notifier bus with not-test flag; cancel after help still sends the existing "all clear" follow-up path.
- [ ] **Step 2–4:** run → FAIL, implement, run → PASS.
- [ ] **Step 5: Commit** `feat: falls and help requests from the phone`.

### Task 10: Earcons, stereo direction and sonar (phone)

**Files:**
- Create: `frontend/lib/aerograph/earcons.ts`, `frontend/lib/aerograph/sonar.ts`, `frontend/lib/aerograph/sonar.test.mts`, `frontend/lib/aerograph/phone-events.ts`, `frontend/lib/aerograph/phone-events.test.mts`
- Modify: `frontend/lib/aerograph/types.ts`

**Interfaces:**
- `earcons.ts`: `playEarcon(name: "ready" | "listening" | "done" | "lost" | "back" | "alert", opts?: { pan?: number }) -> void` (Web Audio oscillators, each under 300 ms, one shared `AudioContext` resumed on first user gesture); `panFor(side: "left" | "ahead" | "right" | string) -> number` → −0.8 / 0 / 0.8.
- `sonar.ts` (pure, testable): `sonarIntervalMs(band: string) -> number | null`: `within_reach` 250, `close` 500, `few_steps` 900, `far`/unknown → null. `pickSonarTarget(detections: Detection[]) -> {side, band} | null`: nearest non-person detection whose side is `ahead`, else nearest overall within `close`. `class Sonar { start(): void; stop(): void; update(target) }` drives ticks via `setTimeout` (scheduler injectable for tests).
- `phone-events.ts`: `type PhoneEvent` union of `walk`, `place`, `place_unknown`, `changes`, `announce` (existing `AnnounceEvent`); `routePhoneEvent(e, handlers) -> void` and `spokenFor(e) -> {text, priority} | null`: place recognised → "You're in the {name}."; place told → "Okay, {name}."; place_unknown → "Where are you? Tap Ask and say, for example, I'm in the kitchen."; changes → its text; announce → its text with `pan = panFor(side)`.
- Speech panning: speech itself cannot be panned in the browser, so each announce is preceded by the `alert` earcon panned to its side.

- [ ] **Step 1: Failing tests** (`node --test`): sonar intervals, target picking (person ignored, ahead preferred), `Sonar` tick spacing with a fake scheduler, `spokenFor` texts and priorities (announce `high` stays `high`).
- [ ] **Step 2: Run** `pnpm test` → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS, `pnpm typecheck` → exit 0.
- [ ] **Step 5: Commit** `feat: earcons, directional alerts and sonar on the phone`.

### Task 11: Accelerometer fall detection (phone)

**Files:**
- Create: `frontend/lib/aerograph/fall-detector.ts`, `frontend/lib/aerograph/fall-detector.test.mts`, `frontend/lib/aerograph/use-fall-detection.ts`, `frontend/lib/aerograph/fixtures/` (recorded traces, JSON)
- Modify: `frontend/lib/aerograph/client.ts` (`reportFall(source)`, `requestHelp(source)`)

**Interfaces:**
- `type MotionSample = { t: number; x: number; y: number; z: number }` (ms; m/s² including gravity, as `DeviceMotionEvent.accelerationIncludingGravity`).
- `class FallDetector { constructor(opts?: Partial<FallOptions>); push(s: MotionSample): "fall" | null }` with defaults `freeFallG = 0.4`, `freeFallMinMs = 80`, `impactG = 2.5`, `impactWithinMs = 1000`, `stillMs = 8000`, `stillToleranceG = 0.15`, `minTiltDeg = 45`, `carriedStdG = 0.05`, `carriedWindowMs = 5000`.
  - Sequence: carried (std of |a| over the 5 s before free fall ≥ `carriedStdG`) → free fall → impact → still for `stillMs` (every |a| within `stillToleranceG` of 1 g) → angle between the mean gravity vector of the second before free fall and the mean during stillness ≥ `minTiltDeg` → `"fall"` once; then reset.
- `useFallDetection(enabled: boolean, onFall: () => void)`: subscribes to `devicemotion`; on `"fall"` calls `reportFall("phone-accelerometer")`.
- Recording: with `?record-motion=1` the phone page records samples and offers a "Save motion" button that downloads JSON (sighted helper use while building fixtures).

- [ ] **Step 1: Failing tests** with generated traces: real fall shape → `"fall"`; sit down hard (impact without free fall) → null; jump (free fall + impact, then walking, no stillness) → null; phone knocked off a table (Review Focus 4: still before, std < 0.05 g) → null; fall then picked up within 3 s → null; fires once.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Record real traces** with the user on their phone (drop onto a bed held at chest height, sit hard, walk 30 s, put phone down hard), save to `fixtures/`, add one test per trace with its expected result; tune only defaults that a trace contradicts, and note the change in the test name.
- [ ] **Step 6: Commit** `feat: fall detection from the phone's accelerometer`.

### Task 12: The phone screen, voice-first

**Files:**
- Modify: `frontend/components/aerograph/phone-mode.tsx`, `frontend/lib/aerograph/use-phone-camera.ts`, `frontend/lib/aerograph/client.ts`
- Create: `frontend/lib/aerograph/help-countdown.ts`, `frontend/lib/aerograph/help-countdown.test.mts`

**Interfaces:**
- `usePhoneCamera(enabled, onEvent: (e: PhoneEvent) => void)`: parses text messages from the push socket that are not acks and hands them to `onEvent`. Camera starts on page load (no Start button); a "Pause camera" / "Resume camera" toggle remains for privacy.
- `client.ts`: `phoneCommand(audio: Blob) -> CommandResult`, `phoneCommandText(text)`, matching Task 8's response.
- `class HelpCountdown { start(onTick: (n: number) => void, onSend: () => void): void; cancel(): void }`: ticks 5, 4, 3, 2, 1 at 1 s, then `onSend` → `requestHelp("phone-voice")`; any tap or "stop"/"I'm okay" cancels and says "Cancelled."
- Layout (top to bottom): status line (spoken via live region); **Ask** filling the top half (tap: `listening` earcon, record; tap again: `done` earcon, send to `phoneCommand`, speak `speech`, apply `client_action`); **What is around me?**; **Pause camera**; the existing `SafetyBanner`; "Open the full dashboard" link last. "Where are you?" text input and Start/Stop walking are removed. For `remember`, the phone says "Hold it in front of the camera" before sending.
- Speech/earcon rules: `ready` earcon + "AeroGraph ready." once per page load; `lost` earcon + "Lost the laptop." after 3 s disconnected, `back` + "Connected." on return; the `quieter` level suppresses `normal`-priority announces, `louder` restores.
- Turn on `useFallDetection` while the camera runs.
- Vibration (`navigator.vibrate`, ignored where missing): `normal` announce `[60]`; `high` announce `[80, 60, 80]`; safety check `[400, 200, 400, 200, 400]` repeated every 3 s while confirming; help countdown `[100]` per tick.

- [ ] **Step 1: Failing tests** for `HelpCountdown` (fake timers: sends after 5 ticks; cancel at 3 → never sends), a pure `vibrationFor(e: PhoneEvent | "confirming" | "tick") -> number[] | null` matching the patterns above, and the `onEvent` parsing in a pure helper `parsePushMessage(raw: string) -> PhoneEvent | {type: "ack", ok: boolean} | null`.
- [ ] **Step 2–4:** run `pnpm test` → FAIL, implement, → PASS; `pnpm typecheck`, `pnpm lint` (0 errors), `pnpm build:static` succeed.
- [ ] **Step 5: Check the page** with Playwright at 390x844 on a local server: no horizontal overflow, Ask button ≥ 40 % of viewport height, every control reachable by Tab in the order above with an accessible name; screenshot looked at.
- [ ] **Step 6: Commit** `feat: voice-first phone screen with automatic walks`.

### Task 13: Memory in the helper dashboard

**Files:**
- Create: `backend/api/memory.py`, `frontend/components/aerograph/memory-panel.tsx`
- Modify: `backend/main.py`, `frontend/components/aerograph/dashboard.tsx`, `frontend/lib/aerograph/client.ts`, `frontend/lib/aerograph/types.ts`, `backend/API_REFERENCE.md`
- Test: `backend/test_api_memory.py`

**Interfaces:**
- `GET /v1/memory/places` → `{"places": [{"name", "objects"}]}`; `GET /v1/memory/objects?place=` → `{"objects": [{"id", "label", "name", "cls", "usual_anchor", "last_seen", "last_where"}]}`; `PATCH /v1/memory/objects/{id}` `{"name"}`; `DELETE /v1/memory/objects/{id}`; `GET /v1/memory/personal` → `{"items": [{"name", "last_seen", "last_where"}]}`; `DELETE /v1/memory/personal/{name}`. All behind the existing auth dependency. People never appear (none are stored).
- Dashboard "Memory" tab: places list → objects table (label, name editable, usual place, last seen), personal objects with "Forget". Same accessibility patterns as the Sessions tab (`grid-cols-1` on phone widths, labelled buttons, live-region confirmations).

- [ ] **Step 1: Failing API tests** (404 for unknown id, rename persists, delete removes embeddings and sightings).
- [ ] **Step 2–4:** run → FAIL, implement, run → PASS; frontend typecheck/lint/build.
- [ ] **Step 5: Commit** `feat: see and edit the memory from the dashboard`.

### Task 14: Docs, settings and the eyes-closed test

**Files:**
- Modify: `docs/phone.md`, `README.md`, `CHANGELOG.md`, `.env.example`, `backend/API_REFERENCE.md`, `docs/architecture.md`

- [ ] **Step 1:** Document every new setting (`AEROGRAPH_REID_MODEL`, `AEROGRAPH_REID_NEW_THRESHOLD`, `AEROGRAPH_PLACE_MIN_SIM`, `AEROGRAPH_PLACE_MARGIN`, `AEROGRAPH_PERSONAL_MATCH_SIM`, `AEROGRAPH_RECORD_WALK`), the voice commands table, DINOv3 access (accept the licence, `hf auth login`; otherwise DINOv2), and the limits (screen on, chest mount, battery). README credits REMIND for the memory method and Meta's DINOv3 (its own licence) and DINOv2.
- [ ] **Step 2: Full verification:** full pytest (0 failures), `ruff check .`, `pnpm test`, `pnpm typecheck`, `pnpm lint` (0 errors), `pnpm build:static`. Paste the summary lines.
- [ ] **Step 3: Calibrate on the user's rooms:** two walks in two rooms on the phone; check place recognition names both correctly on a third walk; adjust `PLACE_*` and `PERSONAL_MATCH_SIM` only if they fail, recording the measured values in `.env.example` comments.
- [ ] **Step 4: Eyes-closed success test with the user** (spec "Success test", phase 1 items): cold start → hears "AeroGraph ready" and the room; moves a mug from desk to shelf between two walks → hears it moved and named as the same mug; asks where an object is; is warned before a chair; teaches and finds "my keys"; drops onto a bed and cancels with "I'm okay". Record what passed and what did not, in the final report.
- [ ] **Step 5: Commit** `docs: phone guide for the blind-first experience`.
