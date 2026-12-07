# Todos

Sketches for work not yet done, one file per idea, each opening with a
**Status:** line. When one lands, mark it DONE with the date (its decisions
become the record), or fold the useful background into `docs/notes/`.

Work on the Outhouse Framework's side (its `freeze` wrapper, deploy's use of
the `_frozen` marker) is out of scope here and lives in its own docs, e.g. its
`docs/migration/mpfreezer.md`.

## Current sketches

- [hardware-verification.md](hardware-verification.md) — what has and hasn't
  been built and flashed on a real board, per port. Both ports passed on the
  cache 2026-12-04 (rp2 on a Pico; esp32 on a C5 and a P4), and esp32 with
  the in-container clone 2026-12-03.
- [build-cache.md](build-cache.md) — a host-side MicroPython clone with a
  worktree per commit, so builds stop re-cloning. Planned and built
  2026-12-04; open: shared submodules.
- [fork-builds.md](fork-builds.md) — build MicroPython from another repo (a
  fork with unreleased fixes) through a `micropython_repo:` key, and keep the
  REPL banner under the 130 bytes a CP2102 console can take. Built
  2026-12-07; left: a build from a real fork.
