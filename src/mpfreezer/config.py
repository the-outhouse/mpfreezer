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
