"""Preview provenance checks: archived pixels must be the packaged pixels."""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

import numpy as np
from PIL import Image


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("biome_preview_provenance_tests", ROOT / "tools/preview_biome_pack.py")
preview = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(preview)


class PreviewProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="dandy-biome-preview-test-", dir=ROOT / "tests")
        self.root = Path(self.temporary.name)
        self.pack = self.root / "DandyMapAutomapBiomes"
        self.pack.mkdir()
        self.relative = "Tiles/biome-v1/local-azeroth/7/1/2.tga"
        self.tile = self.pack / self.relative
        self.tile.parent.mkdir(parents=True)
        Image.new("RGBA", (512, 512), (65, 159, 214, 32)).save(self.tile, format="TGA", compression=None)
        raw = self.tile.read_bytes()
        self.manifest = {"name": "DandyMapAutomapBiomes", "native_zoom": 7, "tile_size": 512,
                         "asset_revision": "biome-v1", "maps": [{"id": "local-azeroth",
                         "tiles": {"7/1/2": True, "7/2/2": False}}],
                         "files": [{"path": self.relative, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}]}
        (self.pack / "manifest.json").write_text(json.dumps(self.manifest), encoding="utf-8")
        self.archive = self.root / "pack.zip"

    def tearDown(self):
        self.temporary.cleanup()

    def archive_pack(self, texture=None):
        with zipfile.ZipFile(self.archive, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("DandyMapAutomapBiomes/manifest.json", (self.pack / "manifest.json").read_bytes())
            archive.writestr("DandyMapAutomapBiomes/" + self.relative,
                             self.tile.read_bytes() if texture is None else texture)

    def test_zip_preview_uses_identical_encoded_and_decoded_packaged_texture(self):
        self.archive_pack()
        reader = preview.PackReader(self.pack, self.archive)
        try:
            image = reader.read("local-azeroth", 1, 2)
            self.assertTrue(np.all(np.asarray(image) == (65, 159, 214, 32)))
            self.assertTrue(reader.records[self.relative]["archive_staging_bytes_equal"])
            self.assertTrue(reader.records[self.relative]["archive_staging_pixels_equal"])
            self.assertEqual(reader.records[self.relative]["sha256"], self.manifest["files"][0]["sha256"])
        finally:
            reader.close()

    def test_changed_archive_bytes_cannot_masquerade_as_staged_preview(self):
        self.archive_pack(self.tile.read_bytes() + b"unexpected archive difference")
        reader = preview.PackReader(self.pack, self.archive)
        try:
            with self.assertRaisesRegex(ValueError, "staging bytes"):
                reader.read("local-azeroth", 1, 2)
        finally:
            reader.close()

    def test_changed_staging_fails_its_manifest_hash(self):
        raw = bytearray(self.tile.read_bytes())
        raw[18] ^= 1
        self.tile.write_bytes(raw)
        reader = preview.PackReader(self.pack, None)
        try:
            with self.assertRaisesRegex(ValueError, "differs from manifest"):
                reader.read("local-azeroth", 1, 2)
        finally:
            reader.close()

    def test_explicit_clear_tile_stays_transparent_without_physical_texture(self):
        reader = preview.PackReader(self.pack, None)
        try:
            image = reader.read("local-azeroth", 2, 2)
            self.assertEqual(image.size, (512, 512))
            self.assertTrue(np.all(np.asarray(image) == 0))
            self.assertEqual(reader.records, {})
        finally:
            reader.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
