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
firmware out. Nothing is installed on the host except a container runtime
(podman or docker).

It belongs to the Outhouse Framework, a rapid development framework for a
private network of things, and was split out of it. We built it for our own
needs. Feel free to use it, but we might not post any more updates unless we
need them for The Outhouse.

**Not affiliated with the MicroPython project.**

```shell
pip install mpfreezer

mpfreezer build freeze.yaml                    # everything from the file
mpfreezer build freeze.yaml --ref v1.28.1      # the file, with one key overridden
mpfreezer build --port esp32 --board ESP32_GENERIC --ref v1.28.0 \
    --root ./tree --freeze lib --freeze microdot --out fw.bin   # no file at all
mpfreezer build freeze.yaml --manifest-only    # print what it would run; build nothing
```

## The spec

A root-level `freezer:` block in any YAML file. mpfreezer reads only that
block and ignores the rest of the file, so a project can keep the build spec
inside a config file that holds other things.

```yaml
freezer:
  micropython_ref: v1.28.0     # git tag/branch of MicroPython to build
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

- **Required:** `micropython_ref`, `port`, `board`, `out`, and a non-empty
  `freeze`. They're checked before anything is built, so a half-written spec
  fails in a second rather than ten minutes into make. An unknown key is an
  error too, so a typo isn't ignored.
- **Flags override the file** key by key: `--ref`, `--port`, `--board`,
  `--variant`, `--image`, `--root`, `--out`. `--freeze` (repeatable)
  **replaces** the file's list rather than adding to it.
- **Relative paths:** in the file they're relative to the YAML file's
  directory, on the command line to the current directory. So `mpfreezer build
  path/to/x.yaml` means the same thing wherever you run it from. `root:`
  defaults to the YAML file's directory (or the current one with no file).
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
- **Tested on hardware:** esp32 (a D1 mini, v1.28.0). rp2 is generated but
  has not been built yet; treat it as untested until a release says otherwise.

## The `_frozen` marker

Every image mpfreezer builds also freezes a `_frozen` module:

```python
MODULES = [
    'microdot',
    'lib',
]
```

`import _frozen` failing means the board runs stock firmware; succeeding
tells a deploy tool exactly what is in flash, so it can skip copying those
modules to the filesystem. (A filesystem copy would shadow the frozen one: the
importer searches the filesystem first.) This is mpfreezer's one contract with
other tools, and it is versioned with mpfreezer.

## Container runtime

podman first, then docker. Pick one with `--runtime` or `$MPFREEZER_RUNTIME`.
The root and the generated files are mounted read-only and the output
directory read-write. SELinux label separation is turned off for the build
container (`--security-opt label=disable`): on an enforcing host the container
can't read the mounts otherwise, and the alternative (`:z`) would relabel your
directories permanently. The build clones MicroPython at the ref inside the
container, so it needs network access and no local checkout. Flashing is up to
you; the build prints the command (`esptool` or copying the `.uf2`).

## From Python

```python
from mpfreezer import build_firmware

build_firmware("freeze.yaml", {"root": "/path/to/tree", "out": "/path/to/fw.bin"})
```

The second argument holds the same overrides as the flags, keyed by spec name
(`micropython_ref`, `port`, `board`, `variant`, `image`, `root`, `out`,
`freeze`). Errors are raised as `click.ClickException`.

## Thanks

The per-port images and the esp-idf detection follow
[mpbuild](https://github.com/mattytrentini/mpbuild) (Matt Trentini, MIT).
mpfreezer differs in mounting its inputs rather than copying them into a
checkout, in supporting rootless podman, and in cloning the ref itself.

## Licence

MIT. See `LICENSE`.
