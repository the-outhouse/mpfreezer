# Firmware freeze tool

> **Moved here 2026-12-03** from the Outhouse Framework's
> `docs/todos/freeze-tool.md`, with its history. It was written there, so its
> paths are that repo's: `tools/freeze/` is now `src/mpfreezer/`, `./freeze.py`
> is the Outhouse wrapper, and the sections on staging, the drift guard and
> `tools/deploy/` describe the Outhouse side (how a deploy tool uses the
> `_frozen` marker), not this package. `$FREEZE_RUNTIME` is now
> `$MPFREEZER_RUNTIME`, and the command is `mpfreezer build`. See
> `docs/notes/origin.md`.

**Status:** built end-to-end (2026-07-26); esp32 and rp2 generated since 2026-12-03 (rp2 never built) — `freeze.py` + `tools/freeze/`
(`manifest`, `config`, `paths`, `build`, `cli`) build a firmware freezing a board's
`freezer:` modules **plus the `_frozen` presence marker**, and the deploy side
(`stage.drop_frozen`, `remote.read_frozen_manifest`, `cli._apply_frozen`) strips
them from staging behind that marker probe. All pure logic is under `tests/tools/`;
`--manifest-only` runs the whole tier without a toolchain. **Unverified on real
hardware:** the container build (`build.run`) and the flash offset haven't been
run against a board yet. The content-drift ledger is not built.
**Area:** `freeze.py` + `tools/freeze/`; reads `src/configs/<env>.yaml`'s `freezer:` block; `tools/deploy/{stage,remote,cli}.py`
**Prereq for a real build:** a container runtime (podman or docker) + the build image. `image:` is **optional** since 2026-12-03: `ports.resolve_image` reads the esp-idf version MicroPython pins at `micropython_ref` (the board MCU's lockfile, else CI's `IDF_NEWEST_VER`), because the two must be compatible — MicroPython v1.28.0's esp32 port needs esp-idf 5.3–5.5.1 and errors out on 5.2.x. Set `image:` to override. Give a **fully-qualified** name (e.g. `docker.io/espressif/idf:v5.5.1`) so it resolves without relying on the host's unqualified-search registry config — under podman a bare `espressif/idf:...` only resolves if you've set up unqualified-search registries yourself, which this tool doesn't assume. Content-drift ledger wants the same per-file hashing `--mpy` would benefit from.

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
  image: docker.io/espressif/idf:v5.5.1  # esp-idf image; must suit micropython_ref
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
- `image` is the fully-qualified container image the build runs in, pinned here
  alongside `micropython_ref` because the two must be compatible (v1.28.0 needs
  esp-idf 5.3–5.5.1). Qualifying it (registry host included) sidesteps podman's
  unqualified-search requirement.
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

## The load-bearing integration: staging must drop frozen paths  *(shipped)*

This is the part that makes freezing correct or silently broken, and it's the
same shadowing hazard `--mpy` already solves (`cli._remove_shadowing_sources`).

MicroPython searches `sys.path` with the **filesystem before `.frozen`** — so a
`lib/yaml.py` (or `.mpy`) left on the device **shadows the frozen copy**, and the
board runs the filesystem version while the frozen one is dead weight in flash. A
board flashed with `OUTHOUSE_…` firmware must therefore be deployed with the
frozen paths **removed from the tree** — `stage.drop_frozen` (sibling to
`keep_only_config`) does exactly that, reading the src-relative list from
`frozen.paths.frozen_paths(config)`.

But dropping must never outrun the firmware. Strip `lib/yaml.py` from a board that
*isn't* actually running frozen firmware and it can no longer import it — a bricked
boot, not a wasted flash byte. So the drop is gated on a **positive, fail-safe
firmware-presence probe**, not on the config alone.

### The `_frozen` marker (the presence signal)

The check is positive: a board is treated as frozen **only when it says so**,
never inferred from the config. The freeze build bakes in a generated **`_frozen`
marker module** — a frozen-only `MODULES = [...]` listing exactly what it froze.
`remote.read_frozen_manifest()` imports it:

- import succeeds → the board is on `OUTHOUSE_` firmware; the list says what's in flash.
- `ImportError` → stock firmware → `None` → **drop nothing**, ship the modules as source.

`cli._apply_frozen` ties it together (it runs beside `keep_only_config`, so there
is **no new flag** — a `freezer:` block is the whole trigger):

1. `declared = frozen_paths(config)`; empty ⇒ ordinary board, the probe never runs.
2. `on_board = remote.read_frozen_manifest()`; `None` (stock) or a probe error ⇒
   ship as source, print how to flash `OUTHOUSE_`.
3. `to_drop, drift = resolve_frozen_drop(declared, on_board)` — strip only paths the
   firmware *actually* froze; keep the rest as source.

Every failure mode (stock board, drifted firmware, unreachable probe) resolves
toward **keeping the source** — a redundant copy, never a missing import.

This is why the `freezer:` block already in `configs/d1mini.yaml` is safe today
with no `OUTHOUSE_` firmware built yet: the probe returns `None`, so the deploy
ships `microdot`/`lib/*` as source exactly as before.

## The footgun: drift between frozen firmware and edited source

Freezing pins those modules to whatever was compiled into the firmware. Edit
`lib/crypto/keystore.py` afterwards and `deploy.py` will (correctly, per above)
**drop it from staging** — so the board keeps running the *old* frozen code and
the edit vanishes with no error. This is the freeze equivalent of "forgot to
reflash," and it will bite.

Three tiers, the first two shipped:

- **Membership drift (shipped).** `resolve_frozen_drop` already splits `declared`
  against the board's live `_frozen` manifest: a path the config freezes but the
  *firmware* didn't (someone edited the freeze list without reflashing) lands in
  the `drift` bucket, and `_apply_frozen` **warns and ships it as source** rather
  than dropping it. So adding/removing an entry can't strand a board — worst case
  is a redundant source copy until the next reflash.
- **The contract, made visible (shipped).** Frozen == pinned; changing a frozen
  module's *contents* still means rebuild + reflash. The `OUTHOUSE_` filename
  prefix keeps a running board's firmware name a visible flag, and the stock-board
  path prints how to flash it.
- **Content drift (not built).** Membership drift can't catch an *edited* frozen
  file whose path still matches — `lib/crypto/keystore.py` changed but still
  frozen-by-name reports no drift. Record a hash of each frozen file at build time
  into a ledger next to `out:` (`micropython/1.28/OUTHOUSE_….frozen.json` =
  `{path: sha}`); `deploy.py` rehashes the current `src/` frozen paths and warns
  when any differ. Same per-file-hash machinery that would let `--mpy` skip
  unchanged modules; worth sharing.

## ABI / fleet note

Both MicroPython 1.27 (Pico 2) and 1.28 (ESP32) emit mpy **v6.3** today, but that
fact is irrelevant to freezing (unlike `--mpy`): the firmware freezes with the
`mpy-cross` it builds from its own tree, so there is nothing to mismatch. The one
real constraint is the obvious one — **the firmware you flash and the source you
deploy must be the same MicroPython minor** — which the `micropython_ref` in the
config already pins.

## CLI surface (click, mirrors deploy.py)

```
./freeze.py [OPTIONS]                  # the board-aware wrapper
      --config NAME     Board env whose freezer: block drives the build (else
                        auto-detect from a connected board, like deploy)
      --manifest-only   Generate + print the manifest, the _frozen marker, the
                        build script, and the docker command; build nothing
      --out PATH        Override the config's out: path
  -d, --device PATH     Serial port for --config auto-detect (else mpremote picks)
      --runtime NAME    Container runtime (podman/docker); default $FREEZE_RUNTIME
                        then whichever is on PATH (podman preferred)

python -m tools.freeze.cli [CONFIG_FILE] [OPTIONS]   # the generic builder underneath
      --ref / --port / --board / --variant / --image   override the coordinates
      --root DIR        Base for the freeze entries (default: the YAML's directory,
                        or the current one with no file)
      --out PATH        Where the image goes
      --freeze PATH     Repeatable; replaces the file's freeze: list
      --manifest-only / --runtime NAME   as above
```

The spec is a root-level `freezer:` block in any YAML file, the flags, or both,
flags winning key by key (`tools/freeze/config.py`: `load` → `resolve` →
`build_spec`). Only the `freezer:` section is parsed, with mpyaml, so the rest
of the file can be anything. Paths in the file are relative to the file; flags
are relative to the current directory. `build_spec` rejects unknown keys, so a
typo like `micropyton_ref:` fails instead of being ignored.

The wrapper resolves the env, then calls `tools.freeze.cli.build_firmware` with
`root=src/` and `out:` resolved against the repo root. The builder itself knows
no envs, boards or deploy (docs/migration/mpfreezer.md step 1); `FrozenTest.NoCycleTest`
guards that.

Deliberately **not** a flasher: emit the `.bin` to `out:` and print the flash
command (`build.flash_hint`: `esptool.py … write_flash` for esp32, a BOOTSEL copy
for rp2). Flashing is a one-liner the operator runs deliberately, and keeping it
out means `freeze` never needs the board attached — it's a pure host build.

**The container build.** `build.py` is the thin toolchain boundary (like
`deploy/remote.py`): it assembles a generated `build.sh` + a `<runtime> run` argv
and shells out. The runtime is **podman or docker** — drop-in for the
`run`/`-v`/`--rm` subset used here — resolved by `build.container_runtime`
(`--runtime` > `$FREEZE_RUNTIME` > first on PATH, podman first). Everything that
decides *what* runs — the container mount points the manifest freezes from
(`/project/src`, `/project/gen`), the clone-ref/board/FROZEN_MANIFEST script, the
artifact path, the flash hint — is pure and unit-tested; only `build.run` (the
actual `run`) is untestable. The build is hermetic: it clones MicroPython at
`micropython_ref` and builds mpy-cross + the port inside the container, so the
frozen bytecode's ABI matches by construction. Two caveats it prints rather than
trusts blindly: the esp32 flash **offset** (`-z 0x1000`, "confirm for your board"),
and — on an **SELinux-enforcing** host — rootless podman bind mounts may need a
`:z`/`:Z` relabel suffix on the `-v` mounts if the build can't read `/project/src`.

## Module layout

All shipped (esp32):

```
freeze.py                 # repo-root, board-aware wrapper: env resolution, src/ root, repo-relative out:
tools/freeze/             # the generic builder (future mpfreezer); imports nothing from deploy/frozen
  cli.py        # click orchestration: YAML file → gen manifest+marker+script → build
  config.py     # section_text() + load() (mpyaml) → resolve() (overrides, paths) → build_spec()
  manifest.py   # render_manifest() + marker_source() + validate_entries() — pure
  ports.py      # port table, board-or-port base manifest, image resolution (fetch_from_github is its boundary)
  build.py      # THIN shell: pure command/script/argv assembly + run() boundary
tools/frozen/             # deploy's side; imports nothing from freeze
  config.py     # load() — reads the board config for the declared freeze: list
  paths.py      # frozen_paths() + resolve_frozen_drop() — deploy staging's drop decision
```

`tools/freeze/` sits outside `src/` like `tools/deploy/`, so it never deploys. The
deploy side is wired via `stage.drop_frozen` + `remote.read_frozen_manifest` +
`cli._apply_frozen`. The build emits the frozen-only `_frozen` marker module
(`manifest.marker_source`, frozen from the `/project/gen` mount) that the presence
probe reads — without it `read_frozen_manifest` would report every built board as
stock and never drop.

## Edge cases

- **`templates/` in the freeze list** → `manifest.validate_entries` refuses it
  (on-device-regenerated caches).
- **A frozen path also named in the deploy** → `drop_frozen` handles it; the two
  lists come from the same config key, so they can't disagree.
- **Board has `freezer:` but stock firmware flashed** → the `_frozen` marker is
  absent, `read_frozen_manifest()` returns `None`, and `_apply_frozen` drops
  nothing — the modules ship as source and import fine, with a printed nudge to
  flash `OUTHOUSE_`. No broken boot. (This is the d1mini's current state.)
- **Second board, same port/board, different freeze list** → each config carries
  its own `freezer:`; they build independent `out:` images. Fine, just more
  firmwares to track — a reason to keep the list identical across a fleet where
  possible.

## Test plan

- `manifest.render_manifest` + `validate_entries`, `paths.frozen_paths` +
  `resolve_frozen_drop`, `stage.drop_frozen`, and `cli._apply_frozen` all have
  unit tests under `tests/tools/` (AAA comments kept) — `tests/tools/ManifestTest.py`,
  `FreezeConfigTest.py`, `StageTest.DropFrozenTest`, `CliTest.ApplyFrozenTest` (the
  last uses a scripted `_FakeFrozenRemote`, mirroring the existing fakes).
- `remote.read_frozen_manifest`: the untestable mpremote boundary, kept thin;
  exercised by hand once an `OUTHOUSE_` build exists.
- `build.py`: its command/script/argv/artifact assembly is unit-tested
  (`BuildTest.py`); only `build.run` (the `docker run`) is a boundary. `cli.py` is
  exercised end-to-end via `./freeze.py --config d1mini --manifest-only` (no Docker).

## Incremental order

1. ~~`manifest.render_manifest` + `paths.frozen_paths` + tests — pure logic, no
   toolchain.~~ **(done)**
2. ~~`stage.drop_frozen` + `remote.read_frozen_manifest` + `cli._apply_frozen`,
   wired beside `keep_only_config`, gated on a `freezer:` block *and* the positive
   `_frozen`-marker firmware probe. Ships membership-drift detection + the
   `OUTHOUSE_` visible-flag contract.~~ **(done)**
3. ~~`build.py` + `cli.py` + `freeze.py`: the Dockerised esp32 build producing
   `out:`, freezing the `_frozen` marker so step 2's probe sees the board as
   frozen. Pure assembly tested; `--manifest-only` runs the tier without a
   toolchain.~~ **(done, esp32)** — still needs one **on-hardware pass**: run the
   real `docker run`, flash `OUTHOUSE_…` to the d1mini, deploy, and confirm the
   frozen modules import and the FS shrank (and pin the flash offset).
4. Content-drift ledger (hash frozen source at build, warn on deploy) — the robust
   tier, shareable with an `--mpy` skip-unchanged optimisation later.
5. rp2 builder (second container) if/when we want to freeze on the Pico 2.
```