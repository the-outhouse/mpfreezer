"""click entry point for the freeze tool — build a custom frozen firmware.

Orchestrates: pick the board's env (--config, or auto-detect from a connected
board) -> read + validate its freezer: block -> generate the manifest, the
`_frozen` presence marker, and the build script -> run the containerised build ->
drop the image at the config's `out:` path and print the flash command.

The build never touches the board; --config is enough. --manifest-only runs
everything *except* the container build (generate + print the manifest, script,
docker argv, and flash hint), so the whole tier is verifiable without a toolchain.

Usage:
    freeze --config d1mini            # build d1mini's frozen firmware
    freeze                            # auto-detect the connected board's env
    freeze --config d1mini --manifest-only   # generate + print; build nothing
"""

import os
import shutil
import tempfile

import click

from . import build as build_mod
from . import config as freeze_config
from . import manifest as manifest_mod
from ..deploy import config as deploy_config
from ..deploy.remote import Remote, MpremoteError

# tools/freeze/cli.py -> repo root is two levels up.
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_SRC = os.path.join(_REPO_ROOT, "src")

# Marker module baked into the firmware; deploy's read_frozen_manifest imports it.
_MARKER = "_frozen.py"


@click.command()
@click.option("--config", "env", default=None, metavar="NAME",
              help="Board env whose freezer: block drives the build. If omitted, "
                   "auto-detect from a connected board.")
@click.option("--manifest-only", is_flag=True,
              help="Generate and print the manifest, marker, build script, and "
                   "docker command; build nothing (the dry-run analogue).")
@click.option("--out", "out_override", default=None, metavar="PATH",
              help="Write the built image here instead of the config's out: path.")
@click.option("-d", "--device", default=None,
              help="Serial port for --config auto-detect (else mpremote picks).")
@click.option("--runtime", default=None, metavar="NAME",
              help="Container runtime (podman/docker). Default: $FREEZE_RUNTIME, "
                   "else whichever is on PATH (podman preferred).")
def main(env, manifest_only, out_override, device, runtime):
    """Build a MicroPython firmware with a board's declared modules frozen in."""
    env = _resolve_env(env, device)
    config_path = deploy_config.config_path(_SRC, env)
    try:
        spec = freeze_config.build_spec(freeze_config.load(config_path))
    except ValueError as e:
        raise click.ClickException("configs/{}.yaml: {}".format(env, e))

    port = spec["port"]
    entries = list(spec["freeze"])
    out_path = out_override or os.path.join(_REPO_ROOT, spec["out"])
    out_basename = os.path.basename(out_path)

    try:
        # The container image is a required freezer coordinate (build_spec has
        # already validated it) — pinned per board in the config alongside
        # micropython_ref, since the two must stay compatible.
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
            runtime, image, _SRC, gen, os.path.dirname(out_path))

        click.echo("Freezing {} module(s) for {} ({}/{}): {}".format(
            len(entries), env, port, spec["board"], ", ".join(entries)))

        if manifest_only:
            _report(gen, argv, port, out_path)
            return

        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        try:
            build_mod.run(argv, log=click.echo)
        except build_mod.FreezeBuildError as e:
            raise click.ClickException(str(e))
        click.echo("Built {}".format(os.path.relpath(out_path, _REPO_ROOT)))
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


def _resolve_env(env, device):
    """Return the env to build: *env* if given (must exist), else auto-detect.

    Auto-detect reads a connected board's unique id and matches it to a config the
    same way deploy does — a convenience, so a build with no --config still works
    when the target board is plugged in. With neither, fail with guidance.
    """
    if env:
        if not os.path.exists(deploy_config.config_path(_SRC, env)):
            raise click.ClickException(
                "no configs/{}.yaml (available: {})".format(
                    env, ", ".join(e for e, _ in deploy_config.list_envs(_SRC))))
        return env

    try:
        board_id = Remote(device).read_unique_id()
    except MpremoteError as e:
        raise click.ClickException(
            "no --config and could not auto-detect a board ({}). Pass --config "
            "NAME to build without a board attached.".format(e))
    match = deploy_config.find_env_for_board(_SRC, board_id)
    if not match:
        raise click.ClickException(
            "board {} matches no config — pass --config NAME.".format(board_id))
    click.echo("Auto-detected board {} -> configs/{}.yaml.".format(board_id, match))
    return match


def _write(path, text):
    with open(path, "w") as f:
        f.write(text)


if __name__ == "__main__":
    main()
