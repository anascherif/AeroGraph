# Contributing to AeroGraph

Thanks for helping. AeroGraph is used by blind and low-vision people, often to
find their way around and sometimes to call for help. That shapes how we work:

- **Safety first.** A change that could stop an alert going out, or cancel one
  by mistake, needs a test that proves it cannot. Read [docs/safety.md](docs/safety.md) before touching
  `backend/pipeline/safety_*` or `backend/notifiers/`.
- **Voice first.** Everything the wearer needs must work without looking at a
  screen. The dashboard is for family and helpers.
- **Accessible UI.** Every control has a label, targets are at least 44 px,
  text meets WCAG AA contrast, and changes are announced in the live regions,
  not by toasts alone.
- **Private by default.** Camera frames, locations, transcripts and phone
  numbers stay on the user's machine unless they turn on a cloud service, and
  they never go into logs.

## Ways to help

- Try it and [report what broke](https://github.com/anascherif/AeroGraph/issues/new/choose),
  especially with a real screen reader, phone camera or alert channel.
- Pick an issue labelled `good first issue` or `help wanted`, or something from
  the [roadmap](docs/ROADMAP.md). Comment first so two people don't do the same
  work.
- Improve the docs, or add answers in a language the safety check doesn't
  understand yet (see `backend/pipeline/safety_answers.py` and its phrase table
  test).

## Set up

You need Python 3.10+, Node.js 22.6+ and pnpm (`corepack enable` installs the
version pinned in `frontend/package.json`).

```bash
git clone https://github.com/anascherif/AeroGraph.git
cd AeroGraph

python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r backend/requirements-dev.txt

cd frontend && pnpm install
```

`requirements-dev.txt` is enough for the tests and linters. To run the real
pipeline (YOLO, CLIP), install `backend/requirements-visual.txt` and then
`backend/requirements.txt` as the README describes.

## Check your change

The same checks run in CI on every pull request:

```bash
# Backend
ruff check backend
python -m pytest

# Dashboard (from frontend/)
pnpm lint
pnpm typecheck
pnpm test
pnpm build
```

The backend suite fakes the camera, the detector and the model clients, so it
runs in under a minute on a laptop without a GPU or API keys.

## Pull requests

1. Branch from `main`: `fix/short-description` or `feat/short-description`.
2. Write the test first for a bug fix or new behaviour, and watch it fail.
3. Keep each pull request to one change. Refactors go in their own PR.
4. Use [Conventional Commits](https://www.conventionalcommits.org/) for commit
   messages: `fix(safety): ...`, `feat(dashboard): ...`, `docs: ...`.
5. Update `backend/API_REFERENCE.md` when you change an endpoint, `.env.example`
   when you add a setting, and `CHANGELOG.md` under **Unreleased**.
6. Fill in the pull request template, including how you checked it.

## Code style

- **Python:** `ruff check` must pass. Type hints on public functions. Comments
  explain *why* (a workaround, a constraint, a formula's source), not *what*.
- **TypeScript/React:** `pnpm lint` and `pnpm typecheck` must pass. Components
  live in `frontend/components/aerograph/`, shared logic in
  `frontend/lib/aerograph/`. Files under `components/ui/` come from shadcn;
  change them only when needed.
- **Words the user hears:** short, plain, and honest about uncertainty. "I
  can't recognise keys yet" beats a guess.

## Reporting security problems

Please don't open a public issue. See [SECURITY.md](SECURITY.md).

## Code of conduct

Everyone taking part agrees to follow the [Code of Conduct](CODE_OF_CONDUCT.md).
