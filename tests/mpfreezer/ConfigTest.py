import os
import tempfile
import unittest

from tools.freeze import config as freeze_config


def _write(tmp, name, text):
    path = os.path.join(tmp, name)
    with open(path, "w") as f:
        f.write(text)
    return path


_D1MINI_FREEZER = (
    "id: \"0123456789ab\"\n"
    "freezer:\n"
    "  micropython_ref: v1.28.0\n"
    "  port: esp32\n"
    "  board: ESP32_GENERIC\n"
    "  out: micropython/1.28/OUTHOUSE_ESP32_GENERIC-v1.28.0.bin\n"
    "  freeze:\n"
    "    - microdot\n"
    "    - utemplate\n"
    "    - lib/yaml.py\n"
    "    - lib/crypto\n"
    "    - lib/net\n"
    "server:\n"
    "  active: false\n"
)


class LoadTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="freeze-config-test-")

    def test_ParsesConfigIntoDict(self):
        # Arrange
        path = _write(self.tmp, "d1mini.yaml", _D1MINI_FREEZER)

        # Act
        data = freeze_config.load(path)

        # Assert
        self.assertEqual(data["id"], "0123456789ab")
        self.assertEqual(data["freezer"]["board"], "ESP32_GENERIC")

    def test_EmptyFile_YieldsEmptyDict(self):
        # Arrange
        path = _write(self.tmp, "blank.yaml", "")

        # Act / Assert — no crash, just an empty mapping
        self.assertEqual(freeze_config.load(path), {})


class FreezerTest(unittest.TestCase):

    def test_ReturnsTheBlock(self):
        # Arrange
        config = {"freezer": {"port": "esp32", "freeze": ["microdot"]}}

        # Act
        block = freeze_config.freezer(config)

        # Assert
        self.assertEqual(block["port"], "esp32")

    def test_NoBlock_ReturnsEmptyDict(self):
        # Act / Assert — an ordinary filesystem board
        self.assertEqual(freeze_config.freezer({"id": "x"}), {})

    def test_NonMappingBlock_ReturnsEmptyDict(self):
        # Arrange — a malformed scalar where the block should be
        # Act / Assert
        self.assertEqual(freeze_config.freezer({"freezer": "oops"}), {})


class BuildSpecTest(unittest.TestCase):

    _FULL = {
        "freezer": {
            "micropython_ref": "v1.28.0",
            "port": "esp32",
            "board": "ESP32_GENERIC",
            "image": "docker.io/espressif/idf:v5.5.1",
            "out": "micropython/1.28/OUTHOUSE.bin",
            "freeze": ["microdot", "lib/net"],
        }
    }

    def test_ReturnsTheBlockWhenComplete(self):
        # Act
        spec = freeze_config.build_spec(self._FULL)

        # Assert
        self.assertEqual(spec["board"], "ESP32_GENERIC")
        self.assertEqual(spec["image"], "docker.io/espressif/idf:v5.5.1")
        self.assertEqual(spec["freeze"], ["microdot", "lib/net"])

    def test_MissingImage_RaisesNamingIt(self):
        # Arrange — the esp-idf image is a required coordinate (config-pinned,
        # tied to micropython_ref), so a block without it must fail fast
        block = {"freezer": dict(self._FULL["freezer"])}
        del block["freezer"]["image"]

        # Act / Assert
        with self.assertRaises(ValueError) as caught:
            freeze_config.build_spec(block)
        self.assertIn("image", str(caught.exception))

    def test_NoFreezerBlock_Raises(self):
        # Act / Assert — an ordinary board has nothing to build
        with self.assertRaises(ValueError):
            freeze_config.build_spec({"id": "x"})

    def test_MissingCoordinate_RaisesNamingIt(self):
        # Arrange — drop the board key
        block = {"freezer": dict(self._FULL["freezer"])}
        del block["freezer"]["board"]

        # Act / Assert — fail fast before the long build, naming the gap
        with self.assertRaises(ValueError) as caught:
            freeze_config.build_spec(block)
        self.assertIn("board", str(caught.exception))

    def test_EmptyFreezeList_Raises(self):
        # Arrange
        block = {"freezer": dict(self._FULL["freezer"], freeze=[])}

        # Act / Assert
        with self.assertRaises(ValueError):
            freeze_config.build_spec(block)


if __name__ == "__main__":
    unittest.main()
