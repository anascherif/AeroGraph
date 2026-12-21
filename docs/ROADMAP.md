# Roadmap

AeroGraph is for blind and low-vision people who want a spoken memory of the
places they live and work in, and a safety check that calls for help when they
can't. It runs on their own hardware, for free.

What makes a release worth using, in order:

1. **It speaks the truth.** Directions, distances and "I don't know" are
   honest. A wrong "your phone is on the table" is worse than none.
2. **The safety check never fails silently.** Alerts go out, the wearer hears
   how it ended, and nothing cancels one by mistake.
3. **It is private.** Nothing leaves the machine unless the user turns a cloud
   service on, and they can delete what it remembers.
4. **It is easy to install** for a family member who is not a developer.

## Now (0.3.x)

- [ ] Try it end to end with real hardware and people: a phone IP camera, a
      screen reader (NVDA, VoiceOver, TalkBack), real Telegram and WhatsApp
      sends. Record what breaks as issues.
- [ ] Fix the `react-hooks/set-state-in-effect` lint warnings (currently
      allowed as warnings), mostly by reading browser storage through
      `useSyncExternalStore`.
- [ ] Remove keyframe embeddings whose session no longer exists (sessions
      deleted while visual search was still loading keep theirs).
- [ ] Run the WhatsApp bridge in Docker Compose (it listens on `127.0.0.1`
      today, so the backend container can't reach it).
- [ ] Format the Python code with `ruff format` in one dedicated pull request,
      then enforce it in CI.

## Next

- [ ] Recognise everyday objects YOLO's COCO classes miss (keys, glasses,
      wallet, medication), for example with an open-vocabulary detector.
- [ ] A fully offline mode: a small local language model for open questions,
      and local speech-to-text by default.
- [ ] More languages for spoken answers and the safety check.
- [ ] Haptic or earcon cues for obstacle alerts, for noisy streets.
- [ ] Export a session (JSON) and import it on another machine.

## Later

- [ ] A phone app that uses the phone's own camera, with no laptop.
- [ ] Shared places: a family keeps one memory of a home.
- [ ] Fall detection from phone motion sensors, fused with the camera signals.

Have an idea or need? Open a
[feature request](https://github.com/anascherif/AeroGraph/issues/new/choose).
