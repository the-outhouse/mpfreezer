"""The build spec: a root-level `freezer:` block in any YAML file, plus CLI overrides.

    load(path)             -> the block as a dict ({} if the file has none)
    resolve(path, overrides) -> block merged with the overrides, root/out made absolute
    build_spec(spec)       -> the validated spec the build runs from

Only the `freezer:` section is parsed, with mpyaml (the same subset parser a
board reads its config with): the text from the root-level `freezer:` line to
the next line that starts in column 0. The rest of the file can hold anything,
YAML mpyaml can't read included. mpyaml also has no floats, so
`micropython_ref: 1.28` stays the string "1.28" (PyYAML would make it a float).

Relative paths depend on where they came from: `root:`/`out:` in the file are
relative to the YAML file's directory; overrides (the command line) are relative
to the current directory. So a file means the same thing wherever the command is
run from. `micropython_repo:` follows the same rule when it's a path rather
than a URL.

See docs/design.md.
"""

import os
import re

import mpyaml

from . import ports

# Build coordinates a firmware build cannot proceed without. `image` is optional:
# without it, ports.resolve_image picks the one the port and ref need (for esp32,
# the esp-idf version MicroPython pins at that ref). Set it to override that;
# use a fully-qualified name (e.g. docker.io/espressif/idf:v5.5.1) so it resolves
# without depending on the host's unqualified-search config.
_REQUIRED = ("micropython_ref", "port", "board", "out")
# `micropython_repo` defaults to MicroPython's own; a fork's URL, or a local
# clone's path, builds from there instead (docs/todos/fork-builds.md).
_OPTIONAL = ("variant", "image", "micropython_repo")
_PATHS = ("root", "out")
_KNOWN = _REQUIRED + _OPTIONAL + _PATHS + ("freeze",)

_SECTION = re.compile(r"^freezer:(\s|$)")
_MPYAML_LINE = re.compile(r"^line (\d+):")


def section_text(text):
    """Return (section, first_line) for the root-level `freezer:` block, or None.

    *section* runs from the `freezer:` line up to, not including, the next line
    that starts in column 0 with something other than a comment. *first_line* is
    the 1-based line number of `freezer:` in *text*, for error messages. A second
    root-level `freezer:` raises, as a duplicate key would in YAML.
    """
    lines = text.split("\n")
    start = None
    for i, line in enumerate(lines):
        if _SECTION.match(line):
            if start is not None:
                raise ValueError("line {}: a second freezer: block".format(i + 1))
            start = i
    if start is None:
        return None
    end = start + 1
    while end < len(lines):
        line = lines[end]
        if line and not line[0].isspace() and not line.startswith("#"):
            break
        end += 1
    section = "\n".join(lines[start:end])
    if end < len(lines) or text.endswith("\n"):
        section = section.rstrip("\n") + "\n"
    return section, start + 1


def load(path):
    """Return the root-level `freezer:` block of the YAML file at *path* as a dict.

    {} if the file has no block (or an empty one). Raises ValueError for a block
    that isn't a mapping or doesn't parse, naming the line in the file.
    """
    with open(path) as f:
        found = section_text(f.read())
    if found is None:
        return {}
    section, first_line = found
    try:
        parsed = mpyaml.load(section)
    except ValueError as e:
        # mpyaml numbers lines within the section; report them within the file.
        message = _MPYAML_LINE.sub(
            lambda m: "line {}:".format(int(m.group(1)) + first_line - 1), str(e))
        raise ValueError(message)
    block = parsed.get("freezer") if isinstance(parsed, dict) else None
    if block is None:
        return {}
    if not isinstance(block, dict):
        raise ValueError("line {}: freezer: must be a mapping".format(first_line))
    return block


def resolve(config_file=None, overrides=None, cwd=None):
    """Merge *config_file*'s block with *overrides* and make root/out absolute.

    *overrides* maps spec keys to command-line values. None (an unset option) and
    an empty `freeze` (an unused repeatable --freeze) are ignored; anything else
    replaces the file's value, `freeze` included (it replaces the list, not adds
    to it). `root` defaults to the YAML file's directory, or *cwd* with no file.
    """
    cwd = os.path.abspath(cwd or os.getcwd())
    spec = load(config_file) if config_file else {}
    base = os.path.dirname(os.path.abspath(config_file)) if config_file else cwd
    for key in _PATHS:
        if spec.get(key):
            spec[key] = os.path.normpath(os.path.join(base, str(spec[key])))
    if spec.get("micropython_repo"):
        spec["micropython_repo"] = _repo(str(spec["micropython_repo"]), base)
    spec.setdefault("root", base)

    for key, value in (overrides or {}).items():
        if value is None or (key == "freeze" and not value):
            continue
        if key in _PATHS:
            value = os.path.normpath(os.path.join(cwd, value))
        elif key == "micropython_repo":
            value = _repo(value, cwd)
        elif key == "freeze":
            value = list(value)
        spec[key] = value
    return spec


def _repo(repo, base):
    """A micropython_repo as given if it's a URL; made absolute from *base* if a path."""
    if ports.is_local_repo(repo):
        return os.path.normpath(os.path.join(base, os.path.expanduser(repo)))
    return repo


def build_spec(spec):
    """Validate a resolved spec and return it ready to build from.

    Fails fast (before the long container build) naming every missing
    coordinate, an unknown key (a typo would otherwise be silently ignored), or a
    missing or non-list `freeze:`. An empty one is allowed: `freeze: []` builds
    the stock image with only the `_frozen` marker added (MODULES = []). Coordinates are returned as strings,
    `variant` is always present (None when unset), and so is
    `micropython_repo` (MicroPython's own when unset).
    """
    unknown = sorted(k for k in spec if k not in _KNOWN)
    if unknown:
        raise ValueError("freezer: unknown key(s): " + ", ".join(unknown))
    missing = [k for k in _REQUIRED if spec.get(k) in (None, "")]
    if missing:
        raise ValueError("freezer: missing required key(s): " + ", ".join(missing))
    entries = spec.get("freeze")
    if entries is None:
        raise ValueError("freezer.freeze is missing: list the paths to freeze, "
                         "or `freeze: []` for an image with nothing of yours frozen")
    if not isinstance(entries, list):
        raise ValueError("freezer.freeze must be a list of paths")

    result = dict(spec)
    for key in _REQUIRED + _OPTIONAL:
        if result.get(key) is not None:
            result[key] = str(result[key])
    result.setdefault("variant", None)
    result["micropython_repo"] = result.get("micropython_repo") or ports.MICROPYTHON_REPO
    result["freeze"] = [str(e) for e in entries]
    return result
