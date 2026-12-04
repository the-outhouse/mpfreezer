"""The `mpfreezer` command: build MicroPython firmware with modules frozen in.

Knows nothing about any project's boards or deploy tooling: a wrapper (such as
the Outhouse Framework's `freeze`) resolves those and calls build_firmware. The
build spec comes from a root-level `freezer:` block in any YAML file, from the
command line, or both, with flags overriding the file key by key (config.py). Then: generate the manifest, the `_frozen`
presence marker and the build script -> run the containerised build -> drop the
image at `out` and print the flash command. --manifest-only runs everything
*except* the container build, so the whole tier is verifiable without a
toolchain.

Usage:
    mpfreezer build some.yaml --manifest-only
    mpfreezer build some.yaml --ref v1.28.1 --freeze lib
    mpfreezer build --port esp32 --board ESP32_GENERIC --ref v1.28.0 \\
        --image docker.io/espressif/idf:v5.5.1 --root tree --freeze lib --out fw.bin
"""

import os
import shutil
import tempfile

import click

from . import __version__
from . import build as build_mod
from . import config as freeze_config
from . import manifest as manifest_mod
from . import ports

# Marker module baked into the firmware (manifest.marker_source).
_MARKER = "_frozen.py"


@click.group()
@click.version_option(__version__, prog_name="mpfreezer")
def main():
    """Build MicroPython firmware with your modules frozen in, in a container."""


@main.command()
@click.argument("config_file", required=False,
                type=click.Path(exists=True, dir_okay=False))
@click.option("--ref", "micropython_ref", default=None, metavar="REF",
              help="MicroPython git tag/branch to build (freezer: micropython_ref).")
@click.option("--port", default=None, help="ports/<port>, e.g. esp32.")
@click.option("--board", default=None, help="BOARD=<board>, e.g. ESP32_GENERIC.")
@click.option("--variant", default=None, help="BOARD_VARIANT=<variant>, e.g. SPIRAM.")
@click.option("--image", default=None, metavar="IMAGE",
              help="Fully-qualified container image to build in.")
@click.option("--root", default=None, metavar="DIR",
              help="Base the freeze entries are relative to. Default: the YAML "
                   "file's directory (or the current one with no file).")
@click.option("--out", default=None, metavar="PATH",
              help="Where the built image goes.")
@click.option("--freeze", "freeze", multiple=True, metavar="PATH",
              help="A path under the root to freeze. Repeatable; replaces the "
                   "file's freeze: list rather than adding to it.")
@click.option("--manifest-only", is_flag=True,
              help="Generate and print the manifest, marker, build script, and "
                   "container command; build nothing (the dry-run analogue).")
@click.option("--runtime", default=None, metavar="NAME",
              help="Container runtime (podman/docker). Default: $MPFREEZER_RUNTIME, "
                   "else whichever is on PATH (podman preferred).")
def build(config_file, manifest_only, runtime, **overrides):
    """Build MicroPython firmware with modules frozen in.

    Paths in CONFIG_FILE are relative to it; paths given as flags are relative
    to the current directory.
    """
    build_firmware(config_file, overrides, manifest_only=manifest_only,
                   runtime=runtime)


def build_firmware(config_file=None, overrides=None, manifest_only=False,
                   runtime=None):
    """Build (or with *manifest_only*, describe) the firmware the spec declares.

    *overrides* maps spec keys (micropython_ref, port, board, variant, image,
    root, out, freeze) to values that replace the file's; see config.resolve.
    Raises click.ClickException with a readable message on a bad spec or a
    failed build.
    """
    name = os.path.basename(config_file) if config_file else "the command line"
    try:
        spec = freeze_config.build_spec(freeze_config.resolve(config_file, overrides))
        manifest_mod.validate_entries(spec["freeze"])
    except ValueError as e:
        raise click.ClickException("{}: {}".format(name, e))

    port = spec["port"]
    entries = spec["freeze"]
    out_path = spec["out"]
    out_basename = os.path.basename(out_path)

    try:
        # The stock manifest our generated one includes first, so the firmware
        # keeps _boot.py et al. (a filesystem) rather than only our modules.
        base = ports.base_manifest_source(port, spec["board"], build_mod.CONTAINER_MPY)
        script = build_mod.render_build_script(
            port, spec["board"], spec["micropython_ref"], out_basename,
            variant=spec["variant"])
        # An explicit image: wins; otherwise it's looked up for the ref (esp32
        # reads the esp-idf version MicroPython pins; that needs the network).
        image, image_how = ports.resolve_image(
            port, spec["board"], spec["variant"], spec["micropython_ref"],
            spec.get("image"))
        # --manifest-only still resolves the runtime so the printed command is the
        # real one; a missing runtime is worth surfacing before a real build too.
        runtime = build_mod.container_runtime(runtime)
    except (build_mod.FreezeBuildError, ports.PortError) as e:
        raise click.ClickException(str(e))

    work = tempfile.mkdtemp(prefix="mpfreezer-")
    try:
        gen = _write_gen(work, entries, script, base)
        argv = build_mod.container_argv(
            runtime, image, spec["root"], gen, os.path.dirname(out_path))

        board = spec["board"] + ("/" + spec["variant"] if spec["variant"] else "")
        click.echo("Freezing {} module(s) from {} ({}/{}): {}".format(
            len(entries), name, port, board, ", ".join(entries)))
        click.echo("Building in {} ({}).".format(image, image_how))

        if manifest_only:
            _report(gen, argv, port, out_path)
            return

        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        try:
            build_mod.run(argv, log=click.echo)
        except build_mod.FreezeBuildError as e:
            raise click.ClickException(str(e))
        click.echo("Built {}".format(os.path.relpath(out_path)))
        click.echo("Flash it:  " + build_mod.flash_hint(port, out_path))
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _write_gen(work, entries, script, base_manifest):
    """Write manifest.py, the _frozen marker, and build.sh into a gen/ dir.

    Returns the gen dir path. The manifest freezes from the *container* mount
    points (build.CONTAINER_SRC / CONTAINER_GEN), not host paths, so the frozen
    module paths are identical no matter where the repo lives. *base_manifest* is
    the manifest lines (ports.base_manifest_source) that include the stock
    board or port manifest first, so the firmware keeps the port's
    default frozen set (crucially _boot.py) and our modules add to it.
    """
    gen = os.path.join(work, "gen")
    os.makedirs(gen)
    _write(os.path.join(gen, _MARKER), manifest_mod.marker_source(entries))
    manifest = manifest_mod.render_manifest(
        build_mod.CONTAINER_SRC, entries,
        extra=[(build_mod.CONTAINER_GEN, _MARKER)],
        preamble=base_manifest)
    _write(os.path.join(gen, "manifest.py"), manifest)
    _write(os.path.join(gen, "build.sh"), script)
    return gen


def _report(gen, argv, port, out_path):
    """Print the generated artifacts + commands for --manifest-only."""
    for name in ("manifest.py", _MARKER, "build.sh"):
        click.echo("\n----- gen/{} -----".format(name))
        with open(os.path.join(gen, name)) as f:
            click.echo(f.read().rstrip("\n"))
    click.echo("\n----- container command -----")
    click.echo(" ".join(argv))
    click.echo("\n----- after build, flash with -----")
    click.echo(build_mod.flash_hint(port, out_path))
    click.echo("\n--manifest-only: generated the above, built nothing.")


def _write(path, text):
    with open(path, "w") as f:
        f.write(text)


if __name__ == "__main__":
    main()
