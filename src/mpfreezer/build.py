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

import subprocess

# Container-internal mount points. The manifest freezes from CONTAINER_SRC and
# CONTAINER_GEN (not host paths), so the frozen module paths are stable regardless
# of where the repo lives on the host.
CONTAINER_SRC = "/project/src"      # repo src/ (ro) — base for freezer.freeze
CONTAINER_GEN = "/project/gen"      # generated manifest.py + _frozen.py + build.sh (ro)
CONTAINER_OUT = "/project/out"      # output dir (rw) — the .bin lands here
CONTAINER_MPY = "/project/micropython"  # MicroPython checkout (container-only)

# esp-idf image per port. Pinned to the IDF release MicroPython v1.28 builds
# against; bump alongside micropython_ref. rp2 needs a different toolchain
# (pico-sdk + arm-none-eabi-gcc, no esp-idf) and isn't wired yet.
_DEFAULT_IMAGE = {
    "esp32": "espressif/idf:v5.2.3",
}

# The flashable artifact each port drops under ports/<port>/build-<board>/.
_ARTIFACT = {
    "esp32": "firmware.bin",
    "rp2": "firmware.uf2",
}


class FreezeBuildError(RuntimeError):
    """The container build failed or a port/image isn't supported."""


def default_image(port):
    """The container image for *port*, or raise if the port isn't supported."""
    try:
        return _DEFAULT_IMAGE[port]
    except KeyError:
        raise FreezeBuildError(
            "no build image wired for port {!r} (have: {}). rp2 needs a "
            "pico-sdk/arm-gcc image, not esp-idf — see docs/todos/freeze-tool.md".format(
                port, ", ".join(sorted(_DEFAULT_IMAGE))))


def artifact_name(port):
    """The flashable artifact filename the build produces for *port*."""
    try:
        return _ARTIFACT[port]
    except KeyError:
        raise FreezeBuildError("no known build artifact for port {!r}".format(port))


def render_build_script(port, board, micropython_ref, out_basename):
    """Return the bash script (pure text) the container runs to build the image.

    Clones MicroPython at *micropython_ref*, builds mpy-cross and the port with
    the generated FROZEN_MANIFEST, then copies the flashable artifact to the
    mounted output dir under *out_basename* (the exact `out:` filename, so no
    host-side rename is needed). Only esp32 is wired today.
    """
    if port != "esp32":
        raise FreezeBuildError(
            "render_build_script only supports esp32 so far, got {!r}".format(port))
    artifact = artifact_name(port)
    return (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        ". \"$IDF_PATH/export.sh\"\n"
        "git clone --depth 1 --branch {ref} "
        "https://github.com/micropython/micropython {mpy}\n"
        "make -C {mpy}/mpy-cross\n"
        "cd {mpy}/ports/{port}\n"
        "make submodules\n"
        "make BOARD={board} FROZEN_MANIFEST={gen}/manifest.py\n"
        "cp build-{board}/{artifact} {out}/{out_basename}\n"
    ).format(
        ref=micropython_ref, mpy=CONTAINER_MPY, port=port, board=board,
        gen=CONTAINER_GEN, artifact=artifact, out=CONTAINER_OUT,
        out_basename=out_basename,
    )


def docker_argv(image, src_dir, gen_dir, out_dir, script_container_path=None):
    """Return the `docker run` argv mounting the build's inputs and output.

    *src_dir* / *gen_dir* mount read-only (the source and generated files are
    inputs the build must not mutate); *out_dir* mounts read-write for the
    artifact. Runs the generated build.sh from the gen mount.
    """
    script = script_container_path or (CONTAINER_GEN + "/build.sh")
    return [
        "docker", "run", "--rm",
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
