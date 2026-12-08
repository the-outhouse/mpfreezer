import os
import tempfile
import unittest

from mpfreezer import config as freeze_config


def _write(tmp, name, text):
    path = os.path.join(tmp, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)
    return path


_D1MINI = (
    "id: \"0123456789ab\"\n"
    "freezer:\n"
    "  micropython_ref: v1.28.0\n"
    "  port: esp32\n"
    "  board: ESP32_GENERIC\n"
    "  out: micropython/1.28/OUTHOUSE_ESP32_GENERIC-v1.28.0.bin\n"
    "  freeze:\n"
    "    - microdot\n"
    "    - lib\n"
    "server:\n"
    "  active: false\n"
)


class SectionTextTest(unittest.TestCase):

    def test_SlicesFromFreezerToTheNextRootKey(self):
        # Act
        text, first_line = freeze_config.section_text(_D1MINI)

        # Assert
        self.assertTrue(text.startswith("freezer:\n"))
        self.assertNotIn("server:", text)
        self.assertNotIn("id:", text)
        self.assertEqual(first_line, 2)

    def test_BlockAtEndOfFile_RunsToTheEnd(self):
        # Arrange
        source = "id: x\nfreezer:\n  port: esp32\n"

        # Act
        text, _ = freeze_config.section_text(source)

        # Assert
        self.assertEqual(text, "freezer:\n  port: esp32\n")

    def test_ColumnZeroComment_DoesNotEndTheBlock(self):
        # Arrange
        source = "freezer:\n  port: esp32\n# a note\n  board: X\nnext: 1\n"

        # Act
        text, _ = freeze_config.section_text(source)

        # Assert
        self.assertIn("board: X", text)
        self.assertNotIn("next:", text)

    def test_TrailingCommentOnTheKey_IsAccepted(self):
        # Arrange
        source = "freezer:   # build spec\n  port: esp32\n"

        # Act
        text, _ = freeze_config.section_text(source)

        # Assert
        self.assertIn("port: esp32", text)

    def test_NestedFreezerKey_IsNotARootSection(self):
        # Arrange
        source = "other:\n  freezer:\n    port: esp32\n"

        # Act
        result = freeze_config.section_text(source)

        # Assert
        self.assertIsNone(result)

    def test_NoBlock_ReturnsNone(self):
        # Act
        result = freeze_config.section_text("id: x\n")

        # Assert
        self.assertIsNone(result)

    def test_TwoRootBlocks_Raise(self):
        # Arrange
        source = "freezer:\n  port: a\nfreezer:\n  port: b\n"

        # Act / Assert
        with self.assertRaises(ValueError) as caught:
            freeze_config.section_text(source)
        self.assertIn("line 3", str(caught.exception))


class LoadTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="freeze-config-test-")

    def test_ReturnsTheBlockOnly(self):
        # Arrange
        path = _write(self.tmp, "d1mini.yaml", _D1MINI)

        # Act
        block = freeze_config.load(path)

        # Assert
        self.assertEqual(block["board"], "ESP32_GENERIC")
        self.assertEqual(block["freeze"], ["microdot", "lib"])
        self.assertNotIn("id", block)

    def test_RestOfTheFileIsNotParsed(self):
        # Arrange — misaligned YAML outside the block would make mpyaml raise
        path = _write(self.tmp, "x.yaml",
                      "freezer:\n  port: esp32\nbroken:\n  a: 1\n b: 2\n")

        # Act
        block = freeze_config.load(path)

        # Assert
        self.assertEqual(block, {"port": "esp32"})

    def test_DottedRef_StaysAString(self):
        # Arrange — PyYAML would make 1.28 a float; mpyaml has no floats
        path = _write(self.tmp, "x.yaml", "freezer:\n  micropython_ref: 1.28\n")

        # Act
        block = freeze_config.load(path)

        # Assert
        self.assertEqual(block["micropython_ref"], "1.28")

    def test_NoBlock_ReturnsEmptyDict(self):
        # Arrange
        path = _write(self.tmp, "plain.yaml", "id: x\n")

        # Act
        block = freeze_config.load(path)

        # Assert
        self.assertEqual(block, {})

    def test_EmptyBlock_ReturnsEmptyDict(self):
        # Arrange
        path = _write(self.tmp, "x.yaml", "freezer:\nid: x\n")

        # Act
        block = freeze_config.load(path)

        # Assert
        self.assertEqual(block, {})

    def test_ScalarBlock_Raises(self):
        # Arrange
        path = _write(self.tmp, "x.yaml", "freezer: oops\n")

        # Act / Assert
        with self.assertRaises(ValueError) as caught:
            freeze_config.load(path)
        self.assertIn("mapping", str(caught.exception))

    def test_ParseError_NamesTheLineInTheFile(self):
        # Arrange — the bad line is line 4 of the file, line 3 of the section
        path = _write(self.tmp, "x.yaml", "id: x\nfreezer:\n  port: esp32\n   board: X\n")

        # Act / Assert
        with self.assertRaises(ValueError) as caught:
            freeze_config.load(path)
        self.assertIn("line 4", str(caught.exception))


class ResolveTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="freeze-resolve-test-")
        self.cwd = os.path.join(self.tmp, "cwd")
        self.configs = os.path.join(self.tmp, "configs")

    def _file(self, text):
        return _write(self.tmp, os.path.join("configs", "board.yaml"), text)

    def test_FilePaths_AreRelativeToTheYamlFile(self):
        # Arrange
        path = self._file("freezer:\n  root: ../src\n  out: fw/x.bin\n")

        # Act
        spec = freeze_config.resolve(path, cwd=self.cwd)

        # Assert
        self.assertEqual(spec["root"], os.path.join(self.tmp, "src"))
        self.assertEqual(spec["out"], os.path.join(self.configs, "fw", "x.bin"))

    def test_RepoPathInTheFile_IsRelativeToTheYamlFile(self):
        # Arrange
        path = self._file("freezer:\n  micropython_repo: ../mp\n")

        # Act
        spec = freeze_config.resolve(path, cwd=self.cwd)

        # Assert
        self.assertEqual(spec["micropython_repo"], os.path.join(self.tmp, "mp"))

    def test_RepoUrl_IsKeptAsItIs(self):
        # Arrange
        path = self._file("freezer:\n  micropython_repo: https://github.com/example/mp\n")

        # Act
        spec = freeze_config.resolve(path, cwd=self.cwd)

        # Assert
        self.assertEqual(spec["micropython_repo"], "https://github.com/example/mp")

    def test_RepoPathOverride_IsRelativeToTheCurrentDirectory(self):
        # Act
        spec = freeze_config.resolve(None, {"micropython_repo": "mp"}, cwd=self.cwd)

        # Assert
        self.assertEqual(spec["micropython_repo"], os.path.join(self.cwd, "mp"))

    def test_NoRoot_DefaultsToTheYamlDirectory(self):
        # Arrange
        path = self._file("freezer:\n  port: esp32\n")

        # Act
        spec = freeze_config.resolve(path, cwd=self.cwd)

        # Assert
        self.assertEqual(spec["root"], self.configs)

    def test_NoFile_RootDefaultsToTheCurrentDirectory(self):
        # Act
        spec = freeze_config.resolve(None, {"port": "esp32"}, cwd=self.cwd)

        # Assert
        self.assertEqual(spec["root"], self.cwd)
        self.assertEqual(spec["port"], "esp32")

    def test_OverridePaths_AreRelativeToTheCurrentDirectory(self):
        # Arrange
        path = self._file("freezer:\n  root: ../src\n  out: fw/x.bin\n")

        # Act
        spec = freeze_config.resolve(
            path, {"root": "tree", "out": "o/y.bin"}, cwd=self.cwd)

        # Assert
        self.assertEqual(spec["root"], os.path.join(self.cwd, "tree"))
        self.assertEqual(spec["out"], os.path.join(self.cwd, "o", "y.bin"))

    def test_AbsolutePaths_AreKept(self):
        # Arrange
        staged = os.path.join(self.tmp, "staged")
        path = self._file("freezer:\n  root: ../src\n")

        # Act
        spec = freeze_config.resolve(path, {"root": staged}, cwd=self.cwd)

        # Assert
        self.assertEqual(spec["root"], staged)

    def test_OverrideScalars_ReplaceTheFile(self):
        # Arrange
        path = self._file("freezer:\n  micropython_ref: v1.28.0\n  board: A\n")

        # Act
        spec = freeze_config.resolve(path, {"micropython_ref": "v1.28.1"}, cwd=self.cwd)

        # Assert
        self.assertEqual(spec["micropython_ref"], "v1.28.1")
        self.assertEqual(spec["board"], "A")

    def test_OverrideFreeze_ReplacesTheListRatherThanAdding(self):
        # Arrange
        path = self._file("freezer:\n  freeze:\n    - microdot\n    - lib\n")

        # Act
        spec = freeze_config.resolve(path, {"freeze": ("lib/net",)}, cwd=self.cwd)

        # Assert
        self.assertEqual(spec["freeze"], ["lib/net"])

    def test_NoneAndEmptyOverrides_AreIgnored(self):
        # Arrange — click passes None for unset options and () for an unused --freeze
        path = self._file("freezer:\n  board: A\n  freeze:\n    - lib\n")

        # Act
        spec = freeze_config.resolve(path, {"board": None, "freeze": ()}, cwd=self.cwd)

        # Assert
        self.assertEqual(spec["board"], "A")
        self.assertEqual(spec["freeze"], ["lib"])


class BuildSpecTest(unittest.TestCase):

    _FULL = {
        "micropython_ref": "v1.28.0",
        "port": "esp32",
        "board": "ESP32_GENERIC",
        "image": "docker.io/espressif/idf:v5.5.1",
        "root": "/abs/src",
        "out": "/abs/micropython/1.28/OUTHOUSE.bin",
        "freeze": ["microdot", "lib/net"],
    }

    def _without(self, key):
        spec = dict(self._FULL)
        del spec[key]
        return spec

    def test_ReturnsTheSpecWhenComplete(self):
        # Act
        spec = freeze_config.build_spec(dict(self._FULL))

        # Assert
        self.assertEqual(spec["board"], "ESP32_GENERIC")
        self.assertEqual(spec["freeze"], ["microdot", "lib/net"])
        self.assertIsNone(spec["variant"])
        self.assertEqual(spec["micropython_repo"],
                         "https://github.com/micropython/micropython")

    def test_KeepsARepo(self):
        # Act
        spec = freeze_config.build_spec(
            dict(self._FULL, micropython_repo="https://github.com/example/mp"))

        # Assert
        self.assertEqual(spec["micropython_repo"], "https://github.com/example/mp")

    def test_ImageIsOptional(self):
        # Arrange — ports.resolve_image picks one for the port and ref
        spec = dict(self._FULL)
        del spec["image"]

        # Act
        result = freeze_config.build_spec(spec)

        # Assert
        self.assertIsNone(result.get("image"))

    def test_KeepsAVariant(self):
        # Act
        spec = freeze_config.build_spec(dict(self._FULL, variant="SPIRAM"))

        # Assert
        self.assertEqual(spec["variant"], "SPIRAM")

    def test_NumericCoordinate_BecomesAString(self):
        # Arrange — `micropython_ref: 2` parses as an int
        spec = dict(self._FULL, micropython_ref=2)

        # Act
        result = freeze_config.build_spec(spec)

        # Assert
        self.assertEqual(result["micropython_ref"], "2")

    def test_MissingCoordinate_RaisesNamingIt(self):
        # Act / Assert — fail fast before the long build, naming the gap
        for key in ("micropython_ref", "port", "board", "out"):
            with self.subTest(key=key):
                with self.assertRaises(ValueError) as caught:
                    freeze_config.build_spec(self._without(key))
                self.assertIn(key, str(caught.exception))

    def test_NothingAtAll_RaisesNamingEveryGap(self):
        # Act
        with self.assertRaises(ValueError) as caught:
            freeze_config.build_spec({"root": "/abs"})

        # Assert
        self.assertIn("micropython_ref", str(caught.exception))
        self.assertIn("out", str(caught.exception))

    def test_EmptyFreezeList_IsAllowed(self):
        # Act — `freeze: []`: an image with nothing of the project's frozen
        result = freeze_config.build_spec(dict(self._FULL, freeze=[]))

        # Assert
        self.assertEqual(result["freeze"], [])

    def test_MissingFreeze_Raises(self):
        # Arrange — a forgotten key isn't taken as `freeze: []`
        spec = dict(self._FULL)
        del spec["freeze"]

        # Act / Assert
        with self.assertRaises(ValueError) as caught:
            freeze_config.build_spec(spec)
        self.assertIn("freeze: []", str(caught.exception))

    def test_ScalarFreeze_Raises(self):
        # Arrange — `freeze: lib` instead of a list
        spec = dict(self._FULL, freeze="lib")

        # Act / Assert
        with self.assertRaises(ValueError) as caught:
            freeze_config.build_spec(spec)
        self.assertIn("list", str(caught.exception))

    def test_UnknownKey_Raises(self):
        # Arrange — a typo would otherwise be silently ignored
        spec = dict(self._FULL, micropyton_ref="v1.29.0")

        # Act / Assert
        with self.assertRaises(ValueError) as caught:
            freeze_config.build_spec(spec)
        self.assertIn("micropyton_ref", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
