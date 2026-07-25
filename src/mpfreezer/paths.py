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
