"""Assemble and run the containerised frozen-firmware build.

Kept deliberately thin: everything that decides *what* to run — the
container-internal paths the manifest freezes from, the build script, the
`<runtime> run` argv, the artifact name, the flash hint — is pure and
unit-tested. run() is the seam that runs the container.

The build needs no board attached. MicroPython comes from the host-side cache
(cache.py: a worktree per commit, mounted read-write at its own host path),
from the user's own checkout (--micropython), or with --no-cache is cloned at
the config's `micropython_ref` inside the container and discarded. The build
makes mpy-cross and the port with `FROZEN_MANIFEST` pointing at the generated
manifest, and drops the flashable image into the mounted output dir. Flashing
stays a separate, deliberate step (flash_hint prints the command). See
docs/design.md.
"""

import os
import secrets
import shlex
import shutil
import signal
import subprocess
import threading

from . import ports

# Container runtimes this tool can drive, in auto-detect preference order. podman
# and docker are drop-in for the run / -v / --rm subset used here, so either
# works; podman is tried first (rootless, and what this project is developed
# against). Override with --runtime or $MPFREEZER_RUNTIME.
_RUNTIME_CANDIDATES = ("podman", "docker")

# Container-internal mount points. The manifest freezes from CONTAINER_SRC and
# CONTAINER_GEN (not host paths), so the frozen module paths are stable regardless
# of where the repo lives on the host.
CONTAINER_SRC = "/project/src"      # repo src/ (ro) — base for freezer.freeze
CONTAINER_GEN = "/project/gen"      # generated manifest.py + _frozen.py + build.sh (ro)
CONTAINER_OUT = "/project/out"      # output dir (rw) — the .bin lands here
CONTAINER_MPY = "/project/micropython"  # --no-cache: the in-container clone

# esp32-family flash offsets for MicroPython's firmware.bin, which starts with
# the bootloader (esp-idf's CONFIG_BOOTLOADER_OFFSET_IN_FLASH). Only a fallback:
# each board's board.json says (deploy_options.flash_offset), and that wins.
# Every other esp32 MCU uses 0x0.
_ESP32_OFFSETS = {"esp32": "0x1000", "esp32s2": "0x1000",
                  "esp32c5": "0x2000", "esp32p4": "0x2000"}

class FreezeBuildError(RuntimeError):
    """The container build failed or a port/image isn't supported."""


def container_runtime(explicit=None):
    """Resolve the container runtime to use.

    Precedence: *explicit* (the --runtime flag) > $MPFREEZER_RUNTIME > the first of
    _RUNTIME_CANDIDATES found on PATH. A named-but-absent runtime is an error
    (better than falling back to one the operator didn't ask for). Raises
    FreezeBuildError when nothing usable is found.
    """
    choice = explicit or os.environ.get("MPFREEZER_RUNTIME")
    if choice:
        if not shutil.which(choice):
            raise FreezeBuildError(
                "container runtime {!r} not found on PATH".format(choice))
        return choice
    for candidate in _RUNTIME_CANDIDATES:
        if shutil.which(candidate):
            return candidate
    raise FreezeBuildError(
        "no container runtime found — install podman or docker, or set "
        "$MPFREEZER_RUNTIME to the one to use.")


def render_build_script(port, board, micropython_ref, out_basename, variant=None,
                        micropython_dir=CONTAINER_MPY, clone=True,
                        repo=ports.MICROPYTHON_REPO):
    """Return the bash script (pure text) the container runs to build the image.

    With *clone*, clones MicroPython at *micropython_ref* from *repo* (a URL:
    the container can't see a path on the host) into *micropython_dir*;
    without, *micropython_dir* is a mounted checkout (the cache's worktree or the
    user's), marked safe.directory since its files may belong to another uid in
    the container. Then builds mpy-cross, fetches the port's submodules for
    *board* (a no-op once fetched), builds the port with the generated
    FROZEN_MANIFEST, and copies the flashable artifact to the mounted output
    dir under *out_basename* (the exact `out:` filename, so no host-side rename
    is needed). *variant* adds BOARD_VARIANT=, which also moves the build dir
    to build-<board>-<variant> (ports/<port>/Makefile: `BUILD ?=
    build-$(BOARD)-$(BOARD_VARIANT)`). Raises ports.PortError for a port the
    table doesn't know.
    """
    artifact = ports.artifact(port)
    board_args = "BOARD={}".format(board)
    if variant:
        board_args += " BOARD_VARIANT={}".format(variant)
    build_dir = "build-{}-{}".format(board, variant) if variant else "build-" + board
    lines = ["#!/usr/bin/env bash", "set -euo pipefail"]
    lines += ports.setup(port)
    mpy = shlex.quote(micropython_dir)
    if clone:
        lines.append("git clone --depth 1 --branch {} {} {}".format(
            shlex.quote(micropython_ref), shlex.quote(repo), mpy))
    else:
        lines.append("git config --global --add safe.directory '*'")
    lines += [
        "make -C {}/mpy-cross".format(mpy),
        "cd {}/ports/{}".format(mpy, port),
        "make {} submodules".format(board_args),
        "make {} FROZEN_MANIFEST={}/manifest.py".format(board_args, CONTAINER_GEN),
        "cp {}/{} {}/{}".format(build_dir, artifact, CONTAINER_OUT, out_basename),
    ]
    return "\n".join(lines) + "\n"


def container_name():
    """A unique name for the build container, so an interrupt can remove it."""
    return "mpfreezer-{}-{}".format(os.getpid(), secrets.token_hex(3))


def container_user(runtime):
    """The --user a build writing into a host checkout runs as, or None.

    Rootless podman maps the container's root to the invoking user, so files it
    writes are already theirs. Rootful docker doesn't, and would leave root-owned
    files in the user's cache: run as their uid/gid there.
    """
    if runtime == "docker" and hasattr(os, "getuid"):
        return "{}:{}".format(os.getuid(), os.getgid())
    return None


def container_argv(runtime, image, src_dir, gen_dir, out_dir,
                   script_container_path=None, micropython=None, user=None,
                   name=None):
    """Return the `<runtime> run` argv mounting the build's inputs and output.

    *runtime* is "podman" or "docker" (see container_runtime) — identical flags
    for this run / -v / --rm subset. *src_dir* / *gen_dir* mount read-only (the
    source and generated files are inputs the build must not mutate); *out_dir*
    mounts read-write for the artifact. *micropython*, if given, is a host dir
    (the cache root, or the user's checkout) mounted read-write at its own path,
    so a worktree's absolute `.git` link still resolves. *user* runs the build
    as that uid:gid, with HOME=/tmp. *name* names the container so run() can
    remove it on an interrupt; `--init` gives it an init that forwards signals
    (bash as PID 1 ignores SIGTERM). Runs the generated build.sh from the gen
    mount.

    SELinux label separation is turned off for this one container
    (`--security-opt label=disable`). On an enforcing host (Fedora, RHEL) the
    container otherwise can't read the bind mounts: bash fails on build.sh with
    "Permission denied" (exit 126). The alternative, a `:z` suffix, would
    relabel the host directories (the user's source tree) for good. The flag is
    a no-op where SELinux is off, and both podman and docker accept it.
    """
    script = script_container_path or (CONTAINER_GEN + "/build.sh")
    argv = [runtime, "run", "--rm", "--init"]
    if name:
        argv += ["--name", name]
    argv += ["--security-opt", "label=disable"]
    if user:
        argv += ["--user", user, "-e", "HOME=/tmp"]
    argv += [
        "-v", "{}:{}:ro".format(src_dir, CONTAINER_SRC),
        "-v", "{}:{}:ro".format(gen_dir, CONTAINER_GEN),
        "-v", "{}:{}".format(out_dir, CONTAINER_OUT),
    ]
    if micropython:
        argv += ["-v", "{}:{}".format(micropython, micropython)]
    return argv + [image, "bash", script]


def flash_hint(port, out_path, mcu=None, offset=None):
    """A copy-pasteable flash command for the built image (check the serial port).

    esp32 needs the board's *mcu* (esp32, esp32s3, ...) for the chip, and its
    *offset* (from board.json; else looked up by MCU); without an MCU the hint
    says to fill them in. esptool v5 spelling.
    """
    if port == "esp32":
        if not mcu:
            return ("esptool --chip <mcu> --port /dev/ttyUSB0 write-flash -z <offset> {}"
                    "   # the board.json's flash_offset".format(out_path))
        return "esptool --chip {} --port /dev/ttyUSB0 write-flash -z {} {}".format(
            mcu, offset or _ESP32_OFFSETS.get(mcu, "0x0"), out_path)
    if port == "rp2":
        return "Copy {} to the RP2 in BOOTSEL mode (it mounts as a USB drive).".format(
            out_path)
    return "Flash {} to the board with your port's usual tool.".format(out_path)


def run(argv, log=print, on_interrupt=None):
    """Run the container build (the untestable boundary). Raises on failure.

    On Ctrl-C or SIGTERM, runs *on_interrupt* (e.g. `podman rm -f <name>`) so
    the container doesn't outlive us, then raises FreezeBuildError.
    """
    log("Running: " + " ".join(argv))
    previous = None
    if threading.current_thread() is threading.main_thread():
        def _terminate(signum, frame):
            raise KeyboardInterrupt
        previous = signal.signal(signal.SIGTERM, _terminate)
    try:
        process = subprocess.Popen(argv)
        try:
            returncode = process.wait()
        except KeyboardInterrupt:
            if on_interrupt:
                log("Interrupted: stopping the build container.")
                subprocess.run(on_interrupt, stdout=subprocess.DEVNULL)
            process.wait()
            raise FreezeBuildError("build interrupted")
    finally:
        if previous is not None:
            signal.signal(signal.SIGTERM, previous)
    if returncode != 0:
        raise FreezeBuildError(
            "container build exited {} — see the output above".format(returncode))
