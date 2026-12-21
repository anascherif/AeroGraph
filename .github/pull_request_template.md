## What and why

<!-- What changes for the wearer, the family or the developer, and why. Link the issue: "Fixes #123". -->

## How I checked it

<!-- Commands you ran and what you tried by hand (screen reader, real camera, real alert channel). -->

- [ ] `ruff check backend` and `python -m pytest` pass
- [ ] `pnpm lint`, `pnpm typecheck`, `pnpm test` and `pnpm build` pass (if the dashboard changed)
- [ ] New behaviour has a test that failed before the change

## Checklist

- [ ] Safety: this cannot stop an alert from going out or cancel one by mistake (or a test shows it)
- [ ] Accessibility: new controls have labels, 44 px targets, and announce changes
- [ ] Privacy: no frames, locations, transcripts, tokens or phone numbers in logs
- [ ] Docs: `API_REFERENCE.md`, `.env.example` and `CHANGELOG.md` updated where needed
