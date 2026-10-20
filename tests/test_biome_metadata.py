"""Metadata finalization preserves renderer bytes and locks reference provenance."""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import unittest

from PIL import Image


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import finalize_biome_metadata as finalizer
import package_biome_automap as packager

SPEC = importlib.util.spec_from_file_location("biome_fixture", ROOT / "tests/test_biome_packaging.py")
fixture = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(fixture)


class MetadataTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture.PackagingTests()
        self.fixture.setUp()
        self.pack = self.fixture.pack
        self.reference = self.fixture.root / "approved.png"
        Image.new("RGBA", (16, 12), (65, 159, 214, 32)).save(self.reference)
        self.settings = self.fixture.root / "approved-settings.json"
        self.settings.write_text('{"water_fill_opacity":0.1255}\n', encoding="utf-8")

    def tearDown(self):
        self.fixture.tearDown()

    def test_finalization_preserves_art_and_locks_exact_approved_bytes(self):
        original = fixture.file_hashes(self.pack)
        result = finalizer.finalize(self.pack, self.reference, self.settings)
        after = fixture.file_hashes(self.pack)
        for name, digest in original.items():
            if name != "manifest.json":
                self.assertEqual(after[name], digest)
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["texture_count"], 1)
        self.assertEqual(result["approved_reference"]["sha256"], hashlib.sha256(self.reference.read_bytes()).hexdigest())
        self.assertEqual(result["approved_settings"]["sha256"], hashlib.sha256(self.settings.read_bytes()).hexdigest())
        self.assertEqual(json.loads((self.pack / "curseforge-relations.json").read_text()), finalizer.RELATIONS)
        validated = packager.validate_pack(self.pack)
        self.assertEqual(validated["manifest"]["provenance"]["metadata_finalization"]["tool_sha256"],
                         result["finalizer_sha256"])
        packaged = packager.package(self.pack, self.fixture.root / "final-release")
        self.assertEqual(packaged["texture_count"], 1)
        with self.assertRaisesRegex(ValueError, "Already finalized"):
            finalizer.finalize(self.pack, self.reference, self.settings)

    def test_changed_frozen_texture_is_rejected_before_metadata_writes(self):
        with self.fixture.tile.open("ab") as stream:
            stream.write(b"unexpected change")
        with self.assertRaisesRegex(ValueError, "size/hash"):
            finalizer.finalize(self.pack, self.reference, self.settings)
        self.assertFalse((self.pack / "curseforge-relations.json").exists())

    def test_conflicting_relations_are_rejected(self):
        (self.pack / "curseforge-relations.json").write_text(
            '{"schemaVersion":1,"addon":"DandyMapAutomapBiomes","projects":[{"slug":"guessed"}]}', encoding="utf-8")
        self.fixture.write_manifest()
        with self.assertRaisesRegex(ValueError, "empty project list"):
            finalizer.finalize(self.pack, self.reference, self.settings)

    def test_tampered_reference_provenance_and_settings_are_rejected(self):
        finalizer.finalize(self.pack, self.reference, self.settings)
        manifest_path = self.pack / "manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["provenance"]["metadata_finalization"]["approved_reference"]["sha256"] = "0" * 64
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "differs from manifest"):
            packager.validate_pack(self.pack)

    def test_invalid_approved_inputs_leave_staging_untouched(self):
        before = fixture.file_hashes(self.pack)
        Image.new("RGB", (16, 12)).save(self.reference)
        with self.assertRaisesRegex(ValueError, "RGBA"):
            finalizer.finalize(self.pack, self.reference, self.settings)
        self.assertEqual(fixture.file_hashes(self.pack), before)
        Image.new("RGBA", (16, 12)).save(self.reference)
        self.settings.write_text("not json", encoding="utf-8")
        with self.assertRaises(json.JSONDecodeError):
            finalizer.finalize(self.pack, self.reference, self.settings)
        self.assertEqual(fixture.file_hashes(self.pack), before)


if __name__ == "__main__":
    unittest.main()
