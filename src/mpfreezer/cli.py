"""click entry point for the freeze tool — build a custom frozen firmware.

Generic: knows nothing about boards, envs or deploy (that's the ./freeze.py
wrapper's job). Given a YAML file with a root-level `freezer:` block it reads +
validates the block -> generates the manifest, the `_frozen` presence marker,
and the build script -> runs the containerised build -> drops the image at the
block's `out:` path and prints the flash command. --manifest-only runs
everything *except* the container build, so the whole tier is verifiable
without a toolchain.

Paths: the `freeze:` entries are relative to --root, which defaults to the YAML
file's directory. `out:` from the file is relative to the YAML file's directory;
--out on the command line is relative to the current directory.

This is the shape of the standalone mpfreezer package (docs/migration/mpfreezer.md),
so nothing here may import tools.deploy or tools.frozen.

Usage:
    python -m tools.freeze.cli some.yaml --root src --manifest-only
"""

import os
import shutil
import tempfile

import click

from . import build as build_mod
from . import config as freeze_config
from . import manifest as manifest_mod

# Marker module baked into the firmware; deploy's read_frozen_manifest imports it.
_MARKER = "_frozen.py"


@click.command()
@click.argument("config_file", type=click.Path(exists=True, dir_okay=False))
@click.option("--root", default=None, metavar="DIR",
              help="Base the freeze: entries are relative to. Default: the "
                   "YAML file's directory.")
@click.option("--out", "out_override", default=None, metavar="PATH",
              help="Write the built image here instead of the file's out: path.")
@click.option("--manifest-only", is_flag=True,
              help="Generate and print the manifest, marker, build script, and "
                   "container command; build nothing (the dry-run analogue).")
@click.option("--runtime", default=None, metavar="NAME",
              help="Container runtime (podman/docker). Default: $FREEZE_RUNTIME, "
                   "else whichever is on PATH (podman preferred).")
def main(config_file, root, out_override, manifest_only, runtime):
    """Build a MicroPython firmware with CONFIG_FILE's freezer: modules frozen in."""
    build_firmware(config_file, root=root, out=out_override,
                   manifest_only=manifest_only, runtime=runtime)


def resolve_paths(config_file, root, out_override, spec_out):
    """Return the absolute (root, out_path) for a build.

    *root* and *out_override* come from the command line, so are relative to the
    current directory. Without them, root is the YAML file's directory and
    *spec_out* (the file's `out:`) is relative to that directory too, so a file
    means the same thing wherever the command is run from.
    """
    base = os.path.dirname(os.path.abspath(config_file))
    root = os.path.abspath(root) if root else base
    if out_override:
        out_path = os.path.abspath(out_override)
    else:
        out_path = os.path.normpath(os.path.join(base, spec_out))
    return root, out_path


def build_firmware(config_file, root=None, out=None, manifest_only=False,
                   runtime=None):
    """Build (or with *manifest_only*, describe) the firmware CONFIG_FILE declares.

    Raises click.ClickException with a readable message on a bad spec or a failed
    build. See main() for what *root* and *out* mean.
    """
    name = os.path.basename(config_file)
    try:
        spec = freeze_config.build_spec(freeze_config.load(config_file))
    except ValueError as e:
        raise click.ClickException("{}: {}".format(name, e))

    port = spec["port"]
    entries = list(spec["freeze"])
    root, out_path = resolve_paths(config_file, root, out, spec["out"])
    out_basename = os.path.basename(out_path)

    try:
        # The container image is a required freezer coordinate (build_spec has
        # already validated it), pinned alongside micropython_ref since the two
        # must stay compatible.
        image = spec["image"]
        # The stock port manifest our generated one include()s, so the firmware
        # keeps _boot.py et al. (a filesystem) rather than only our modules.
        base = build_mod.base_manifest(port)
        script = build_mod.render_build_script(
            port, spec["board"], spec["micropython_ref"], out_basename)
        # --manifest-only still resolves the runtime so the printed command is the
        # real one; a missing runtime is worth surfacing before a real build too.
        runtime = build_mod.container_runtime(runtime)
    except build_mod.FreezeBuildError as e:
        raise click.ClickException(str(e))

    work = tempfile.mkdtemp(prefix="pico-freeze-")
    try:
        gen = _write_gen(work, entries, script, base)
        argv = build_mod.container_argv(
            runtime, image, root, gen, os.path.dirname(out_path))

        click.echo("Freezing {} module(s) from {} ({}/{}): {}".format(
            len(entries), name, port, spec["board"], ", ".join(entries)))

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
    the stock port manifest include()d first, so the firmware keeps the port's
    default frozen set (crucially _boot.py) and our modules add to it.
    """
    gen = os.path.join(work, "gen")
    os.makedirs(gen)
    _write(os.path.join(gen, _MARKER), manifest_mod.marker_source(entries))
    manifest = manifest_mod.render_manifest(
        build_mod.CONTAINER_SRC, entries,
        extra=[(build_mod.CONTAINER_GEN, _MARKER)],
        includes=[base_manifest])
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
