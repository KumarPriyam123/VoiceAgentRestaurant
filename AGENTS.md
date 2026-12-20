# Working in this repo

@[Project rules](CLAUDE.md)

If the line above was not expanded, open `CLAUDE.md` and read all of it before anything else. It holds the rules of this project (invariants I1–I12, architecture, commands, testing rules, hazards) and they apply to every contributor and every tool.

Then read, in this order:

1. `docs/HANDOFF.md`: "Start here" says which branch to work on, what is done, what is half done and what waits on a person.
2. The current phase file in `docs/phases/`.
3. `docs/DECISIONS.md` and `docs/RETRO.md` for the area you are about to change, before changing it.

## Easy to get wrong

- **Ask before**: pushing, opening or merging a pull request, anything that costs money (every paid suite and `LIVE=1` test prints an estimate first), downloading models, deleting data.
- **Never** print or commit values from `.env`, and never ask for a key in chat: the owner types keys into `.env`. Check only whether a key is set.
- **Never commit** recordings, consent records, raw eval results or anything under `data/`. The repository is public.
- Tick a box in a phase file only for what you ran and saw pass. A test against a fake does not prove that the real API works: say which one it was.
- Never change a test, a threshold or a safety gate to make something pass. If a test encoded wrong behaviour, fix it and say why in RETRO.
- Work from the repository root in Git Bash. Commands live in `scripts/*.sh`; there is no `make`.
- `scripts/test.sh` uses the one shared database `orderbol_test`. Run it once at a time, on mains power: two timing tests fail on a throttled laptop.
- Run checks and commits as separate steps. `pytest | tail && git commit` commits on failure.
