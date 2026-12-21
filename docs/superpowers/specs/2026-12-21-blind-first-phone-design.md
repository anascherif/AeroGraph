# Blind-first phone: design

Status: draft for approval, 2026-12-21.

## Intent

A blind person should be able to use AeroGraph with only their Android
phone, at home and outside, without ever looking at a screen and without
learning words like "session", "dashboard" or "compare". The laptop is the
brain at home; the phone must stay useful when the laptop is out of reach.
The dashboard remains, but for sighted helpers and family, not for the
person walking.

The trigger: on the first real phone test everything worked, but too
little was recognised, CLIP was barely used, fall detection guessed from
the image, and "what changed" refused to work until a session was started.

## Goals

1. **Nothing to set up while using it.** Opening the app starts the camera,
   works out where you are, and is ready to answer. No session to start or
   stop: walks begin and end by themselves.
2. **Everything by voice and sound.** Every feature reachable by a spoken
   command or one large button; every result spoken; state shown by
   earcons (short sounds) and vibration, not only text.
3. **Recognise what matters to a blind person**: keys, glasses, wallet,
   phone, doors, stairs, poles, bins, kerbs, cars and bikes, not only the
   49 COCO types used today.
4. **Your own things.** "Remember this as my keys" teaches it a personal
   object; "where are my keys?" finds it later.
5. **Real fall detection** from the phone's accelerometer, not the camera.
6. **"What changed" spoken on arrival** at a known place, hazards first.
7. **A memory of individual things, not of categories.** Every object it
   sees gets a lasting identity across days and visits ("your mug",
   "the hall chair"), so it can say where a thing is usually kept, when it
   moved, and when something is out of its usual place.
8. **Works outside without the laptop**: obstacle warnings, "what's around
   me", fall detection and the last known positions of things all run on the
   phone. Memory and open questions catch up when the laptop is reachable.

## Non-goals

- A native Android app. It stays a web app in Chrome, installed to the home
  screen. (Consequence: nothing runs while the screen is off; see Limits.)
- Navigation, routes or GPS directions.
- Reading text (OCR) and describing scenes in sentences. Good later; not now.
- iPhone support beyond "may work".

## Anti-goals (failure even if it technically works)

- Saying a path is safe or clear. Never.
- Talking too much. Silence is the default; one warning at a time, no
  repeats for things already announced.
- Any step after pairing that needs sight.
- Video or photos leaving the home (cloud gets text questions only, and
  audio only if the offline speech model fails and that is allowed).
- Recognising or naming people.
- A false "help" alert that cannot be cancelled by voice or one tap.

## Constraints

- Laptop: i7-1185G7, no NVIDIA GPU, 31 GB RAM. Phone: Android, Chrome,
  model unknown, so on-phone speed must be measured, not assumed.
- Existing stack: FastAPI `/v1` API, YOLO ONNX detector, CLIP RN50 +
  ChromaDB keyframes (keyframes already carry `location_name`), Parakeet
  speech-to-text, Next.js static export served by the backend over HTTPS
  with a self-signed local CA.
- Chrome only allows a service worker (needed for offline use) on a
  trusted HTTPS origin: the local CA must be installed on the phone once,
  or the laptop must be reached through Tailscale's real certificates.
- Ultralytics and YOLOE are AGPL-3.0. The project already depends on
  Ultralytics; YOLOE does not change that, but the README must say so.

## Approaches considered

| | What it is | Trade-off |
|---|---|---|
| A | Home only: laptop stays the only brain | Fastest; useless outside |
| **B (chosen)** | **Laptop brain at home, phone does detection and safety itself, sync when reachable** | **Much more work; useful everywhere** |
| C | Cloud server | Simple reach; video leaves home, costs money, against the anti-goals |

The user chose B on 2026-12-21.

## The design

Built in three phases, each usable on its own. Order: phase 1 makes the
experience right at home, phase 2 widens recognition with a model that
phase 3 then runs on the phone.

### Phase 1: blind-first experience at home

**Object memory: REMIND across days (the centrepiece).** Today's
`IdentityTracker` follows REMIND's method (an appearance bank per object,
the set of its neighbours, Hungarian matching, and "not sure yet" instead
of a guess) but keeps identities only for one walk, in memory, and uses
CLIP, which is good at kinds of things and weak at telling two similar
mugs apart. Phase 1 makes it a lasting memory:

- **Better fingerprints.** Appearance embeddings from DINOv3 ViT-S/16
  (`facebook/dinov3-vits16-pretrain-lvd1689m`, about 21M parameters,
  CPU-friendly), as REMIND uses. DINOv3 is gated: it downloads with the
  user's own Hugging Face token once they have accepted its licence, and
  its weights are never shipped with AeroGraph. Anyone without access gets
  DINOv2 ViT-S/14 (Apache-2.0) automatically. Each stored embedding
  records its model, and the two are never compared with each other; a
  switch of model re-learns fingerprints over the next visits. CLIP stays
  for everything that starts from words.
- **Stored, per place.** Each lasting object has: class, a bank of up to 16
  DINOv2 embeddings, its neighbours (other lasting objects seen with it),
  and a history of sightings (time, walk, direction, distance band, which
  anchors it was near). Stored in SQLite next to the sessions, with the
  embeddings as blobs; deleting a walk or place deletes its share.
- **Matched across visits.** At the start of a walk at a known place, the
  tracker is seeded with that place's lasting objects as "remembered"
  tracks. New observations match them with REMIND's cost (appearance plus
  neighbour overlap); a remembered object matched twice becomes
  "confirmed here again". Unmatched for the whole walk while its spot was
  in view (the existing out-of-view check decides) means "missing".
- **Room-anchored positions.** The camera never stands in the same place
  twice, so positions are kept relative to big, rarely moved objects that
  the memory has seen many times (bed, sofa, table, desk, fridge, door):
  "on the table", "between the bed and the door". "Moved" means its
  anchors changed, not its pixels.
- **Usual places.** After several visits each object has a usual anchor.
  "Out of place" is a strong, spoken change: "The hall chair is not by the
  desk where it usually is; it's near the door." A thing out of place in
  the walking area ranks as a hazard.
- **Its story.** "When did I last see my bag?", "where do I usually leave
  my keys?", "what was on the table this morning?" answer from the
  sightings history. Personal objects (below) are lasting objects with a
  name you gave.

Answers stay honest about confidence: "I think", "the last time I saw
it", "I'm not sure it's the same mug". People are never given a lasting
identity.

**Opening the app.** The phone page starts the camera at once (one
permission prompt, first time only), says "AeroGraph ready", and plays a
rising earcon. Walks become automatic: the server starts a walk when phone
frames arrive and ends it after 2 minutes without frames or when the app
is closed. The words "session" and "walk" disappear from what is spoken.

**Where am I.** For the first 3 seconds the server embeds the incoming
frames with CLIP and compares them with stored keyframes, grouped by
`location_name`. A clear winner (margin to the second place above a
threshold) is announced: "You're in the kitchen." No clear winner: the
phone asks once, "Where are you?", and the spoken answer becomes the
place's name. Saying "I'm in the bedroom" at any time corrects it.

**What changed, automatically.** About 8 seconds after the place is known,
if an earlier visit exists, the phone says at most three changes, hazards
first: "Since yesterday: a bag is on the floor ahead. The chair moved to
your left." Then: "Say 'what changed' for more." Nothing changed means
nothing is said. "What changed" on demand always works; it compares the
live view with the last visit, so it never asks for a session.

**Voice commands.** One "Ask" control (the whole top half of the screen),
plus the earlier spoken questions. The server classifies the transcript
into an intent before falling back to a question:

| Say | Does |
|---|---|
| what's around me / what do you see | closest things first, with directions |
| what changed | the comparison above |
| where is my X / have you seen X | memory, personal objects, then visual search |
| remember this as my X | teach a personal object (below) |
| where am I / I'm in the X | place recognition / rename |
| sonar on / sonar off | the sound mode below |
| be quiet / talk more | fewer or more warnings |
| help / call for help | alert contacts after a 5 s spoken countdown, cancellable |
| I'm okay / stop | cancel a check or alert, stop speaking |
| anything else | the existing question answering |

Intent matching is keyword rules in English, with the language model as
fallback; a misheard command must fail safe
(become a question, never an alert without the countdown).

**Sound and touch.** Earcons for: listening, stopped listening, ready,
lost connection, back. Obstacle warnings keep their words and gain stereo
direction (Web Audio panning: a chair on the left is heard on the left).
Optional **sonar mode**: a soft repeating tick for the nearest thing ahead
in the walking path, faster as it gets closer, panned to its side. Vibration
patterns: one short buzz for "seen", a double buzz for close, long pulses
for the safety check.

**Your own things (CLIP).** "Remember this as my keys": the phone asks you
to hold the object in front of the camera, takes 5 frames over 2 seconds,
and stores CLIP embeddings of their centre crops under "keys". While
walking, once a second, the laptop embeds a 3x3 grid of tiles of the
current frame plus the detector's boxes and matches them against personal
objects. A match above threshold on 2 of the last 3 checks is a sighting
with time, place and direction ("on your left"). "Where are my keys?"
answers with the last sighting and is honest: "I think I saw your keys on
the table to your left in the kitchen, 10 minutes ago."

CLIP is then used for four things: places, personal objects, telling
objects of one kind apart (existing), and "have you seen my red bag?"
(existing visual search, now reachable by voice).

**Fall detection (accelerometer).** The phone reads `DeviceMotionEvent`
at about 60 Hz and runs a small state machine:

1. free fall: total acceleration below 0.4 g for at least 80 ms, then
2. impact: above 2.5 g within 1 s, then
3. stillness: little movement for 8 s, with the phone's orientation changed
   by more than 45 degrees from before the fall.

All three trigger the existing "Are you okay?" check, now driven from the
phone: loud speech, long vibration, a full-screen "I'm okay" button, and a
spoken answer. The camera signals remain as a second opinion when the
phone is not carried (for example on a table pointing at the room). The
thresholds start from the published fall-detection literature and are
tuned with recorded traces: drop on a bed, sit down hard, run, jump, phone
dropped alone (which must not alarm: free fall + impact but the camera
then sees a ceiling or floor at rest, and the phone was not moving like a
walking person before).

**Dashboard for helpers.** Unchanged in purpose. It gains the personal
objects list (rename, delete) and the place list, and keeps everything
reachable by keyboard and screen reader.

### Phase 2: recognise more

Upgrade Ultralytics to a version with YOLOE. Export YOLOE-11S with a
curated, fixed vocabulary of about 150 names chosen for blind users
(household items like keys, glasses, wallet, remote, bag, shoes, plus
mobility hazards like stairs, door, open door, pole, bin, kerb, step,
bicycle, scooter, car, wet floor sign) to ONNX at 416 px. It replaces
YOLO11n on the laptop if it runs at 6 fps or more there; the vocabulary
lives in one file both laptop and phone read. `spatial_phrasing` gains
spoken names and hazard ranks for the new classes. People stay excluded
from identity.

### Phase 3: on the phone, outside

**Detection on the phone.** onnxruntime-web runs the detector in Chrome,
WebGPU when present, else multithreaded WASM (the server sends the COOP/COEP
headers that threads need). On first run the phone benchmarks the phase 2
model and YOLO11n at 320 px and keeps the best one reaching 4 fps or more.
The obstacle announcer's rules move to a shared TypeScript port, tested
against the same fixtures as the Python one so both speak the same way.

**Working without the laptop.** The phone checks the laptop every 10 s.
When unreachable it says once "Working on my own", and then:

- obstacle warnings, sonar, "what's around me" and fall detection run as
  usual on the phone;
- what it sees is kept in a small IndexedDB log (class, direction,
  distance band, time, place), so "where is my X" can answer from the last
  sightings;
- questions that need the laptop get "I'll be able to answer that when
  I'm back home" (or, with Tailscale, keep working from anywhere).

When the laptop is back it says "Connected", and the log syncs through a
new `POST /v1/phone/sync` into the walk history.

**Help when the laptop is unreachable.** After a confirmed fall or a
"help" command the phone, in order: sends through the laptop if
reachable; else, if the helper enabled it during pairing, sends the
Telegram alert directly from the phone using a bot token stored only on
the phone; else plays a loud alarm and repeats "I have fallen, please
help" until cancelled.

**Offline install.** A service worker caches the app and model, so the
app opens with no network at all. This requires the trusted origin noted
in Constraints; pairing walks the helper through installing the
certificate (or Tailscale), with screenshots in `docs/phone.md`.

## Limits stated to users

- The phone must be unlocked with AeroGraph open: Chrome stops the camera
  and sensors when the screen is off or the app is in the background.
- Best carried on a chest lanyard or mount, camera forward. Handheld works
  but warnings follow where the phone points, not where you walk.
- Battery: continuous camera and detection drain it; the docs give
  measured hours for the test phone.
- It can miss things. It never says a path is safe.

## Success test (with the user, eyes closed)

From a cold start, without sight: open the app and hear where you are;
hear what changed, including a mug moved from the desk to the shelf since
yesterday and named as the same mug; ask where an object is and get a direction; be warned
before reaching a chair; teach and then find "my keys"; drop onto a bed
and cancel the check by saying "I'm okay"; walk out of Wi-Fi range and
still get obstacle warnings; come back and hear "Connected".

## Testing

- Backend: object memory (matching across visits on recorded walks of the
  same room on different days, usual places, out-of-place, missing),
  intent classifier, auto walks, place recognition, personal objects, sync endpoint, YOLOE vocabulary mapping: unit tests, TDD.
- Phone logic in plain TypeScript modules with `node --test`: the fall
  state machine on recorded accelerometer traces (real ones from the
  user's phone, saved as fixtures), the announcer port against the Python
  fixtures, intent parsing, offline log and sync.
- Measured, not assumed: on-phone fps for each model, laptop fps for
  YOLOE, battery per hour, fall detector false alarms over a normal walk.

## Decided by the builder (Claude), stated here for review

- Phase order 1, 2, 3.
- Accelerometer thresholds as above, to be tuned on recorded traces.
- Personal objects via CLIP tiles, not a trained detector.
- Telegram-from-phone is opt-in, set up by the helper, token never leaves
  the phone except to Telegram.
- Tailscale is documented as optional, not required.
- DINOv2 ViT-S/14 as the fallback fingerprint model; CLIP for words and
  places. SQLite for the object memory.

## Decided by the user

- Approach B (home and outside), 2026-12-21.
- English only for now, 2026-12-21. Speech in and out stays fully offline
  on the laptop (Parakeet V3) except the existing cloud fallback.
- The object memory, after REMIND, is the centrepiece.
- DINOv3 for fingerprints: the user has accepted its licence, 2026-12-21.
