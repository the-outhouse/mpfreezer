"""The src-relative modules a board's firmware has frozen into flash.

Deliberately standalone (a parsed config dict in, a tuple out — no file IO, no
yaml) so both sides can share it: the freeze tool reads it to know what to bake
in, and deploy staging reads it to know what to leave *off* the filesystem. A
filesystem module shadows its frozen twin — MicroPython searches sys.path with
the filesystem before `.frozen` — so a staged lib/yaml.py runs instead of the
frozen copy, quietly un-freezing it and wasting the flash. Same shadowing hazard
--mpy handles (cli._remove_shadowing_sources), decided here from config instead of
by walking the device.

See docs/todos/freeze-tool.md.
"""


def frozen_paths(config):
    """Return the `freezer.freeze` entries from a parsed config dict, or ().

    A config with no `freezer:` block (an ordinary non-frozen board) yields (),
    so callers can treat "not frozen" and "froze nothing" alike.
    """
    freezer = (config or {}).get("freezer")
    if not isinstance(freezer, dict):
        return ()
    entries = freezer.get("freeze")
    if not entries:
        return ()
    return tuple(entries)


def resolve_frozen_drop(declared, on_board):
    """Decide which declared-frozen paths are safe to strip from staging.

    *declared* is the config's `freezer.freeze` list; *on_board* is what the
    board's firmware actually froze (Remote.read_frozen_manifest, called only once
    the board is known to be on OUTHOUSE firmware — a stock board is handled by the
    caller before this runs). Returns (to_drop, drift):

    - **to_drop** — declared paths the firmware *does* carry frozen. Only these are
      safe to remove: stripping a path the firmware never froze would leave the
      board unable to import it. This is the fail-safe direction — when in doubt,
      keep the source.
    - **drift** — declared paths the firmware did *not* freeze. The config and the
      flashed image disagree (someone edited the freeze list without reflashing);
      the caller warns and ships them as source rather than dropping them.

    Modules the firmware froze but the config no longer declares are ignored: not
    dropping them just ships redundant source, never a broken import.
    """
    board = set(on_board or ())
    to_drop = tuple(d for d in declared if d in board)
    drift = tuple(d for d in declared if d not in board)
    return to_drop, drift
