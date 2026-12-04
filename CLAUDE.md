# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

`mpfreezer` builds MicroPython firmware with a project's modules frozen in, in
a container (podman or docker). It takes a build spec (MicroPython ref, port,
board), a root directory, the paths under it to freeze and an output path;
generates the manifest and the `_frozen` marker; runs the build; and copies
the firmware out. It was split out of the Outhouse Framework, where it was
`tools/freeze/`, on 2026-12-03 with its history (`git filter-repo`). The
Outhouse Framework is the first consumer: its `freeze` command resolves a
board's env, stages its tree and calls `build_firmware`. That side is the
Outhouse Framework's `docs/migration/mpfreezer.md`, not a todo here.

It knows nothing about outhouse: no boards, envs, ids, projects or staging.
Keep it that way. That's what makes it publishable on its own.

In docs, call it "the Outhouse Framework" and don't use relative paths to its
repo (no `../pico2-boiler`): name its files as "the Outhouse Framework's
`docs/...`". This repo is public: never copy a real board's config, id or
credentials into a test or doc; invent values.

It's a host tool: CPython 3.9+, depends on `click` and `mpyaml`. It runs no
code on a board.

## Layout

- `src/mpfreezer/` — the package (a standard src layout, not `src/lib/` like
  our on-device libraries, since nothing here goes to a board):
  - `cli.py` — the `mpfreezer` click group, its `build` command, and
    `build_firmware` (the Python entry point wrappers call).
  - `config.py` — the spec: slicing the root-level `freezer:` section out of
    any YAML file, parsing it with mpyaml, merging overrides, and
    `build_spec` validation (required keys, unknown keys refused).
  - `manifest.py` — pure string generation of `manifest.py` and the
    `_frozen` marker; `validate_entries`.
  - `ports.py` — the port table: images, esp-idf detection (the one network
    boundary, `fetch_from_github`), the board-or-port base manifest, artifacts.
  - `build.py` — the build script, the container argv, the runtime choice,
    and `run()`, the one seam that shells out.
- `tests/mpfreezer/*Test.py` — unittest suite, one file per module.
  `tests/PackageTest.py` checks the PyPI packages.
- `docs/design.md` — the design doc, moved from the Outhouse Framework's
  `docs/todos/freeze-tool.md`. `docs/notes/` — background. `docs/todos/` —
  one sketch per idea with a **Status:** line, indexed in
  `docs/todos/README.md`.

Everything except `build.run()` and `ports.fetch_from_github` is pure and
tested without a container or network: tests mock those two seams. Keep new
code on the same side of that line.

Tests are in Arrange / Act / Assert style (`# Arrange`, `# Act`, `# Assert`
blocks, merged as `# Act / Assert` when they collapse) with
`assertEqual(actual, expected)`.

## Contracts

- **The `_frozen` marker** (`manifest.marker_source`): every image freezes
  `_frozen` with `MODULES`, the list of `freeze:` entries. Deploy tools rely on
  it (the Outhouse Framework's deploy reads it to decide what to skip copying).
  Changing its shape is a breaking change.
- **The stock base manifest is included** first, board's if it has one else the
  port's. Dropping it loses esp32's `_boot.py`, and the board has no
  filesystem.
- **The spec keys and their path rules** (README "The spec"). Relative paths in
  a file are relative to that file; on the command line, to the current
  directory.

## Commands

```shell
pip install -r requirements.txt
python tests/run_tests.py        # discovers tests/**/*Test.py
python tests/run_tests.py -v
python -m mpfreezer build some.yaml --manifest-only   # no container needed
```

## Releasing

mpfreezer is on PyPI so the Outhouse Framework can depend on it through its
`[freeze]` extra. The wheel holds only `src/mpfreezer/` (installed as
`mpfreezer/`, with the `mpfreezer` console script), and the sdist adds
`README.md`, `LICENSE`, `pyproject.toml` and hatchling's `.gitignore`;
`tests/PackageTest.py` builds both and fails on anything else. The version
lives in one place, `__version__` in `src/mpfreezer/__init__.py`.

Stay on `0.x`: esp32 has been flashed and run on hardware (2026-12-03), but
rp2 needs the same before 1.0 (`docs/todos/hardware-verification.md`).

To release: bump `__version__`, commit, then push a tag that is the version
number (`git tag 0.1.0 && git push origin 0.1.0`). `.github/workflows/publish.yml`
checks the tag against `__version__`, runs the tests, builds, and uploads
through PyPI's trusted publishing (no token; the PyPI project lists
`the-outhouse/mpfreezer`, `publish.yml` and the `pypi` environment). A version
can't be uploaded twice, so a bad release needs a new number.
