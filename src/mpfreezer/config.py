"""Read the `freezer:` block from a board's config yaml.

The block declares a custom firmware build: its coordinates (`micropython_ref`,
`port`, `board`, `out`) and the `freeze:` payload (src-relative module paths baked
into flash). Parsed with PyYAML on the host — the freeze tool never runs
on-device — rather than the regex line-reader tools/deploy/config.py uses for
`id:`/`trust_key:`, because the block is nested and needs a real parse.

See docs/todos/freeze-tool.md.
"""

import yaml


def load(path):
    """Parse a config yaml into a dict (empty dict for an empty/non-mapping file)."""
    with open(path) as f:
        data = yaml.safe_load(f)
    return data if isinstance(data, dict) else {}


def freezer(config):
    """Return the `freezer:` block from a parsed config dict, or {} if absent.

    A board with no `freezer:` block is an ordinary filesystem board — {} lets
    callers treat "no block" and "empty block" the same.
    """
    block = (config or {}).get("freezer")
    return block if isinstance(block, dict) else {}


# Build coordinates a firmware build cannot proceed without. The `freeze:` payload
# is checked separately (its own message) since an empty list is a distinct
# mistake from a missing coordinate.
_REQUIRED = ("micropython_ref", "port", "board", "out")


def build_spec(config):
    """Validate and return the `freezer:` block as a build spec.

    Fails fast — before the (long) container build — naming any missing required
    key or an empty `freeze:` list, so a half-written block is caught at the CLI
    rather than deep inside make. Returns the block dict unchanged on success.
    """
    block = freezer(config)
    if not block:
        raise ValueError("config has no freezer: block to build from")
    missing = [k for k in _REQUIRED if not block.get(k)]
    if missing:
        raise ValueError(
            "freezer: block is missing required key(s): " + ", ".join(missing))
    if not block.get("freeze"):
        raise ValueError("freezer.freeze is empty — nothing to freeze")
    return block
