"""What the build needs to know about each MicroPython port.

    resolve_image(...)        -> the container image to build in, and how it was chosen
    base_manifest_source(...) -> the manifest lines that include the stock frozen set
    artifact(port)            -> the flashable file the port's build produces
    setup(port)               -> shell lines the build script runs first

The image choice and the per-port images follow mpbuild
(https://github.com/mattytrentini/mpbuild, MIT), which knows which container
each port builds in and reads the esp-idf version from the MicroPython tree
itself. We read the same files, but fetched at the requested ref rather than from
a local checkout, because our build clones MicroPython inside the container.

`fetch(ref, path)` returns the text of a file in the MicroPython repo at *ref*,
or None if there's no such file. `fetch_from_github` is the one network
boundary (`from_repo` points it at a fork on GitHub, and refuses a repo
elsewhere); `read_from_checkout` reads a local tree instead (a cached build reads
its own worktree, so the image matches the tree exactly). Everything else here
is pure and unit-tested with a fake fetch.
"""

import json
import os
import re
import urllib.error
import urllib.request

MICROPYTHON_REPO = "https://github.com/micropython/micropython"
_RAW = "https://raw.githubusercontent.com/{owner}/{name}/{ref}/{path}"

# A URL git understands (scheme://...) or scp-like (host:path, user@host:path).
# Anything else is a path. One letter before the colon is a Windows drive.
_URL = re.compile(r"^(?:[A-Za-z][A-Za-z0-9+.-]*://|[^/\\]{2,}:)")
_GITHUB = re.compile(
    r"^(?:https?://(?:[^@/]+@)?github\.com/|(?:ssh://)?git@github\.com[:/])"
    r"([\w.-]+)/([\w.-]+?)(?:\.git)?/?$")

_ESP_IDF_IMAGE = "docker.io/espressif/idf:{}"
_ARM_IMAGE = "docker.io/micropython/build-micropython-arm:trixie"
_RP2350_RISCV_IMAGE = "docker.io/micropython/build-micropython-rp2350riscv:latest"

# artifact: what ports/<port>/build-*/ holds when the build is done.
# setup: shell lines run before the build (esp32's image needs its IDF env).
# The espressif/idf images ship idf-component-manager 2.4.x, which can't
# resolve esp_hosted 2.7.0's manifest (the P4's WiFi): "Missing required kconfig
# option after retry". 2.5+ can. Upgraded in the throwaway container; offline,
# or where the image's env isn't writable, the build carries on with the
# image's own and only the P4 is known to need more.
_ESP32_COMPONENT_MANAGER = (
    'python -m pip install -q -U "idf-component-manager>=2.5,<3" '
    '|| echo "mpfreezer: couldn\'t upgrade idf-component-manager; using the image\'s" >&2')

_PORTS = {
    "esp32": {"artifact": "firmware.bin",
              "setup": ['. "$IDF_PATH/export.sh"', _ESP32_COMPONENT_MANAGER]},
    "rp2": {"artifact": "firmware.uf2", "setup": []},
}

# The port's own default manifest: what make uses when a board sets none
# (esp32: ports/esp32/CMakeLists.txt; rp2: ports/rp2/CMakeLists.txt).
_PORT_MANIFEST = "$(PORT_DIR)/boards/manifest.py"


class PortError(RuntimeError):
    """A port, board or ref the build doesn't know how to handle."""


def _port(port):
    try:
        return _PORTS[port]
    except KeyError:
        raise PortError("unsupported port {!r} (supported: {})".format(
            port, ", ".join(sorted(_PORTS))))


def artifact(port):
    """The flashable artifact filename the build produces for *port*."""
    return _port(port)["artifact"]


def setup(port):
    """Shell lines the build script runs before building *port*."""
    return list(_port(port)["setup"])


def base_manifest_source(port, board, micropython_dir):
    """Manifest lines including the stock frozen set for *board*, before ours.

    A board that freezes its own extras points MICROPY_FROZEN_MANIFEST at
    `boards/<BOARD>/manifest.py` (all 37 that do, at v1.29.0, e.g.
    RPI_PICO2_W's networking bundle); every other board gets the port's
    `boards/manifest.py`. Our FROZEN_MANIFEST replaces whichever it is, so we
    include it ourselves. Including it is load-bearing: on esp32 it freezes
    _boot.py, which mounts the filesystem.

    The choice is made when the build runs, against the actual checkout at
    *micropython_dir* (the container path): manifests are exec()d as Python,
    so the generated manifest can check for the board's file itself.
    """
    _port(port)
    board_manifest = "{}/ports/{}/boards/{}/manifest.py".format(
        micropython_dir, port, board)
    return [
        "# The stock frozen set: the board's own manifest if it has one, else the port's.",
        "import os",
        "_board_manifest = {!r}".format(board_manifest),
        "include(_board_manifest if os.path.exists(_board_manifest) else {!r})".format(
            _PORT_MANIFEST),
    ]


def idf_from_lockfile(text):
    """The esp-idf version pinned in a ports/esp32/lockfiles/dependencies.lock.*.

    Only the top-level `idf:` component counts (two-space indent, directly under
    `dependencies:`); other components list `- name: idf` with a version range.
    """
    match = re.search(r"^  idf:\n(?:    .*\n)*?    version:\s*'?([\d.]+)'?\s*$",
                      text, re.MULTILINE)
    return "v" + match.group(1) if match else None


def idf_from_ci(text):
    """IDF_NEWEST_VER from .github/workflows/ports_esp32.yml, or None."""
    match = re.search(r"IDF_NEWEST_VER:\s*(?:&\w+\s+)?([\"']?)(v[\d.]+)\1", text)
    return match.group(2) if match else None


def mcu_from_board_json(text):
    """The `mcu` from a board's board.json (esp32, esp32s3, ...), or None."""
    try:
        return json.loads(text).get("mcu") or None
    except (ValueError, AttributeError):
        return None


def resolve_image(port, board, variant, ref, explicit, fetch=None):
    """Return (image, how): the container image to build in, and how it was chosen.

    An *explicit* image always wins. Otherwise esp32 reads the esp-idf version
    MicroPython pins at *ref*: first the board's MCU lockfile, then the newest
    version its CI builds with. rp2 uses MicroPython's ARM build image (or the
    RISC-V one for the RP2350 RISCV variant). Raises PortError, saying to set
    `image:`, when there's nothing to go on.
    """
    if explicit:
        return explicit, "image: as given"
    _port(port)
    if port == "rp2":
        if variant == "RISCV":
            return _RP2350_RISCV_IMAGE, "the rp2 RISCV variant's build image"
        return _ARM_IMAGE, "the rp2 build image"

    fetch = fetch or fetch_from_github
    mcu = esp32_mcu(board, ref, fetch)

    lockfile = "ports/esp32/lockfiles/dependencies.lock.{}".format(mcu)
    version = idf_from_lockfile(fetch(ref, lockfile) or "")
    if version:
        return _ESP_IDF_IMAGE.format(version), "{} at {}".format(lockfile, ref)
    workflow = ".github/workflows/ports_esp32.yml"
    version = idf_from_ci(fetch(ref, workflow) or "")
    if version:
        return _ESP_IDF_IMAGE.format(version), "IDF_NEWEST_VER in {} at {}".format(
            workflow, ref)
    raise PortError(
        "can't tell which esp-idf micropython {} needs (no {} or IDF_NEWEST_VER); "
        "set image: to a fully-qualified esp-idf image".format(ref, lockfile))


def flash_offset_from_board_json(text):
    """The board.json's `deploy_options.flash_offset` as hex ("0x1000", "0x0"), or None.

    MicroPython's own deploy instructions flash firmware.bin there.
    """
    try:
        offset = json.loads(text).get("deploy_options", {}).get("flash_offset")
        return hex(int(str(offset), 0)) if offset is not None else None
    except (ValueError, AttributeError, TypeError):
        return None


def _esp32_board_json(board, ref, fetch):
    board_json = (fetch or fetch_from_github)(
        ref, "ports/esp32/boards/{}/board.json".format(board))
    if board_json is None:
        raise PortError("no esp32 board {!r} at micropython {}".format(board, ref))
    return board_json


def esp32_mcu(board, ref, fetch=None):
    """The MCU an esp32-port *board* is built for (esp32, esp32s3, ...), from its board.json.

    Raises PortError if the board doesn't exist at *ref* or names no mcu.
    """
    mcu = mcu_from_board_json(_esp32_board_json(board, ref, fetch))
    if not mcu:
        raise PortError("ports/esp32/boards/{}/board.json at {} names no mcu".format(
            board, ref))
    return mcu


def esp32_flash_target(board, ref, fetch=None):
    """(mcu, offset) for flashing an esp32-port *board*, both from its board.json.

    *offset* is None if the board.json doesn't say (flash_hint then goes by the
    MCU). Raises PortError like esp32_mcu.
    """
    board_json = _esp32_board_json(board, ref, fetch)
    mcu = mcu_from_board_json(board_json)
    if not mcu:
        raise PortError("ports/esp32/boards/{}/board.json at {} names no mcu".format(
            board, ref))
    return mcu, flash_offset_from_board_json(board_json)


def is_local_repo(repo):
    """Whether a micropython_repo is a path on this machine rather than a URL."""
    return not _URL.match(repo)


def is_ssh_repo(repo):
    """Whether a micropython_repo is fetched over SSH: ssh://, or scp-like host:path."""
    return repo.startswith(("ssh://", "git+ssh://", "ssh+git://")) or (
        bool(_URL.match(repo)) and "://" not in repo)


def github_repo(repo):
    """(owner, name) of a GitHub repo URL (https or ssh), or None for anything else."""
    match = _GITHUB.match(repo.strip())
    return match.groups() if match else None


def from_repo(repo):
    """A fetch(ref, path) that reads *repo* through GitHub without a checkout.

    Only a GitHub repo can be read that way; for anything else the fetch
    raises PortError saying what to do instead.
    """
    found = github_repo(repo)
    if found is None:
        def refuse(ref, path, timeout=None):
            raise PortError(
                "can't read {} from {} without a checkout (only a GitHub repo "
                "can be): set image:, or build from the cache once so the "
                "checkout is there".format(path, repo))
        return refuse
    if found == github_repo(MICROPYTHON_REPO):
        return lambda ref, path, timeout=15: fetch_from_github(ref, path, timeout)
    return lambda ref, path, timeout=15: fetch_from_github(ref, path, timeout, repo=found)


def read_from_checkout(tree):
    """A fetch(ref, path) that reads a MicroPython checkout at *tree* instead of GitHub.

    The ref is ignored: the checkout is whatever it is. Returns None for a
    missing file, like fetch_from_github's 404.
    """
    def fetch(ref, path, timeout=None):
        try:
            with open(os.path.join(tree, path), encoding="utf-8") as f:
                return f.read()
        except (FileNotFoundError, NotADirectoryError):
            return None
    return fetch


def fetch_from_github(ref, path, timeout=15, repo=("micropython", "micropython")):
    """Return the text of *path* in a GitHub repo at *ref*, or None on a 404.

    *repo* is (owner, name), MicroPython's own by default. Any other failure
    (no network, a server error) raises PortError rather than returning None,
    so a flaky connection can't quietly pick the fallback.
    """
    url = _RAW.format(owner=repo[0], name=repo[1], ref=ref, path=path)
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return response.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise PortError("fetching {}: HTTP {}".format(url, e.code))
    except (urllib.error.URLError, OSError) as e:
        raise PortError("fetching {}: {} (set image: to skip this lookup)".format(
            url, getattr(e, "reason", e)))
