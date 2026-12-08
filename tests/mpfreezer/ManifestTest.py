import unittest

from mpfreezer import manifest


class RenderManifestTest(unittest.TestCase):

    def test_EmitsOneFreezeCallPerEntry(self):
        # Arrange — the d1mini freeze list (dirs + a single file)
        entries = ["microdot", "utemplate", "lib/yaml.py", "lib/crypto", "lib/net"]

        # Act
        text = manifest.render_manifest("/build/src", entries)

        # Assert — each entry becomes a freeze(base, entry) call, base pinned to src/
        self.assertIn("freeze('/build/src', 'microdot')", text)
        self.assertIn("freeze('/build/src', 'lib/yaml.py')", text)
        self.assertIn("freeze('/build/src', 'lib/net')", text)
        self.assertEqual(text.count("freeze("), len(entries))

    def test_PreservesEntryOrder(self):
        # Arrange
        entries = ["utemplate", "microdot"]

        # Act
        text = manifest.render_manifest("/src", entries)

        # Assert — order is preserved (utemplate before microdot)
        self.assertLess(text.index("utemplate"), text.index("microdot"))

    def test_CarriesAGeneratedHeaderAndTrailingNewline(self):
        # Act
        text = manifest.render_manifest("/src", ["microdot"])

        # Assert — a do-not-edit header marks it as generated; file ends clean
        self.assertTrue(text.startswith("# GENERATED"))
        self.assertTrue(text.endswith("\n"))

    def test_EmptyList_IsTheStockManifestAndTheMarker(self):
        # Act — `freeze: []`: firmware that freezes nothing of its own
        text = manifest.render_manifest(
            "/src", [], includes=["$(PORT_DIR)/boards/manifest.py"],
            extra=[("/gen", "_frozen.py")])

        # Assert
        self.assertIn("include('$(PORT_DIR)/boards/manifest.py')", text)
        self.assertIn("freeze('/gen', '_frozen.py')", text)
        self.assertNotIn("freeze('/src'", text)

    def test_EmptyList_MarkerListsNothing(self):
        # Act
        namespace = {}
        exec(manifest.marker_source([]), namespace)

        # Assert — the contract still holds: `import _frozen` works, MODULES is []
        self.assertEqual(namespace["MODULES"], [])

    def test_IncludesComeBeforeFreezes(self):
        # Arrange — the build include()s the stock port manifest so _boot.py
        # (a filesystem) survives; our modules must be added *after* it
        # Act
        text = manifest.render_manifest(
            "/project/src", ["microdot"],
            includes=["$(PORT_DIR)/boards/manifest.py"])

        # Assert — an include() line, emitted ahead of our freeze()s
        self.assertIn("include('$(PORT_DIR)/boards/manifest.py')", text)
        self.assertLess(text.index("include("), text.index("freeze("))

    def test_NoIncludes_EmitsNoIncludeLine(self):
        # Act / Assert — the default stays freeze-only (back-compatible)
        text = manifest.render_manifest("/src", ["microdot"])
        self.assertNotIn("include(", text)

    def test_ExtraFreezesFromAnotherBase_AreAppended(self):
        # Arrange — the build appends the _frozen marker from the gen mount
        # Act
        text = manifest.render_manifest(
            "/project/src", ["microdot"], extra=[("/project/gen", "_frozen.py")])

        # Assert — both bases appear, marker last
        self.assertIn("freeze('/project/src', 'microdot')", text)
        self.assertIn("freeze('/project/gen', '_frozen.py')", text)
        self.assertLess(text.index("microdot"), text.index("_frozen.py"))


class MarkerSourceTest(unittest.TestCase):

    def test_ListsEveryFrozenModule(self):
        # Arrange
        entries = ["microdot", "lib/yaml.py", "lib/net"]

        # Act
        text = manifest.marker_source(entries)

        # Assert — a MODULES list the deploy probe reads back
        self.assertIn("MODULES = [", text)
        for entry in entries:
            self.assertIn(repr(entry), text)

    def test_IsValidPythonExposingMODULES(self):
        # Arrange — exec it the way the board's import would surface MODULES
        namespace = {}

        # Act
        exec(manifest.marker_source(["microdot", "lib/net"]), namespace)

        # Assert — round-trips to exactly the frozen list
        self.assertEqual(namespace["MODULES"], ["microdot", "lib/net"])

    def test_RefusesUnfreezableEntry(self):
        # Act / Assert — same validation as the manifest (no stale template cache)
        with self.assertRaises(ValueError):
            manifest.marker_source(["templates/foo_html.py"])


class ValidateEntriesTest(unittest.TestCase):

    def test_AcceptsRelativeFilesAndDirs(self):
        # Act / Assert — the normal case does not raise
        manifest.validate_entries(["microdot", "lib/yaml.py"])

    def test_RejectsTemplatesTree(self):
        # Arrange — templates/ holds on-device caches, not freezable source
        # Act / Assert
        with self.assertRaises(ValueError):
            manifest.validate_entries(["templates/foo_html.py"])

    def test_RejectsBareTemplatesDir(self):
        # Act / Assert
        with self.assertRaises(ValueError):
            manifest.validate_entries(["templates"])

    def test_RejectsAbsolutePath(self):
        # Arrange — entries are relative to src/; an absolute path escapes the base
        # Act / Assert
        with self.assertRaises(ValueError):
            manifest.validate_entries(["/lib/net"])

    def test_RejectsParentEscape(self):
        # Act / Assert — must stay within src/
        with self.assertRaises(ValueError):
            manifest.validate_entries(["../secrets"])

    def test_RejectsNonStringOrBlankEntry(self):
        # Act / Assert
        with self.assertRaises(ValueError):
            manifest.validate_entries([""])
        with self.assertRaises(ValueError):
            manifest.validate_entries([None])


if __name__ == "__main__":
    unittest.main()
