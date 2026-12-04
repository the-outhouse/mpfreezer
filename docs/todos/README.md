# Todos

Sketches for work not yet done, one file per idea, each opening with a
**Status:** line. When one lands, mark it DONE with the date (its decisions
become the record), or fold the useful background into `docs/notes/`.

Work on the Outhouse Framework's side (its `freeze` wrapper, deploy's use of
the `_frozen` marker) is out of scope here and lives in its own docs, e.g. its
`docs/migration/mpfreezer.md`.

## Current sketches

- [hardware-verification.md](hardware-verification.md) — what has and hasn't
  been built and flashed on a real board, per port. esp32 passed
  2026-12-03; rp2 is open and gates 1.0.
- [build-cache.md](build-cache.md) — a cached host-side MicroPython clone
  with a worktree per ref, so builds stop re-cloning.
