"""Assemble and run the containerised frozen-firmware build.

Kept deliberately thin, like tools/deploy/remote.py: everything that decides
*what* to run — the container-internal paths the manifest freezes from, the build
script, the `docker run` argv, the artifact name, the flash hint — is pure and
unit-tested. run() is the one untestable seam that shells out to Docker.

The build is hermetic and needs no board attached: it clones MicroPython at the
config's `micropython_ref` inside the container, builds mpy-cross and the port
with `FROZEN_MANIFEST` pointing at the generated manifest, and drops the flashable
image into the mounted output dir. Flashing stays a separate, deliberate step
(flash_hint prints the command). See docs/todos/freeze-tool.md.
"""

import os
import shutil
import subprocess

# Container runtimes this tool can drive, in auto-detect preference order. podman
# and docker are drop-in for the run / -v / --rm subset used here, so either
# works; podman is tried first (rootless, and what this project is developed
# against). Override with --runtime or $FREEZE_RUNTIME.
_RUNTIME_CANDIDATES = ("podman", "docker")

# Container-internal mount points. The manifest freezes from CONTAINER_SRC and
# CONTAINER_GEN (not host paths), so the frozen module paths are stable regardless
# of where the repo lives on the host.
CONTAINER_SRC = "/project/src"      # repo src/ (ro) — base for freezer.freeze
CONTAINER_GEN = "/project/gen"      # generated manifest.py + _frozen.py + build.sh (ro)
CONTAINER_OUT = "/project/out"      # output dir (rw) — the .bin lands here
CONTAINER_MPY = "/project/micropython"  # MicroPython checkout (container-only)

# The flashable artifact each port drops under ports/<port>/build-<board>/.
_ARTIFACT = {
    "esp32": "firmware.bin",
    "rp2": "firmware.uf2",
}

# The port's stock frozen manifest — the file make would use as FROZEN_MANIFEST if
# we didn't override it. Our generated manifest include()s this so the firmware
# keeps everything the stock build freezes and *adds* our modules on top, rather
# than replacing the lot. This is load-bearing: the esp32 stock manifest freezes
# _boot.py / inisetup.py / flashbdev.py, which mount and (on first boot) format the
# filesystem — drop them and the board boots with no writable VFS, so a deploy's
# `cp . :` fails with "No such device" (ENODEV). The value is a manifest string
# using the $(PORT_DIR) build variable, so it resolves wherever the checkout lives.
# (esp32 default confirmed in ports/esp32/CMakeLists.txt: boards/manifest.py.)
_BASE_MANIFEST = {
    "esp32": "$(PORT_DIR)/boards/manifest.py",
}


class FreezeBuildError(RuntimeError):
    """The container build failed or a port/image isn't supported."""


def container_runtime(explicit=None):
    """Resolve the container runtime to use.

    Precedence: *explicit* (the --runtime flag) > $FREEZE_RUNTIME > the first of
    _RUNTIME_CANDIDATES found on PATH. A named-but-absent runtime is an error
    (better than falling back to one the operator didn't ask for). Raises
    FreezeBuildError when nothing usable is found.
    """
    choice = explicit or os.environ.get("FREEZE_RUNTIME")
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
        "$FREEZE_RUNTIME to the one to use.")


def artifact_name(port):
    """The flashable artifact filename the build produces for *port*."""
    try:
        return _ARTIFACT[port]
    except KeyError:
        raise FreezeBuildError("no known build artifact for port {!r}".format(port))


def base_manifest(port):
    """The stock port manifest our generated manifest must include() (see _BASE_MANIFEST).

    Raises for a port we have no base for — better than emitting a manifest that
    silently drops the port's _boot.py and leaves the board with no filesystem.
    """
    try:
        return _BASE_MANIFEST[port]
    except KeyError:
        raise FreezeBuildError(
            "no base manifest known for port {!r} — freezing without the stock "
            "manifest would drop _boot.py and leave no writable filesystem".format(port))


def render_build_script(port, board, micropython_ref, out_basename, variant=None):
    """Return the bash script (pure text) the container runs to build the image.

    Clones MicroPython at *micropython_ref*, builds mpy-cross and the port with
    the generated FROZEN_MANIFEST, then copies the flashable artifact to the
    mounted output dir under *out_basename* (the exact `out:` filename, so no
    host-side rename is needed). *variant* adds BOARD_VARIANT=, which also moves
    the build dir to build-<board>-<variant> (ports/<port>/Makefile: `BUILD ?=
    build-$(BOARD)-$(BOARD_VARIANT)`). Only esp32 is wired today.
    """
    if port != "esp32":
        raise FreezeBuildError(
            "render_build_script only supports esp32 so far, got {!r}".format(port))
    artifact = artifact_name(port)
    variant_arg = " BOARD_VARIANT={}".format(variant) if variant else ""
    build_dir = "build-{}-{}".format(board, variant) if variant else "build-" + board
    return (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        ". \"$IDF_PATH/export.sh\"\n"
        "git clone --depth 1 --branch {ref} "
        "https://github.com/micropython/micropython {mpy}\n"
        "make -C {mpy}/mpy-cross\n"
        "cd {mpy}/ports/{port}\n"
        "make submodules\n"
        "make BOARD={board}{variant_arg} FROZEN_MANIFEST={gen}/manifest.py\n"
        "cp {build_dir}/{artifact} {out}/{out_basename}\n"
    ).format(
        ref=micropython_ref, mpy=CONTAINER_MPY, port=port, board=board,
        gen=CONTAINER_GEN, artifact=artifact, out=CONTAINER_OUT,
        out_basename=out_basename, variant_arg=variant_arg, build_dir=build_dir,
    )


def container_argv(runtime, image, src_dir, gen_dir, out_dir,
                   script_container_path=None):
    """Return the `<runtime> run` argv mounting the build's inputs and output.

    *runtime* is "podman" or "docker" (see container_runtime) — identical flags
    for this run / -v / --rm subset. *src_dir* / *gen_dir* mount read-only (the
    source and generated files are inputs the build must not mutate); *out_dir*
    mounts read-write for the artifact. Runs the generated build.sh from the gen
    mount. (On an SELinux-enforcing host, rootless bind mounts may need a `:z`
    relabel — see docs/todos/freeze-tool.md.)
    """
    script = script_container_path or (CONTAINER_GEN + "/build.sh")
    return [
        runtime, "run", "--rm",
        "-v", "{}:{}:ro".format(src_dir, CONTAINER_SRC),
        "-v", "{}:{}:ro".format(gen_dir, CONTAINER_GEN),
        "-v", "{}:{}".format(out_dir, CONTAINER_OUT),
        image,
        "bash", script,
    ]


def flash_hint(port, out_path):
    """A copy-pasteable flash command for the built image (verify chip/port first)."""
    if port == "esp32":
        return (
            "esptool.py --chip esp32 --port /dev/ttyUSB0 write_flash -z "
            "0x1000 {}   # confirm the chip variant + offset for your board".format(
                out_path))
    if port == "rp2":
        return "Copy {} to the RP2 in BOOTSEL mode (it mounts as a USB drive).".format(
            out_path)
    return "Flash {} to the board with your port's usual tool.".format(out_path)


def run(argv, log=print):
    """Run the container build (the untestable boundary). Raises on failure."""
    log("Running: " + " ".join(argv))
    result = subprocess.run(argv)
    if result.returncode != 0:
        raise FreezeBuildError(
            "container build exited {} — see the output above".format(
                result.returncode))
