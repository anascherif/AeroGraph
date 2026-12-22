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

The link works once, for ten minutes: the phone swaps it for a key of its own,
so a photo of the QR code is no use to anyone afterwards. Next time just
reopen the page. While AeroGraph runs, in a second terminal:

```bash
python scripts/pair_phone.py               # a link for another phone
python scripts/pair_phone.py --list
python scripts/pair_phone.py --remove ID   # a lost phone is out at once
```

A phone paired before this version still holds the laptop's own token. Open a
new link on it, then delete `data/phone-token.txt` (or change
`AEROGRAPH_AUTH_TOKEN`) and restart, so the old token stops working.

To remove the warning for good, install the laptop's certificate on the
phone: copy `data/tls/aerograph-ca.crt` to it, then **Settings → Security
→ Encryption & credentials → Install a certificate → CA certificate**.

## Use it

Open the page and put the phone in a chest strap or shirt pocket, camera
facing ahead. There is nothing to start: the camera turns on by itself, you
hear a short tone and "AeroGraph ready", and a walk begins with the first
picture. It ends by itself after two minutes without one (phone locked or
page closed).

The screen, in the order TalkBack reads it:

| Control | What it does |
|---|---|
| **Ask** (half the screen) | Tap, speak, tap again. Every command below works here. |
| **What is around me?** | One tap: what the camera sees now, closest first. |
| **Read this to me** | One tap: reads a letter, box or sign. Tap again to stop. |
| **Pause camera / Resume camera** | Stops the camera without closing the page. |
| **Open the full dashboard** | For a sighted helper. |

### What you hear by itself

- **The room.** A few seconds into a walk AeroGraph recognises the room
  from earlier visits and says it ("Kitchen."). If it isn't sure it asks
  "Where are you?": answer by tapping Ask and saying "I am in the kitchen".
  It remembers that name for next time. In a room it doesn't know yet, it
  goes by the things in it: "This looks like the kitchen. I can see a
  refrigerator on your right." It knows kitchens, bathrooms, bedrooms and
  living rooms that way, and what you say always wins over its guess.
- **What changed.** About 8 seconds after the room is known, if anything
  is different since your last visit there, you hear the three most
  important changes: things in the way first, then things out of their
  usual place, moved, missing, new. "Say what changed for more."
- **Obstacles.** Things you can walk into: "Chair ahead, within reach", from the side it is on (left
  ear, right ear, both) with a tone, and a long double buzz when it is close
  in your way. The distance is measured before anything is said, and things
  more than about 2.5 metres away are not announced.
- **Sonar**, when turned on: a tick that speeds up as the nearest thing gets
  closer, panned to its side.

### Voice commands

Tap **Ask**, wait for the tone, speak normally, tap again. Small talk around the
instruction is ignored ("this is my mouse, can you see it? It's on the desk"),
and one sentence can hold two steps ("this is my bedroom and I'm going to the
kitchen"). Words that make no sense are said back to you.

| Say | What happens |
|---|---|
| "What is around me?" / "What do you see?" | What the camera sees now. |
| "What changed?" | Everything different since the last visit here. |
| "Where are my keys?" / "Have you seen the remote?" / "Help me find my wallet" | Where it is now, or when and where it was last seen, or "I may have seen something like that" from the pictures. |
| "Take me to my cup" / "Guide me to the chair" / "Take me to it" | Directions until it is within reach (below). "Stop" ends them. |
| "Find me a seat" / "Where can I sit?" | Directions to a chair, couch or bench that looks empty (nobody and no bag on it). Feel it before you sit. |
| "Read this to me" / "What does this say?" | Reads print (below). Then "Read everything" or "Spell that". |
| "When did I last see my mug?" / "Where do I usually keep my keys?" | Its story: last seen, and its usual place. |
| "This is my mouse" / "Remember this as my keys" | "Point the camera at your mouse, about an arm's length away." Do that until you hear it is remembered (about 5 seconds). From then on it is spotted on every walk. |
| "Forget my keys" | Forgets a taught thing. |
| "Where are my things?" | Where each taught thing was last seen. |
| "Did I leave anything behind?" | Your taught things last seen today in another room. |
| "What did I do today?" / "Where was I yesterday?" | The rooms you were in, with times, while the camera was on. |
| "What time is it?" / "What day is it?" | The time or the date. |
| "Remind me to take my pills at 8 PM" / "...every day at 8 AM" / "...in 20 minutes" / "...when you see the kettle" / "...when I'm in the kitchen" | Reminds you then (below). "What are my reminders?" and "cancel my reminders" manage them. |
| "Forget today" / "Forget everything" | Deletes it from the laptop, after you say "yes, forget today" or "yes, forget everything" (below). |
| "Where am I?" | The room's name. |
| "I am in the bedroom" / "This is my bedroom" | Names the room. Saying another room later starts a new walk there. |
| "I'm going to the kitchen" | Leaves this room. Say "I'm in the kitchen" when you get there. |
| "What did you hear?" | The last words it heard, to find out if it misheard you. |
| "Sonar on" / "Sonar off" | The distance tick. |
| "Be quiet" / "Talk more" | Only warnings, or everything again. Vibration always stays on. |
| "Shorter answers" / "Longer answers" | Only the main point, or everything. "Tell me more" gives the rest of a short answer. Warnings, readings and confirmations are never cut. |
| "Repeat" / "Say that again" | The last answer again. |
| "Slower" / "Faster" | Changes the voice's speed, and remembers it. Warnings never go faster than 1.25 times. |
| "Teach me" / "What can I say?" | A two-minute spoken lesson, with every sound. "Stop" ends it. |
| "Help" / "I need help" / "I've fallen" / "I'm in pain" | 5 seconds to cancel (tap anywhere or say "cancel"), then your emergency contacts are alerted. |
| "Practice help" | The same countdown, but nobody is told. |
| "I'm okay" | Answers "Are you okay?" after a fall. |
| Anything else | Answered from memory, or by the language model when one is set. |

### Take me to it

"Take me to my cup" gives directions as you walk: "Turn a little left, about
3 steps", "Straight ahead, about 1 step", then "Stop. Your cup is within
reach, a little to your left, low down." A soft beep comes from the side it
is on and speeds up as you get closer; a rising sound and a long buzz mean
you have arrived. If it leaves the picture you hear which way to turn. After
45 seconds without seeing it, it stops looking.

It works for the things the detector knows (cup, chair, bottle, laptop...)
and for taught things ("my keys"). Taught things are found more roughly, and
only once the room is known.

Distances come from the one camera, with no LiDAR: a depth model (Depth
Anything V2) estimates how far each part of the picture is. That also shows
things the detector has no name for, such as a wall or a box: "Stop.
Something is in the way. There is more room on your right."

**Keep using your cane or guide dog.** Distances are estimates and a new one
comes about once a second, so walk slowly. The camera can miss glass,
mirrors, stairs, holes and low things. AeroGraph never says that a way is
clear, and silence does not mean that it is.

### Reminders

It says back what it understood ("Okay. At 8 PM I'll remind you to take your
pills"), so a misheard time is caught. "At 8" means whichever 8 o'clock comes
next, and "every evening at 8" or "8 in the morning" settles it. The time, thing
or room can also come first ("at 8 PM, remind me to..."). A thing must first be out of view, and a room must be left and entered
again, so it never reminds you the moment you ask.

**Reminders only come while the phone page is open**, because a web page
can't speak on a locked phone. One that was missed is told when you come
back ("At 8 PM, while I was off, I should have reminded you..."). Don't let
this be your only alarm for medicine.

### The last half metre

When a thing you can pick up is within reach, AeroGraph says "Now hold out
your open hand, and I'll lead it there": "Move your hand a little right",
"Straight ahead. Reach forward", then "Your hand should be at your cup. Close
it gently." The beep now comes from the side your hand has to move to. "Stop"
ends it, and it stops by itself after 45 seconds.

Keep the hand open: the fingertips are worked out from the palm, so a fist
reads as further forward than it is. Knives, scissors, kettles and pans are
called sharp or hot before your hand goes out, and your hand is never led to
a stove, an oven, a person or an animal. It knows the kind of thing, not
whether it really is hot: always feel for heat yourself.

### More kinds of things

The standard detector knows 49 kinds of things. For about 60 more (glasses,
watch, doors, lamps, taps, sockets, kettle, stove, bins, desks, pillows,
cats and dogs...), run this once and restart the server:

```bash
python scripts/get_wide_detector.py
```

It is a second, slower model that looks once a second, so obstacle warnings
stay as quick as before. Then "where are my glasses?" and "take me to the
door" work without teaching. It says nothing unless it saw the thing twice,
and it misses a lot, above all small or far things.

It does **not** know keys, wallets, stairs, poles, brooms or ladders: when
tested it missed them or mixed them up. Teach it your keys and wallet
instead ("remember this as my keys"). These things are also left out of "what
changed", because a slow look can't tell "gone" from "missed".

### Read this to me

Hold the page or box flat in front of the camera. The phone takes a sharp
photo; if the print isn't all in view you hear how to move ("The left side
is cut off. Move the phone left.") and it tries again, up to six times.

- **A letter:** who it is from, then the lines that ask something of you
  (what to pay, by when). "Read everything" reads the rest.
- **Medicine:** name, strength and expiry date exactly as printed, and
  whether the date has passed. Anything it can't read well, or can't find,
  it says so instead of guessing.
- **Anything short:** all of it.

**Never take medicine on its word alone.** It can misread a digit; check
with a person or a pharmacist. It reads print, not handwriting, in English,
French and other Latin alphabets, with the phone's English voice. The photo
is read on the laptop and is not saved.

### Falls

The phone's motion sensor notices a fall (a drop, a hard impact, then
lying still) and the phone asks "Are you okay?" out loud and with a buzz
every 3 seconds. Say "I'm okay" or tap the screen to cancel. With no answer
your contacts get a message with the time and the last known room. The
laptop does not judge falls from the pictures: a phone held still or put down
looks like one, which gave false alarms. `AEROGRAPH_PHONE_CAMERA_FALLS=1` turns
that check on as well.

## What runs where

| On the phone | On the laptop |
|---|---|
| Camera frames, about 6 a second, 640 px JPEG | Object detection (YOLO11s, shaped for a phone held upright) and the walk's memory |
| Recording questions, the fall detector, earcons and sonar | Speech-to-text with Parakeet V2, the offline model from [Handy](https://github.com/cjpais/handy); Groq when it fails or for "Are you okay?" answers, which can be Arabic |
| Speaking answers and warnings | Answers: from memory, or Groq / NVIDIA for open questions |
| Vibration | Object identities and the lasting memory, after [REMIND](https://github.com/cvar-vision-dl/remind-reid-tracker), on DINOv3; room recognition and taught things on CLIP |

Audio and pictures go only to the laptop, except: a recording goes to Groq if
the offline model fails or what it heard makes no known command, and the text
of an open question or an unknown command goes to the language model. Set `AEROGRAPH_STT_ENGINE=local` to keep all audio on the
laptop.

## Lasting memory

AeroGraph remembers **things, not people**: each chair, mug or bag it sees
is kept with a visual fingerprint, the room, what it was near and when. On
the next walk it recognises the same mug, so it can tell "your mug moved
from the desk to the shelf" from "a new mug". Taught things ("my keys") are
looked for on every walk, in any room. People are never stored or
identified.

The fingerprints come from Meta's DINOv3 (ViT-S/16), the model REMIND
uses. It needs a free Hugging Face account that has accepted the DINOv3
licence:

1. Open https://huggingface.co/facebook/dinov3-vits16-pretrain-lvd1689m,
   log in and accept the licence.
2. On the laptop: `hf auth login` and paste a read token.

Without that, AeroGraph uses DINOv2 (no licence step), which is a little
weaker. A sighted helper can see, name ("blue mug") and delete what is
remembered in the dashboard's **Memory** tab. Deleting a walk in the
Sessions tab removes its sightings too.

### Forgetting

"Forget today" deletes today's walks: rooms, sightings, pictures' search
data and any recorded video. "Forget everything" also deletes all older walks and
the things you taught it. Nothing happens until you repeat it with "yes"
within a minute, and it tells you if anything could not be deleted. Your
emergency contacts and the list of past alerts stay. The
camera stays on, so a new walk begins at once: pause it first if you don't
want that.

## Settings

In `.env`. The defaults are starting points; change one only if the
behaviour below happens in your home.

| Setting | Default | Change it when |
|---|---|---|
| `AEROGRAPH_REID_MODEL` | `auto` | `auto` is DINOv3, else DINOv2. `dinov3`, `dinov2` or `clip` to force one. |
| `AEROGRAPH_REID_NEW_THRESHOLD` | 0.65 (DINO), 0.80 (CLIP) | One object keeps getting two numbers: lower it. Two objects share one: raise it. `scripts/calibrate_reid.py` measures it on a recorded walk. |
| `AEROGRAPH_PLACE_MIN_SIM` | 0.80 | It keeps asking "Where are you?" in a room it knows: lower it. It names the wrong room: raise it. |
| `AEROGRAPH_PLACE_MARGIN` | 0.03 | It mixes up two similar rooms: raise it (it will ask more often). |
| `AEROGRAPH_PERSONAL_MATCH_SIM` | 0.80 | A taught thing is never spotted: lower it. Other things are taken for it: raise it. |
| `AEROGRAPH_VISUAL_SEARCH_MIN_SIM` | 0.25 | "I may have seen something like that" comes too often for wrong things: raise it. |
| `AEROGRAPH_DEPTH` | 1 | 0 guides by apparent size only, which saves CPU and memory; no step counts, no "something is in the way". |
| `AEROGRAPH_DEPTH_SCALE` | 1.0 | It says 4 steps when it is 2: use 0.5. It says 2 when it is 4: use 2.0. |
| `AEROGRAPH_PHONE_HAZARD_COOLDOWN_S` | 30 | The same obstacle is announced too often: raise it. It is always announced again when it gets closer. |
| `AEROGRAPH_LOG_SPEECH` | 0 | 1 keeps each recording of your voice, what was heard and what was answered in `data/speech/`, to find out why it misunderstands. "Forget everything" deletes them. |
| `AEROGRAPH_RECORD_WALK` | 0 | 1 saves every walk as a video in `data/recordings/` for tuning. It records your home: turn it off after. |
| `AEROGRAPH_REID` | 1 | 0 turns object identities and the lasting memory off. |

## Limits

- **The screen must stay on.** Android stops a web page's camera when the
  phone locks. The page keeps the screen awake; set the screen to dim but
  not lock if your phone ignores it.
- **Wear it on the chest.** In a hand or pocket the camera sees the floor
  or the inside of the pocket. A chest strap or lanyard clip pointing ahead
  works best; it also keeps the fall detector's readings clean.
- **Battery.** Camera, Wi-Fi and the screen stay on for the whole walk,
  which drains the battery much faster than normal use. Charge between
  walks.
- **Home Wi-Fi only.** The laptop does the seeing. Outside its Wi-Fi the
  phone says the laptop is unreachable; obstacle warnings stop.
- **English only** for now.

## Troubleshooting

| What you see | What to do |
|---|---|
| The page never loads | Phone and laptop on the same Wi-Fi? Some routers isolate guests: use the main network. |
| "The camera is blocked" | Chrome → ⋮ → Settings → Site settings → Camera: allow the laptop's address. |
| "needs its secure https address" | You opened `http://`. Use the `https://` link from the laptop. |
| "The laptop refused this phone" | The token changed. Scan the new QR code. |
| Answers say "from memory" | No language model key works; see `.env`. Memory answers still work offline. |
