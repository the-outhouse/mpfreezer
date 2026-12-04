# Hardware verification

**Status:** open (2026-12-04). esp32: **passed** on a D1 mini (below), with the
in-container clone, which is now `--no-cache`. rp2: **builds** (below), not yet
flashed. The default build path changed to the host-side cache
(`build-cache.md`), so both ports need a pass on it.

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
- **Cache path**, 2026-12-04: RPI_PICO v1.29.0, RPI_PICO2_W v1.28.0 and
  ESP32_GENERIC_S3 v1.28.0 all built from cached worktrees
  (`build-cache.md`). None flashed yet.

## Passed

- **esp32**, 2026-12-03: a D1 mini (ESP32_GENERIC), MicroPython v1.28.0,
  `docker.io/espressif/idf:v5.5.1`, rootless podman on an SELinux-enforcing
  Fedora host. Erase, then `write-flash -z 0x1000`; the first boot created the
  filesystem; `_frozen.MODULES` matched; frozen packages imported with no
  filesystem copy; the Outhouse Framework's app ran from flash. The first build
  failed until `container_argv` passed `--security-opt label=disable`
  ("Permission denied" on build.sh, exit 126).
