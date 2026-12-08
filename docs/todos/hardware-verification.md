# Hardware verification

**Status:** DONE (closed 2026-12-07). Both ports have **passed** on the host-side
cache, the default build path (`build-cache.md`): rp2 on a Pico (RPI_PICO),
esp32 on an ESP32-C5 and an ESP32-P4 (below). esp32 also passed on a D1 mini
with the in-container clone, now `--no-cache`.

The unit tests cover everything up to the container command. What they can't
show is that the image builds in the chosen container and that the result
boots. Each port needs, once per change to its row in `ports.py`:

1. `mpfreezer build` succeeds in the detected image.
2. The image flashes with the printed command.
3. The board boots with a filesystem (proves the base manifest was included).
4. `import _frozen; _frozen.MODULES` returns the `freeze:` list, and a frozen
   module imports with no filesystem copy present.

Record the board, ref and image here when a port passes. Publish as `0.x`
until esp32 has passed; rp2 must pass before 1.0. rp2 caveat: the ARM image's
contents are taken on mpbuild's word, and `make submodules` now passes
`BOARD=` because rp2's target configures CMake for the board.

How to run each step: `docs/building.md`, with `examples/demo/`.

## Built, not yet flashed

- **rp2**, 2026-12-04: RPI_PICO, MicroPython v1.29.0,
  `docker.io/micropython/build-micropython-arm:trixie`, rootless podman,
  in-container clone: 684 KB `.uf2` in 1m37s. The image's strings hold
  `greet/__init__.py`, `where.py`, `_frozen.py`, `_boot.py` and `_boot_fat.py`.
- **esp32**, 2026-12-04: ESP32_GENERIC_S3, v1.28.0, `espressif/idf:v5.5.1`
  (from `dependencies.lock.esp32s3`), in-container clone: 1.75 MB `.bin`, the
  same modules in its strings. It printed `--chip esp32 ... 0x1000`, wrong for
  an S3; the hint now reads the MCU (`esp32s3`, 0x0).
- **Cache path**, 2026-12-04: RPI_PICO2_W v1.28.0 and ESP32_GENERIC_S3
  v1.28.0 built from cached worktrees (`build-cache.md`); RPI_PICO v1.29.0
  and ESP32_GENERIC_C5 v1.28.0 did too, and passed (below). The S3 took
  2m24s cold. No S3 board to flash.

## Passed

- **The fork's develop branch, three boards**, 2026-12-08:
  the-outhouse/micropython `develop-1.29`, `v1.29.0` with its fix branches
  merged in (mpexec's rp2 atomic-section and E2 spinlock fixes, the mpexec
  mark on both ports, esp32's MPEXEC variant, WIZnet's boards, the TOE socket
  fix and the TOE variant). Built with `--repo ~/code/micropython --ref
  develop-1.29` from the cache, so the banners read the bare commit
  (`c117addbaa`: a branch build fetches no tags). Tagged `v1.29.0-outhouse.1`
  after, one commit on (`39425ff`, `.gitignore` only); the two fork specs build
  that tag (banners `v1.29.0-outhouse.1`, 124 bytes on the W6100, 128 on the D1
  mini), not reflashed.
  - **W6100-EVB-Pico2**, variant TOE (`rp2-wiznet-toe.yaml`): all six of
    mpexec's `toe-poll` cases passed, 10 serial connections on two chip
    sockets, as on `v1.29.0-wiznet-mpexec.3` below.
  - **Pico** (RPI_PICO, `rp2-pico.yaml`): BOOTSEL copy, filesystem kept,
    `_frozen.MODULES` matched, frozen modules from flash. mpexec's
    `atomic-spin`, core 1 busy: 839 polls/s on the atomic pollable (stock
    v1.29.0 on the same board: 21,798), core 1's loop 6.50 → 6.56 s (stock:
    6.50 → 8.22 s).
  - **D1 mini** (ESP32_GENERIC, variant MPEXEC, `esp32-fork.yaml`):
    `write-flash -z 0x1000` with no erase, filesystem kept, `_frozen.MODULES`
    matched. 0 hangs in 40 rounds of `repl-hang` (120-byte banner);
    `probe-caps` gave `firmware='mpexec'`, `gil=False`, `pinned=True`,
    threading `parallel`.

- **rp2 from a fork, TOE variant**, 2026-12-08: a WIZnet W6100-EVB-Pico2
  (W6100_EVB_PICO2, RP2350), the-outhouse/micropython at
  v1.29.0-wiznet-mpexec.3 (4ac4576), variant TOE (`mpconfigvariant_TOE.cmake`
  sets `MICROPY_PY_LWIP 0`), `docker.io/micropython/build-micropython-arm:trixie`,
  rootless podman, from the cache (`examples/demo/rp2-wiznet-toe.yaml`). Copied
  the `.uf2` in BOOTSEL mode. The banner said `v1.29.0-wiznet.mpexec.3` (129
  bytes); mpexec's sync wrote to the filesystem; `_frozen.MODULES` was
  `['greet', 'where.py']`, and both imported from flash with no copy on it.
  No `network.ipconfig` and no lwIP in the ELF (TOE builds bring the network up
  with `ifconfig`, which got a DHCP address). All six of mpexec's `toe-poll`
  cases passed (held, byeclose, peerclose, silent, four, serial: 4 clients at
  once, 10 connections in a row on two chip sockets), as in its README. The
  other eight WIZnet boards' TOE variants built, not flashed.

- **esp32 from a fork**, 2026-12-07: a D1 mini (ESP32_GENERIC, CP2102),
  the-outhouse/micropython at v1.29.0-mpexec.3, variant MPEXEC,
  `docker.io/espressif/idf:v5.5.2`, rootless podman, from the cache
  (`examples/demo/esp32-fork.yaml`). Erase, then `write-flash -z 0x1000`; a
  filesystem, `_frozen.MODULES` matched, frozen modules imported from flash,
  and the 126-byte banner didn't hang mpremote (0 hangs in 40 rounds of
  mpexec's `repl-hang-host.py`; `fork-builds.md`).

- **esp32**, 2026-12-04: an ESP32-P4 (rev v1.3, so pre-rev3), ESP32_GENERIC_P4
  with `variant: PRE_REV3`, MicroPython v1.29.0, `docker.io/espressif/idf:v5.5.2`
  (from `dependencies.lock.esp32p4`), rootless podman, from the cache
  (`examples/demo/esp32-p4.yaml`), 2m01s cold. Written at the printed 0x2000.
  `os.uname().machine` was `Generic ESP32P4 with pre revision 3 chip with
  ESP32-P4`; `['boot.py']`, `_frozen.MODULES` matched, `greet` and `where`
  came from flash. It first failed in `make submodules` with "Missing required
  kconfig option after retry", at v1.28.0 and v1.29.0, cached or not: the
  idf images' idf-component-manager (2.4.x) can't resolve esp_hosted 2.7.0's
  manifest (found in mpexec's notes). The build now upgrades it first
  (`ports.py`). v1.28.0 has no `PRE_REV3` variant, so this board needs v1.29.0+.
- **esp32**, 2026-12-04: an ESP32-C5 (ESP32-C5NR4 rev v1.0, native USB),
  ESP32_GENERIC_C5, MicroPython v1.28.0, `docker.io/espressif/idf:v5.5.1`
  (from `dependencies.lock.esp32c5`), rootless podman, built from the cache
  after an S3 build of the same commit (`examples/demo/esp32-c5.yaml`), 2m44s.
  `esptool erase-flash`, then the printed `--chip esp32c5 write-flash -z
  0x2000` (from the board.json; before 2026-12-04 the hint would have said
  0x0). The banner said `MicroPython v1.28.0` (the tag fix). `os.listdir('/')`
  gave `['boot.py']`; `_frozen.MODULES` was `['greet', 'where.py']`;
  `greet.hello()` and `where.FILE` (`'where.py'`) came from flash.
- **rp2**, 2026-12-04: a Raspberry Pi Pico (RPI_PICO, RP2040), MicroPython
  v1.29.0 (commit 0fd6c573ea),
  `docker.io/micropython/build-micropython-arm:trixie`, rootless podman,
  built from the host-side cache (`examples/demo/rp2-pico.yaml`). Copied the
  `.uf2` in BOOTSEL mode. `os.listdir('/')` gave `[]` (a filesystem);
  `_frozen.MODULES` was `['greet', 'where.py']`; `greet.hello()` and
  `where.FILE` (`'where.py'`) came from flash. The banner read `MicroPython
  0fd6c573ea`, not `v1.29.0`: the cache fetched the tag outside `refs/tags/`,
  so `git describe` found none. Fixed since (`build-cache.md`); the frozen
  code is unaffected.
- **esp32**, 2026-12-03: a D1 mini (ESP32_GENERIC), MicroPython v1.28.0,
  `docker.io/espressif/idf:v5.5.1`, rootless podman on an SELinux-enforcing
  Fedora host. Erase, then `write-flash -z 0x1000`; the first boot created the
  filesystem; `_frozen.MODULES` matched; frozen packages imported with no
  filesystem copy; the Outhouse Framework's app ran from flash. The first build
  failed until `container_argv` passed `--security-opt label=disable`
  ("Permission denied" on build.sh, exit 126).
