# Building a ROM

From a spec to a board running your modules from flash. `examples/demo/` is
the worked example: a package (`greet/`) and a module (`where.py`) under
`src/`, and one spec per target.

| Spec | Port / board | MicroPython |
|---|---|---|
| `rp2-pico.yaml` | rp2 / RPI_PICO | v1.29.0 |
| `rp2-pico2w.yaml` | rp2 / RPI_PICO2_W (has its own `manifest.py`) | v1.28.0 |
| `esp32-s3.yaml` | esp32 / ESP32_GENERIC_S3 | v1.28.0 |
| `esp32-c5.yaml` | esp32 / ESP32_GENERIC_C5 | v1.28.0 |
| `esp32-p4.yaml` | esp32 / ESP32_GENERIC_P4, variant `PRE_REV3` (silicon before rev 3) | v1.29.0 |
| `esp32-fork.yaml` | esp32 / ESP32_GENERIC, variant `MPEXEC`, from a fork (`micropython_repo:`) | v1.29.0-outhouse.1 |
| `rp2-wiznet-toe.yaml` | rp2 / W6100_EVB_PICO2, variant `TOE` (TCP/IP on the WIZnet chip, no lwIP), from a fork | v1.29.0-outhouse.1 |

The versions differ on purpose, so a release is checked on more than one.
Which have run on a board, and what was checked:
[todos/hardware-verification.md](todos/hardware-verification.md).

A compile-time setting, such as lwIP or the WIZnet chip's own TCP/IP stack
(TOE), is chosen with a board variant. On rp2, the port includes
`mpconfigvariant_<VARIANT>.cmake` after the board's `mpconfigboard.cmake`, so
the variant can override what the board sets (esp32 boards test
`MICROPY_BOARD_VARIANT` in their own `mpconfigboard.cmake` instead). A `-D` on
the command line can't do this, because the board's plain `set()` hides it.
`rp2-wiznet-toe.yaml` is built this way, and its image passed on a
W6100-EVB-Pico2, sockets included (2026-12-08).

The two fork specs build the same tag, `v1.29.0-outhouse.1`: a release of
the fork's `develop-1.29`, which is `v1.29.0` with every fix the fork carries
merged in (mpexec's rp2 and esp32 changes, WIZnet's boards and the TOE socket
fix). A fork with one branch per fix can still give a spec one ref to build. If the board has no variant
for the setting you want, add one on a branch of a fork and build that branch
(`micropython_repo:`).

## 1. Install

You need podman or docker, and git (for the cache).

```shell
pip install mpfreezer mpremote        # mpremote for step 5; or, working on mpfreezer itself:
pip install -r requirements.txt && pip install -e .
```

## 2. Check the spec

```shell
mpfreezer build examples/demo/rp2-pico.yaml --manifest-only
```

This prints the generated `manifest.py`, the `_frozen` marker, `build.sh`, the
container command and the flash command, and builds nothing. It fetches
nothing either, except the esp-idf lookup for an esp32 ref that isn't cached
yet. Check:

- the `freeze(...)` lines are what you meant, and come after the stock
  `include(...)`;
- `MODULES` lists your entries;
- the image is the one you expect (for esp32, it says which lockfile chose it).

## 3. Build

```shell
mpfreezer build examples/demo/rp2-pico.yaml
```

The image lands at the spec's `out:` (here `examples/demo/firmware/`, ignored
by git). MicroPython comes from one of three places:

- **The cache** (default). A bare clone and a worktree per commit under
  `~/.cache/mpfreezer` (`$MPFREEZER_CACHE` or `$XDG_CACHE_HOME` to move it).
  The first build of a commit fetches it, checks it out and fetches the port's
  submodules; later builds of that commit reuse the tree and its build dir,
  so they're incremental. A ref is resolved to its commit on every build, so a
  branch picks up new commits; offline, the commit fetched last time is used,
  with a warning.
- **`--no-cache`**: clone inside the container and throw it away. Slower, but
  nothing from an earlier build can leak in. Use it for a release image.
- **`--micropython DIR`**: build your own checkout as it is, in place.

The first two fetch from MicroPython's repo unless the spec names another
(`micropython_repo:`, or `--repo`): a fork's URL, or a local clone's path.

The build ends by printing the REPL banner found in the image and its length.
On an esp32 or esp32s2 it warns above 130 bytes, which can hang mpremote
through a CP2102 bridge (README, "The REPL banner").

`mpfreezer cache list` shows the worktrees and the refs built from them;
`mpfreezer cache prune --older-than 30` (or `--all`) removes them. A worktree
with an esp32 build dir is several hundred MB.

Ctrl-C stops the build and removes its container.

## 4. Flash

The build prints the command.

- **rp2**: hold BOOTSEL while plugging the board in, then copy the `.uf2` to
  the drive that appears.
- **esp32**: `esptool --chip <mcu> --port <port> write-flash -z <offset> <bin>`.
  The offset depends on the chip: 0x1000 for esp32 and esp32s2, 0x2000 for
  esp32c5 and esp32p4, 0x0 for the rest (s3, c3, c6, ...). mpfreezer reads
  both from the board's `board.json` (`mcu`, `deploy_options.flash_offset`)
  and fills them in. A board on native USB (S3, C3, C5, C6) shows up as
  `/dev/ttyACM0`, not the `/dev/ttyUSB0` in the hint. Erase first (`esptool
  erase-flash`) when moving from a different firmware, so the first boot makes
  a fresh filesystem.

## 5. Check it on the board

In a REPL (`mpremote`, say):

```python
import os; os.listdir('/')          # a filesystem: the stock manifest was included
import _frozen; _frozen.MODULES     # ['greet', 'where.py']
import greet; greet.hello()         # 'hello, world (from flash)'
import where; where.FILE            # 'where.py' when frozen; '/where.py' if from the filesystem
```

If a module is also on the filesystem, the filesystem copy wins (the
importer searches it first), so delete it before checking.

For a port's first pass, record the board, ref, image and build mode in
`docs/todos/hardware-verification.md`.
