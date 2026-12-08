# mpfreezer
## Build MicroPython firmware with your modules frozen in

Freezing your modules into a MicroPython firmware image moves them from the
filesystem into flash. They import without being compiled on the board, which
saves the RAM the compiler needs and takes them out of the filesystem. Doing it
by hand means a toolchain per port, a manifest file, and getting the port's
own frozen modules back in.

mpfreezer does that in a container. You give it a build spec (MicroPython ref,
port, board), a root directory, the paths under that root to freeze, and an
output path. It generates the manifest, runs the build, and copies the
firmware out. The host needs a container runtime (podman or docker) and git;
the toolchains stay in the container.

It belongs to the Outhouse Framework, a rapid development framework for a
private network of things, and was split out of it. We built it for our own
needs. Feel free to use it, but we might not post any more updates unless we
need them for The Outhouse. There's also some special sauce in here for
our own "mpexec" lib, but we don't imagine it will cause problems in general
usage.

**Not affiliated with the MicroPython project.**

```shell
pip install mpfreezer

mpfreezer build freeze.yaml                    # everything from the file
mpfreezer build freeze.yaml --ref v1.28.1      # the file, with one key overridden
mpfreezer build --port esp32 --board ESP32_GENERIC --ref v1.28.0 \
    --root ./tree --freeze lib --freeze microdot --out fw.bin   # no file at all
mpfreezer build freeze.yaml --manifest-only    # print what it would run; build nothing
mpfreezer build freeze.yaml --no-cache         # clone MicroPython in the container instead
mpfreezer build freeze.yaml --repo https://github.com/example/micropython  # a fork
mpfreezer cache list                           # the cached MicroPython checkouts
```

[docs/building.md](docs/building.md) walks through a build from spec to a
checked board, with `examples/demo/` as the example.

## The spec

A root-level `freezer:` block in any YAML file. mpfreezer reads only that
block and ignores the rest of the file, so a project can keep the build spec
inside a config file that holds other things.

```yaml
freezer:
  micropython_ref: v1.28.0     # git tag/branch of MicroPython to build
  micropython_repo: https://github.com/example/micropython  # optional: a fork
  port: esp32                  # ports/<port>
  board: ESP32_GENERIC         # BOARD=<board>
  variant: SPIRAM              # optional: BOARD_VARIANT=<variant>
  image: docker.io/espressif/idf:v5.5.1  # optional: detected from the ref if absent
  root: .                      # optional: base the freeze: paths are relative to
  out: firmware/ESP32_GENERIC-v1.28.0-frozen.bin
  freeze:
    - microdot                 # a directory freezes the whole package
    - lib
    - config_defaults.py       # a file freezes one module
```

- **Required:** `micropython_ref`, `port`, `board`, `out` and `freeze`.
  They're checked before anything is built, so a half-written spec fails in a
  second rather than ten minutes into make. An unknown key is an error too, so
  a typo isn't ignored.
- **`freeze: []` freezes nothing of yours:** the stock image plus the
  `_frozen` marker, with `MODULES = []`. That's for firmware you build to
  hand on, such as a fork's release images, where whoever deploys an app adds
  their own modules. Leaving `freeze:` out is still an error.
- **Flags override the file** key by key: `--ref`, `--repo`, `--port`,
  `--board`, `--variant`, `--image`, `--root`, `--out`. `--freeze` (repeatable)
  **replaces** the file's list rather than adding to it.
- **Relative paths:** in the file they're relative to the YAML file's
  directory, on the command line to the current directory. So `mpfreezer build
  path/to/x.yaml` means the same thing wherever you run it from. `root:`
  defaults to the YAML file's directory (or the current one with no file).
  `micropython_repo:` follows the same rule when it's a path rather than a
  URL.
- **`freeze:` entries stay inside the root:** no absolute paths and no `..`.
  A `templates/` entry is refused, because utemplate's compiled caches are
  regenerated on the board and a frozen copy would shadow them.
- The block is parsed with [mpyaml](https://pypi.org/project/mpyaml/), so
  `micropython_ref: 1.28` stays the string `"1.28"` rather than becoming a
  float.

## Ports

| Port | Image | Artifact |
|---|---|---|
| esp32 | `docker.io/espressif/idf:<v>`, `<v>` read from MicroPython at the ref | `firmware.bin` |
| rp2 | `docker.io/micropython/build-micropython-arm:trixie` (RP2350 `RISCV` variant: `micropython/build-micropython-rp2350riscv:latest`) | `firmware.uf2` |

A port not in the table is refused.

- **The esp-idf version is detected.** mpfreezer reads the version MicroPython
  pins at the requested ref (`ports/esp32/lockfiles/dependencies.lock.<mcu>`,
  else `IDF_NEWEST_VER` in its esp32 CI workflow), fetched from GitHub. The
  two must match: MicroPython v1.28.0's esp32 port needs esp-idf 5.3–5.5.1.
  An explicit `image:` skips the lookup. A ref with neither file fails and
  asks for `image:`.
- **The stock frozen modules stay.** The generated manifest `include()`s the
  board's own `manifest.py` if it has one, else the port's. On esp32 that
  brings `_boot.py` and `inisetup.py`, which mount the filesystem; without
  them the board has no filesystem.
- **Bytecode always fits the firmware.** The build compiles `mpy-cross` from
  the same tree, so there is no ABI to check.
- **esp32 builds upgrade idf-component-manager** (to `>=2.5,<3`) in the
  container first: the idf images' 2.4.x can't resolve the P4's `esp_hosted`.
  If that fails (offline, say), the build carries on with the image's.
- **The flash command fits the chip.** For esp32 the printed `esptool`
  command takes the chip and the offset from the board's `board.json` (its
  `mcu` and `deploy_options.flash_offset`: 0x1000 for esp32 and esp32s2,
  0x2000 for esp32c5 and esp32p4, 0x0 for the rest).
- **Tested on hardware:** rp2 (a Pico, v1.29.0) and esp32 (a C5, v1.28.0;
  a pre-rev3 P4, v1.29.0), built from the cache; esp32 also on a D1 mini
  (v1.28.0, `--no-cache`).

## The `_frozen` marker

Every image mpfreezer builds also freezes a `_frozen` module:

```python
MODULES = [
    'microdot',
    'lib',
]
```

`import _frozen` failing means the board runs stock firmware; succeeding
tells a deploy tool exactly what is in flash (`MODULES = []` for a
`freeze: []` build, which froze nothing of its own), so it can skip copying those
modules to the filesystem. (A filesystem copy would shadow the frozen one: the
importer searches the filesystem first.) This is mpfreezer's one contract with
other tools, and it is versioned with mpfreezer.

## Where MicroPython comes from

By default, from a cache on the host: one bare clone and a `git worktree`
per commit, under `$MPFREEZER_CACHE`, else `$XDG_CACHE_HOME/mpfreezer`, else
`~/.cache/mpfreezer`. Each build fetches the ref (depth 1) and resolves it to
a commit, so a branch moves on and a tag stays put; offline, the commit
fetched last time is used, with a warning. A branch or commit is fetched back
to the nearest release tag (`v1.2.3...`, its repo's or upstream's), so its
banner reads `v1.29.0-7.g<hash>`, not a bare commit. The worktree is mounted read-write
into the container at its own path, and the build leaves its submodules and
build dir there, so the next build of that commit is incremental. Builds of
the same commit queue behind a lock. `mpfreezer cache list` shows the
worktrees; `mpfreezer cache prune --older-than DAYS` (or `--all`) removes
them.

- `--no-cache` clones MicroPython at the ref inside the container and throws
  it away: the clean-room build, slower and online every time.
- `--micropython DIR` builds your own checkout as it is, in place (an ordinary
  clone, not a worktree). `micropython_ref` is still required but only names
  things.

**From a fork.** `micropython_repo:` (or `--repo`) names another repo to fetch
the ref from: a git URL, or the path of a local clone (to build a branch you
haven't pushed; what's committed is built, not your working tree). The default
is MicroPython's own. A commit that's in both repos is one worktree. Tags of
the same name in two repos share `refs/tags/` (MicroPython names its build
from there), so the last fetch wins and mpfreezer warns when it moves one.
An SSH URL (`git@github.com:example/micropython.git`) works too: git on your
machine fetches it, with your keys. `--no-cache` clones the fork in the
container, which can't see a path and has no SSH keys, so it needs an https
(or other keyless) URL.

**Clean trees.** Before each build, mpfreezer puts the cache worktree's
tracked files back as committed (`git reset --hard`; build dirs, submodules
and `managed_components/` stay), so MicroPython's version isn't `-dirty`.
Never your own checkout's.

The esp-idf image is chosen from the checkout being built, so it matches the
tree exactly. Only `--no-cache`, and `--manifest-only` before a ref has been
fetched, read those files from GitHub, from the fork's GitHub repo if it is
one. A fork elsewhere needs `image:` there, or one cached build first.

## The REPL banner

After a build, mpfreezer finds the banner in the image and prints it, with
its length to the `>>> ` prompt and the half that `os.uname().machine`
reports:

```
Banner (109 bytes to the prompt): MicroPython v1.29.0 on 2026-12-04; Generic ESP32 module with ESP32
os.uname().machine: Generic ESP32 module with ESP32
```

On an esp32 or esp32s2 (boards with a USB-serial bridge such as a CP2102),
more than 130 bytes can hang mpremote: the bridge replays what arrived while
the port was closed, and mpremote closes it right before the banner comes.
mpfreezer warns there. A longer tag (a fork's, a commit hash, `-dirty`) is
the usual cause; the board and MCU names are the board's and variant's
business. Native USB boards only get the length.

## Container runtime

podman first, then docker. Pick one with `--runtime` or `$MPFREEZER_RUNTIME`.
Every build so far has been under rootless podman; docker gets the same flags
but isn't tested, and we don't plan to test it. Reports and fixes welcome.
The root and the generated files are mounted read-only and the output
directory read-write. SELinux label separation is turned off for the build
container (`--security-opt label=disable`): on an enforcing host the container
can't read the mounts otherwise, and the alternative (`:z`) would relabel your
directories permanently. The container runs with `--init`, and Ctrl-C removes
it rather than leaving it to finish on its own. Under docker, a build that
writes into the cache runs as your uid (`--user`, `HOME=/tmp`) so the cache
stays yours. Flashing is up to you; the build prints the command (`esptool`
or copying the `.uf2`).

## From Python

```python
from mpfreezer import build_firmware

build_firmware("freeze.yaml", {"root": "/path/to/tree", "out": "/path/to/fw.bin"})
```

The second argument holds the same overrides as the flags, keyed by spec name
(`micropython_ref`, `micropython_repo`, `port`, `board`, `variant`, `image`,
`root`, `out`, `freeze`). `manifest_only=`, `runtime=`, `no_cache=` and `micropython=` match
the other flags. Errors are raised as `click.ClickException`.

## Thanks

Thanks to Matt Trentini's [mpbuild](https://github.com/mattytrentini/mpbuild)
(MIT) for the pointers, and for the regex that resolves the esp-idf version.

## Licence

MIT. See `LICENSE`.
