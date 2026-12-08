"""The `mpfreezer` command: build MicroPython firmware with modules frozen in.

Knows nothing about any project's boards or deploy tooling: a wrapper (such as
the Outhouse Framework's `freeze`) resolves those and calls build_firmware. The
build spec comes from a root-level `freezer:` block in any YAML file, from the
command line, or both, with flags overriding the file key by key (config.py).
Then: check MicroPython out in the host-side cache (cache.py; or --no-cache,
--micropython) -> generate the manifest, the `_frozen` presence marker and the
build script -> run the containerised build -> drop the image at `out`, report
the REPL banner found in it (banner.py), and print the flash command. `mpfreezer cache list|prune` manage the cache.
--manifest-only runs everything *except* the container build, so the whole
tier is verifiable without a toolchain.

Usage:
    mpfreezer build some.yaml --manifest-only
    mpfreezer build some.yaml --ref v1.28.1 --freeze lib
    mpfreezer build --port esp32 --board ESP32_GENERIC --ref v1.28.0 \\
        --image docker.io/espressif/idf:v5.5.1 --root tree --freeze lib --out fw.bin
"""

import os
import shutil
import tempfile
import time

import click

from . import __version__
from . import banner
from . import build as build_mod
from . import cache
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
@click.option("--repo", "micropython_repo", default=None, metavar="URL|DIR",
              help="The MicroPython repo to fetch it from, e.g. a fork "
                   "(freezer: micropython_repo). Default: MicroPython's own.")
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
@click.option("--no-cache", is_flag=True,
              help="Clone MicroPython inside the container and discard it, rather "
                   "than build in the host-side cache (`mpfreezer cache`).")
@click.option("--micropython", "micropython", default=None, metavar="DIR",
              type=click.Path(exists=True, file_okay=False),
              help="Build this MicroPython checkout as it is, instead of fetching "
                   "micropython_ref. It's built in place.")
def build(config_file, manifest_only, runtime, no_cache, micropython, **overrides):
    """Build MicroPython firmware with modules frozen in.

    Paths in CONFIG_FILE are relative to it; paths given as flags are relative
    to the current directory.
    """
    build_firmware(config_file, overrides, manifest_only=manifest_only,
                   runtime=runtime, no_cache=no_cache, micropython=micropython)


def build_firmware(config_file=None, overrides=None, manifest_only=False,
                   runtime=None, no_cache=False, micropython=None):
    """Build (or with *manifest_only*, describe) the firmware the spec declares.

    *overrides* maps spec keys (micropython_ref, micropython_repo, port, board,
    variant, image, root, out, freeze) to values that replace the file's; see config.resolve.
    MicroPython comes from the host-side cache (cache.py) unless *no_cache*
    (cloned in the container) or *micropython* (a checkout to build as it is).
    Raises click.ClickException with a readable message on a bad spec or a
    failed build.
    """
    if no_cache and micropython:
        raise click.ClickException("--no-cache and --micropython don't go together")
    name = os.path.basename(config_file) if config_file else "the command line"
    try:
        spec = freeze_config.build_spec(freeze_config.resolve(config_file, overrides))
        manifest_mod.validate_entries(spec["freeze"])
    except ValueError as e:
        raise click.ClickException("{}: {}".format(name, e))
    source = spec["micropython_repo"]
    if no_cache and ports.is_local_repo(source):
        raise click.ClickException(
            "--no-cache clones in the container, which can't see micropython_repo "
            "{}: build from the cache (no --no-cache), or push it and give its "
            "URL".format(source))
    if no_cache and ports.is_ssh_repo(source):
        raise click.ClickException(
            "--no-cache clones in the container, which has no SSH keys for "
            "micropython_repo {}: build from the cache (no --no-cache), where "
            "git on this machine fetches it, or give its https URL".format(source))

    try:
        # --manifest-only still resolves the runtime so the printed command is the
        # real one; a missing runtime is worth surfacing before a real build too.
        runtime = build_mod.container_runtime(runtime)
        if micropython:
            tree = os.path.abspath(micropython)
            _build(spec, name, runtime, manifest_only, tree, mount=tree,
                   how="your checkout, built as it is")
        elif no_cache:
            _build(spec, name, runtime, manifest_only, build_mod.CONTAINER_MPY,
                   mount=None, how="cloned in the container and discarded (--no-cache)")
        else:
            root = cache.cache_dir()
            ref = spec["micropython_ref"]
            if manifest_only:
                # Prepares nothing: shows the worktree the ref was last fetched
                # into, or where it will go.
                sha = cache.cached_commit(root, ref, source=source)
                tree = cache.worktree_dir(root, sha or "<commit of {}>".format(ref))
                _build(spec, name, runtime, True, tree, mount=root,
                       how="the cache ({})".format(
                           "commit " + sha[:12] if sha else "not fetched yet"),
                       read_tree=bool(sha) and os.path.isdir(tree))
            else:
                with cache.checkout(root, ref, log=click.echo,
                                    source=source) as (sha, tree):
                    _build(spec, name, runtime, False, tree, mount=root,
                           how="the cache, commit {}".format(sha[:12]))
    except (build_mod.FreezeBuildError, ports.PortError, cache.CacheError) as e:
        raise click.ClickException(str(e))


def _build(spec, name, runtime, manifest_only, micropython_dir, mount, how,
           read_tree=None):
    """Generate the build's files and run it (or with *manifest_only*, print them).

    *micropython_dir* is the MicroPython tree's path inside the container;
    *mount* is the host dir mounted at its own path to provide it (None for
    the in-container clone). The esp-idf image and the MCU are read from that
    tree when it's on the host (*read_tree*, default: whenever *mount*), else
    from GitHub at the ref (refused for a repo that isn't on GitHub).
    """
    port = spec["port"]
    board_name = spec["board"]
    ref = spec["micropython_ref"]
    entries = spec["freeze"]
    out_path = spec["out"]
    read_tree = bool(mount) if read_tree is None else read_tree
    source = spec["micropython_repo"]
    fetch = (ports.read_from_checkout(micropython_dir) if read_tree
             else ports.from_repo(source))

    # The stock manifest our generated one includes first, so the firmware
    # keeps _boot.py et al. (a filesystem) rather than only our modules.
    base = ports.base_manifest_source(port, board_name, micropython_dir)
    script = build_mod.render_build_script(
        port, board_name, ref, os.path.basename(out_path), variant=spec["variant"],
        micropython_dir=micropython_dir, clone=mount is None, repo=source)
    # An explicit image: wins; otherwise it's chosen for the tree (esp32 reads
    # the esp-idf version MicroPython pins).
    image, image_how = ports.resolve_image(
        port, board_name, spec["variant"], ref, spec.get("image"), fetch=fetch)
    mcu = offset = None
    if port == "esp32":
        try:
            mcu, offset = ports.esp32_flash_target(board_name, ref, fetch)
        except ports.PortError:
            pass  # only the flash hint needs them, and it says what to fill in

    work = tempfile.mkdtemp(prefix="mpfreezer-")
    try:
        gen = _write_gen(work, entries, script, base)
        container = build_mod.container_name()
        argv = build_mod.container_argv(
            runtime, image, spec["root"], gen, os.path.dirname(out_path),
            micropython=mount, user=build_mod.container_user(runtime) if mount else None,
            name=container)

        board = board_name + ("/" + spec["variant"] if spec["variant"] else "")
        if entries:
            click.echo("Freezing {} module(s) from {} ({}/{}): {}".format(
                len(entries), name, port, board, ", ".join(entries)))
        else:
            click.echo("Freezing nothing of {}'s ({}/{}): the stock image, plus the "
                       "_frozen marker (MODULES = []).".format(name, port, board))
        from_where = "" if source == ports.MICROPYTHON_REPO else " from " + source
        click.echo("MicroPython {}{}: {} ({}).".format(ref, from_where, how, micropython_dir))
        click.echo("Building in {} ({}).".format(image, image_how))

        if manifest_only:
            _report(gen, argv, port, out_path, mcu, offset)
            return

        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        build_mod.run(argv, log=click.echo, on_interrupt=[runtime, "rm", "-f", container])
        click.echo("Built {}".format(os.path.relpath(out_path)))
        with open(out_path, "rb") as f:
            for line in banner.report(f.read(), mcu):
                click.echo(line)
        click.echo("Flash it:  " + build_mod.flash_hint(port, out_path, mcu, offset))
    finally:
        shutil.rmtree(work, ignore_errors=True)


@main.group("cache")
def cache_group():
    """The host-side MicroPython cache: a worktree per commit.

    Lives in $MPFREEZER_CACHE, else $XDG_CACHE_HOME/mpfreezer, else
    ~/.cache/mpfreezer.
    """


@cache_group.command("list")
def cache_list():
    """Show the cached worktrees, least recently used first."""
    root = cache.cache_dir()
    found = cache.entries(root)
    click.echo("Cache: " + root)
    if not found:
        click.echo("No worktrees.")
    for entry in found:
        used = (time.strftime("%Y-%m-%d %H:%M", time.localtime(entry["last_used"]))
                if entry["last_used"] else "never")
        refs = ", ".join(cache.describe_ref(r) for r in entry["refs"])
        click.echo("{}  {}  {}".format(entry["sha"][:12], used, refs or "-"))


@cache_group.command("prune")
@click.option("--older-than", "days", type=click.IntRange(min=0), default=None,
              metavar="DAYS", help="Remove worktrees not used for this many days.")
@click.option("--all", "everything", is_flag=True, help="Remove every worktree.")
def cache_prune(days, everything):
    """Remove cached worktrees (and their build dirs). A running build's is kept."""
    if (days is None) == (not everything):
        raise click.ClickException("give --older-than DAYS or --all")
    try:
        removed = cache.prune(cache.cache_dir(),
                              older_than=None if everything else days * 86400,
                              log=click.echo)
    except cache.CacheError as e:
        raise click.ClickException(str(e))
    click.echo("Removed {} worktree(s){}".format(
        len(removed), ": " + ", ".join(s[:12] for s in removed) if removed else "."))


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


def _report(gen, argv, port, out_path, mcu=None, offset=None):
    """Print the generated artifacts + commands for --manifest-only."""
    for name in ("manifest.py", _MARKER, "build.sh"):
        click.echo("\n----- gen/{} -----".format(name))
        with open(os.path.join(gen, name)) as f:
            click.echo(f.read().rstrip("\n"))
    click.echo("\n----- container command -----")
    click.echo(" ".join(argv))
    click.echo("\n----- after build, flash with -----")
    click.echo(build_mod.flash_hint(port, out_path, mcu, offset))
    click.echo("\n--manifest-only: generated the above, built nothing.")


def _write(path, text):
    with open(path, "w") as f:
        f.write(text)


if __name__ == "__main__":
    main()
