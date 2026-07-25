# Firmware freeze tool

**Status:** idea / not started
**Area:** new `tools/freeze/` + `freeze.py` (repo root); reads `src/configs/<env>.yaml`'s `freezer:` block; touches `tools/deploy/stage.py`
**Prereq:** none to build the firmware; the *drift guard* (below) wants the same per-file hashing `--mpy` would benefit from, but nothing blocks a first cut.

## Motivation

`--mpy` (see [deploy-tool.md](deploy-tool.md) and
[../notes/device-memory-checking.md](../notes/device-memory-checking.md)) took the
big win — cross-compiling `.py` to `.mpy` removes the transient parse-tree cost
that made large modules unimportable on the d1mini. Freezing is the next step past
it, and a strictly bigger one for the stable core:

- A `.mpy` on the filesystem still costs **heap** — it's read off the FS and its
  bytecode lives in RAM.
- A **frozen** module is compiled into the firmware image and executes **in
  place from flash**. It costs no filesystem space and (for the bytecode itself)
  no heap. It also can't be corrupted by a bad partial deploy.

The perfect freeze candidates are exactly the large, stable, early-imported
modules that never change between deploys: `microdot`, `utemplate`, `lib/yaml.py`,
`lib/crypto`, `lib/net`. That's precisely the `freezer.freeze:` list drafted in
`configs/d1mini.yaml`. Everything a controller/config author actually iterates on
(`controllers/`, `lib/model/**`, the configs) stays on the filesystem where a
plain `deploy.py` still updates it in seconds.

## The config block

A board opts into custom firmware with a per-board `freezer:` block — the one in
`configs/d1mini.yaml`:

```yaml
freezer:
  micropython_ref: v1.28.0          # git tag/branch of micropython to build
  port: esp32                       # ports/<port>
  board: ESP32_GENERIC              # BOARD=<board>
  out: micropython/1.28/OUTHOUSE_ESP32_GENERIC-v1.28.0.bin
  freeze:
    - microdot
    - utemplate
    - lib/yaml.py
    - lib/crypto
    - lib/net
```

The keys split into **build coordinates** and **payload**:

- `micropython_ref` / `port` / `board` are what the build needs to fetch and
  target — the git tag to check out, `ports/<port>`, and `BOARD=<board>`. They're
  the same three facts a stock firmware download's filename encodes, made explicit
  because the tool *compiles* rather than downloads (see below).
- `out:` is where the built `.bin` lands, alongside the stock firmware in
  `micropython/`. The `OUTHOUSE_` filename prefix is deliberate: it's the only
  on-shelf signal that a board is running custom firmware rather than the vanilla
  download, which matters when debugging "why is my edit not taking" (see drift,
  below).
- `freeze:` is the payload — each entry a path *relative to `src/`*, a directory
  (freeze the whole package) or a file (freeze that one module). This list is the
  whole point: it maps one-to-one onto MicroPython `freeze()` calls with no
  special-casing, so the config *is* the manifest (see below).

## What freezing actually requires

A real build, per port, with a full toolchain — this is the heavy, untestable
boundary, and the tool should treat it like `deploy/remote.py` treats `mpremote`:
a thin shell around an external process, kept small so the pure logic around it
stays unit-testable.

- **esp32** (the d1mini): needs **esp-idf** + `mpy-cross`. Realistically run in
  Docker (`espressif/idf` + a micropython checkout), because a host esp-idf
  install is heavy and version-pinned to the MicroPython tag.
- **rp2** (the Pico 2, if we ever freeze there): cmake + `arm-none-eabi-gcc` +
  `pico-sdk`, **no** esp-idf. Different container, same manifest.

Both ports honour the same knob:
`make -C ports/<port> BOARD=<board> FROZEN_MANIFEST=<abs path to manifest.py>`,
and both build their **own** `mpy-cross` from the same source tree — so the frozen
bytecode's ABI matches the firmware **by construction**. That's a genuine
advantage over `--mpy`, whose whole `_check_mpy_abi` dance exists because the
host's `mpy-cross` and the board's firmware are independently versioned. Freezing
has no such mismatch to guard against.

## Manifest generation (the pure, testable core)

Every `freeze:` entry is a path *relative to `src/`* and becomes one `freeze()`
call. Directory → freeze the whole package; file → freeze that one module.
MicroPython's manifest `freeze(base, script)` takes a base dir and a script (or
subdir, recursed) relative to it, so with `<SRC>` = the repo's `src/`:

```python
# tools/freeze/manifest.py  (sketch — pure string generation, unit-testable)

def render_manifest(src_root, freeze_entries):
    """Return manifest.py text freezing each entry (relative to src_root).

    A directory entry freezes the whole package; a file entry freezes that one
    module. Entries are emitted as `freeze("<src_root>", "<entry>")` — the base
    is pinned to the deployed source tree so the frozen modules are byte-for-byte
    what a non-frozen board would import from the filesystem.
    """
    lines = [
        "# GENERATED by tools/freeze — do not edit.",
        "# Regenerate: ./freeze.py --config <env>",
        "",
    ]
    for entry in freeze_entries:
        lines.append('freeze({!r}, {!r})'.format(src_root, entry))
    return "\n".join(lines) + "\n"
```

`freeze("<src>", "microdot")`, `freeze("<src>", "lib/yaml.py")`,
`freeze("<src>", "lib/crypto")` … — the draft list drops straight in. No mapping
table, no per-entry special-casing; the config *is* the manifest.

One wrinkle worth a guard: **utemplate**. Its `.html` views are compiled to
`<name>_html.py` caches *on-device*, and `stage.py` deliberately strips
`templates/*.py` for exactly that reason. Freezing `utemplate` (the engine) is
fine; do **not** try to freeze `templates/` (the caches) — same reasoning as
`stage._MPY_SKIP_DIRS`. The manifest builder should refuse a `templates/` entry
loudly rather than bake stale caches into flash.

## The load-bearing integration: staging must drop frozen paths

This is the part that makes freezing correct or silently broken, and it's the
same shadowing hazard `--mpy` already solves (`cli._remove_shadowing_sources`).

MicroPython searches `sys.path` with the **filesystem before `.frozen`** — so a
`lib/yaml.py` (or `.mpy`) left on the device **shadows the frozen copy**, and the
board runs the filesystem version while the frozen one is dead weight in flash. A
board flashed with `OUTHOUSE_…` firmware must therefore be deployed with the
frozen paths **removed from the tree**:

```python
# tools/freeze/paths.py (shared by freeze + deploy)

def frozen_paths(config):
    """The src-relative paths this board's firmware has frozen, or ()."""
    fz = config.get("freezer") or {}
    return tuple(fz.get("freeze", ()))
```

```python
# tools/deploy/stage.py — new sibling to keep_only_config
def drop_frozen(root, frozen):
    """Remove staged files/dirs that the board's firmware already carries frozen.

    A filesystem module shadows its frozen twin (sys.path: FS before .frozen), so
    shipping it would silently run un-frozen source and waste the flash we froze
    into. Mirror of the --mpy shadowing removal, but decided from config, not from
    walking the device.
    """
```

`deploy.py` reads `freezer.freeze` from the config it's already resolved and calls
`drop_frozen` in the same place it calls `keep_only_config`. **No new flag** — a
board whose config declares `freezer:` is a board running frozen firmware, so the
deploy tailors itself automatically. (A board with the `freezer:` block but stock
firmware flashed would then be *missing* those modules — see drift.)

## The footgun: drift between frozen firmware and edited source

Freezing pins those modules to whatever was compiled into the firmware. Edit
`lib/crypto/keystore.py` afterwards and `deploy.py` will (correctly, per above)
**drop it from staging** — so the board keeps running the *old* frozen code and
the edit vanishes with no error. This is the freeze equivalent of "forgot to
reflash," and it will bite.

Two tiers:

- **MVP — declare the contract.** Frozen == pinned; changing a frozen module
  means rebuild + reflash. Print it every deploy that drops frozen paths
  (`"lib/crypto is frozen into firmware; run ./freeze.py to pick up changes"`),
  and keep the `OUTHOUSE_` filename prefix so a running board's firmware name is a
  visible flag.
- **Robust — drift detection.** At build time, record a hash of each frozen file
  into a manifest ledger next to `out:` (e.g. `keys/`-style
  `micropython/1.28/OUTHOUSE_….frozen.json` = `{path: sha}`). `deploy.py` rehashes
  the current `src/` frozen paths and **warns loudly** if any differ from what the
  firmware froze. This is the same per-file-hash machinery that would also let
  `--mpy` skip unchanged modules; worth sharing.

## ABI / fleet note

Both MicroPython 1.27 (Pico 2) and 1.28 (ESP32) emit mpy **v6.3** today, but that
fact is irrelevant to freezing (unlike `--mpy`): the firmware freezes with the
`mpy-cross` it builds from its own tree, so there is nothing to mismatch. The one
real constraint is the obvious one — **the firmware you flash and the source you
deploy must be the same MicroPython minor** — which the `micropython_ref` in the
config already pins.

## CLI surface (click, mirrors deploy.py)

```
freeze [OPTIONS]
      --config NAME     Board env whose freezer: block drives the build (else
                        auto-detect from a connected board, like deploy)
      --manifest-only   Generate + print manifest.py and the resolved build
                        command; build nothing (the --dry-run analogue)
      --out PATH        Override the config's out: path
      --no-cache        Force a clean container build
```

Deliberately **not** a flasher: emit the `.bin` to `out:` and print the flash
command (`esptool.py … write_flash` / UF2 copy / Thonny). Flashing is a
one-liner the operator runs deliberately, and keeping it out means `freeze` never
needs the board attached — it's a pure host build.

## Module layout

```
freeze.py                 # repo-root entry point (like deploy.py)
tools/freeze/
  cli.py        # click orchestration: resolve config → render manifest → build
  config.py     # read the freezer: block (reuse tools/deploy/config idioms)
  manifest.py   # render_manifest() — pure, unit-tested
  paths.py      # frozen_paths() — shared with deploy staging
  build.py      # THIN shell around the Docker/make toolchain (the mpremote-analogue boundary)
```

`tools/freeze/` sits outside `src/` like `tools/deploy/`, so it never deploys.

## Edge cases

- **`templates/` in the freeze list** → refuse (on-device-regenerated caches; see
  above).
- **A frozen path also named in the deploy** → `drop_frozen` handles it; the two
  lists come from the same config key, so they can't disagree.
- **Board has `freezer:` but stock firmware flashed** → those modules are now
  *absent* on-device (dropped from staging) and import fails at boot. The drift
  ledger's presence check catches this: no ledger / firmware name mismatch ⇒
  refuse to drop, warn to flash `OUTHOUSE_` first.
- **Second board, same port/board, different freeze list** → each config carries
  its own `freezer:`; they build independent `out:` images. Fine, just more
  firmwares to track — a reason to keep the list identical across a fleet where
  possible.

## Test plan

- `manifest.render_manifest` and `paths.frozen_paths`: pure unit tests under
  `tests/tools/` (AAA comments kept, per repo convention) — the config-list →
  manifest-text mapping, the `templates/` refusal, empty/missing block.
- `stage.drop_frozen`: unit test the staging removal against a fixture tree
  (mirror the existing `keep_only_config` tests).
- `build.py`: kept thin and mocked; the real esp-idf/make boundary is exercised
  by hand once per firmware, then the artifact is reused.

## Incremental order

1. `manifest.render_manifest` + `paths.frozen_paths` + tests — pure logic, no
   toolchain. Verifiable immediately.
2. `stage.drop_frozen` + wire it into `deploy.py` beside `keep_only_config`, gated
   on the config carrying a `freezer:` block. **Ship this with the MVP drift
   contract (print + `OUTHOUSE_` prefix) — it's what makes a frozen board deploy
   correctly.**
3. `build.py` + `cli.py` + `freeze.py`: the Dockerised esp32 build producing
   `out:`. Manual verification on the d1mini (flash `OUTHOUSE_…`, deploy, confirm
   the frozen modules import and the FS shrank).
4. Drift ledger (hash frozen source at build, warn on deploy) — the robust tier,
   shareable with an `--mpy` skip-unchanged optimisation later.
5. rp2 builder (second container) if/when we want to freeze on the Pico 2.
```