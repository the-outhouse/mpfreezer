"""mpfreezer: build MicroPython firmware with your modules frozen in, in a container.

    from mpfreezer import build_firmware
    build_firmware("freeze.yaml", {"micropython_ref": "v1.29.0"}, manifest_only=True)

The command line is `mpfreezer build` (cli.py). Every image it builds also
freezes a `_frozen` module whose MODULES lists the frozen entries; see the README.
"""

__version__ = "0.1.0"


def build_firmware(*args, **kwargs):
    """Build (or describe) the firmware a spec declares; see cli.build_firmware."""
    from .cli import build_firmware as _build
    return _build(*args, **kwargs)
