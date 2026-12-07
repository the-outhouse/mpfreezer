"""The REPL banner a built image prints, found in the image itself.

    image_bytes(data)  -> the bytes to search: a .bin as it is, a .uf2's payloads joined
    find(data)         -> Banner(version, machine, help), or None
    report(...)        -> the lines to print after a build, with a warning if it's too long

MicroPython prints `MicroPython <tag> on <date>; <board> with <mcu>`, `\\r\\n`,
`Type "help()" for more information.\\r\\n` and `>>> ` after a reset
(`shared/runtime/pyexec.c`, `py/mpconfig.h`). The compiler joins each half into
one string literal, so the image holds `MicroPython v1.29.0 on 2026-12-04` and
`; Generic ESP32 module with ESP32` whole. The two halves are also what
`os.uname()` reports as `version` (without `MicroPython `) and `machine`
(without `; `).

Why the length matters: a CP2102 USB-serial bridge (or Linux's cp210x driver)
replays data over and over when more than 130 bytes arrive while the port is
closed, and mpremote closes the port right after its final Ctrl-B, so the
banner arrives on a closed port. Only esp32 and esp32s2 boards have such a
bridge; native USB consoles aren't affected. See docs/todos/fork-builds.md.

Pure: tested against small fake images.
"""

import collections
import re
import struct

# More than this many bytes on a closed CP2102 port can hang mpremote (measured
# by mpexec: 129 and 126 passed, 135 hung).
LIMIT = 130

# The MCUs whose boards have a USB-serial bridge rather than native USB.
BRIDGED_MCUS = ("esp32", "esp32s2")

_HELP = b'Type "help()" for more information.'
_PROMPT = ">>> "

_RELEASE = re.compile(r"^v\d+\.\d+(\.\d+)?$")
_VERSION = re.compile(rb"MicroPython ([\x21-\x7e]+ on \d{4}-\d{2}-\d{2})\x00")
_MACHINE = re.compile(rb"; ([\x20-\x7e]+? with [\x20-\x7e]+?)\x00")

# UF2: 512-byte blocks, each with a 32-byte header and up to 476 bytes of payload.
_UF2_MAGIC = (0x0A324655, 0x9E5D5157)
_UF2_NOT_MAIN_FLASH = 0x00000001

Banner = collections.namedtuple("Banner", "version machine help")
Banner.__doc__ = """*version* is `<tag> on <date>`, *machine* `<board> with <mcu>`;
*help* is whether the image holds the help line."""


def image_bytes(data):
    """The bytes to search: a .uf2's payloads joined in order, anything else as it is.

    A string can straddle two UF2 blocks, so the payloads are joined first.
    """
    if len(data) < 512 or len(data) % 512:
        return data
    payloads = []
    for offset in range(0, len(data), 512):
        block = data[offset:offset + 512]
        magic0, magic1, flags, addr, size = struct.unpack_from("<5I", block)
        if (magic0, magic1) != _UF2_MAGIC:
            return data
        if not flags & _UF2_NOT_MAIN_FLASH:
            payloads.append((addr, block[32:32 + min(size, 476)]))
    return b"".join(payload for _, payload in sorted(payloads))


def find(data):
    """The banner in an image's bytes (image_bytes first for a .uf2), or None.

    The machine half nearest the version half is taken, in case some other
    string looks like one.
    """
    version = _VERSION.search(data)
    if not version:
        return None
    machines = list(_MACHINE.finditer(data))
    if not machines:
        return None
    machine = min(machines, key=lambda m: abs(m.start() - version.start()))
    return Banner(version.group(1).decode("ascii"), machine.group(1).decode("ascii"),
                  _HELP in data)


def text(banner):
    """What the board sends after a reset, from the banner to the prompt."""
    lines = "MicroPython {}; {}\r\n".format(banner.version, banner.machine)
    if banner.help:
        lines += _HELP.decode("ascii") + "\r\n"
    return lines + _PROMPT


def report(data, mcu=None):
    """The lines to print about the banner of the image *data*.

    Warns above LIMIT only for an MCU in BRIDGED_MCUS. The warning points at
    the tag, which is what mpfreezer controls; the board and MCU names come
    from the board and variant, and a library may read them.
    """
    banner = find(image_bytes(data))
    if banner is None:
        return ["Couldn't find the REPL banner in the image."]
    length = len(text(banner).encode("ascii"))
    lines = [
        "Banner ({} bytes to the prompt): MicroPython {}; {}".format(
            length, banner.version, banner.machine),
        "os.uname().machine: " + banner.machine,
    ]
    if length > LIMIT and mcu in BRIDGED_MCUS:
        tag = banner.version.rsplit(" on ", 1)[0]
        if _RELEASE.match(tag):
            fix = "The tag ({}) is as short as it gets".format(tag)
        else:
            fix = ("The tag ({}) is the part mpfreezer can shorten: build a release "
                   "tag, from a clean tree".format(tag))
        lines.append(
            "Warning: that's more than {} bytes. An {} board's USB-serial bridge "
            "(a CP2102, say) can replay it and hang mpremote. {}. The board and "
            "MCU names come from the board and variant.".format(LIMIT, mcu, fix))
    return lines
