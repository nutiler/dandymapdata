"""Player-facing alternative quality packaging and immutable-copy contracts."""
from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import build_automap_color_editions as builder


class ColorEditionsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="automap-color-release-", dir=ROOT / "tests")
        self.root = Path(self.temp.name)
        self.sources = {}
        for size in (128, 512):
            source = self.root / f"source{size}" / "staging" / builder.NAME
            source.mkdir(parents=True)
            row = {"id": "local-azeroth", "name": "Eastern Kingdoms", "left": 1, "top": 2,
                   "right": 3, "bottom": 4, "zoom": 7, "extension": ".tga",
                   "textureRoot": f"Interface\\AddOns\\{builder.NAME}\\Tiles\\biome-v1\\local-azeroth\\",
                   "tiles": {"7/1/2": True, "7/2/2": False}}
            tile = source / "Tiles/biome-v1/local-azeroth/7/1/2.tga"
            tile.parent.mkdir(parents=True)
            image = Image.new("RGBA", (size, size))
            ImageDraw.Draw(image).rectangle((size // 4, 0, size // 2, size - 1),
                                            fill=(126, 161, 109, 64), outline=(233, 229, 209, 180), width=2)
            image.save(tile, format="TGA", compression=None)
            builder.write_json(source / "coverage.json", {
                "schema": 1, "selected_maps": ["local-azeroth"],
                "source": "private source path", "generator": {"sha256": "audit details"},
                "maps": [{"id": "local-unreviewed", "name": "Unreviewed", "selected": False,
                          "skipped_reason": "Outside reviewed scope", "floor_support": "Unavailable"}]})
            settings = {"tile_size": size, "water_alpha": 32}
            builder.write_json(source / "settings.json", settings)
            manifest = {"schema": 1, "name": builder.NAME, "version": "1.0.0-local.1",
                        "interface": 16001, "tile_size": size, "native_zoom": 7,
                        "asset_revision": "biome-v1", "settings": settings, "maps": [row],
                        "files": [{"path": tile.relative_to(source).as_posix(), "bytes": tile.stat().st_size,
                                   "sha256": builder.digest(tile)}]}
            builder.write_json(source / "manifest.json", manifest)
            self.sources[size] = source

    def tearDown(self):
        self.temp.cleanup()

    def test_both_player_archives_keep_exact_bytes_identity_empty_cells_and_coordinates(self):
        before = {size: builder.snapshot(source.parent.parent) for size, source in self.sources.items()}
        result = builder.build(self.sources[512], self.sources[128], self.root / "release")
        for edition, size in (("128", 128), ("HD512", 512)):
            report = result["editions"][edition]
            stage = Path(report["staging"])
            manifest = builder.read(stage / "manifest.json")
            builder.validate_player_metadata(stage, manifest)
            self.assertEqual(manifest["name"], builder.NAME)
            self.assertEqual(manifest["version"], builder.VERSION)
            self.assertEqual(manifest["tile_size"], size)
            self.assertEqual(manifest["maps"][0]["tiles"], {"7/1/2": True, "7/2/2": False})
            coverage = builder.read(stage / "coverage.json")
            self.assertNotIn("source", coverage)
            self.assertNotIn("generator", coverage)
            self.assertEqual(coverage["unsupported"][0]["reason"], "Outside reviewed scope")
            self.assertIn(f"-{edition}.zip", report["zip"])
            tile = next((stage / "Tiles").rglob("*.tga"))
            self.assertEqual(tile.read_bytes(), next((self.sources[size] / "Tiles").rglob("*.tga")).read_bytes())
            with zipfile.ZipFile(report["zip"]) as archive:
                self.assertEqual(len(archive.namelist()), report["file_count"])
                self.assertEqual(sum(m.file_size for m in archive.infolist()), report["installed_bytes"])
                self.assertTrue(all(n.startswith(builder.NAME + "/") for n in archive.namelist()))
                self.assertFalse(any(n.endswith(".py") or "/audit/" in n or "/previews/" in n for n in archive.namelist()))
                for member in archive.namelist():
                    self.assertEqual(archive.read(member), (stage / member.split("/", 1)[1]).read_bytes())
            toc = (stage / f"{builder.NAME}.toc").read_text()
            self.assertNotIn("SavedVariables", toc)
            self.assertEqual([line for line in toc.splitlines() if line and not line.startswith("#")], ["Data.lua"])
        for size, source in self.sources.items():
            self.assertEqual(before[size], builder.snapshot(source.parent.parent))

    def test_coverage_false_and_geometry_drift_rejected_before_copy(self):
        a = builder.read(self.sources[512] / "manifest.json")
        b = builder.read(self.sources[128] / "manifest.json")
        for key, value in (("left", 0), ("zoom", 6), ("tiles", {"7/1/2": True})):
            drift = copy.deepcopy(b)
            drift["maps"][0][key] = value
            with self.assertRaisesRegex(ValueError, "differs"):
                builder.compare_contract(a, drift)

    def test_altered_source_payload_is_rejected(self):
        tile = next((self.sources[128] / "Tiles").rglob("*.tga"))
        tile.write_bytes(tile.read_bytes() + b"changed")
        with self.assertRaisesRegex(ValueError, "hash or length"):
            builder.build(self.sources[512], self.sources[128], self.root / "release")

    def test_checksum_inventory_detects_mutation(self):
        result = builder.build(self.sources[512], self.sources[128], self.root / "release")
        stage = Path(result["editions"]["128"]["staging"])
        (stage / "README.md").write_text("changed")
        with self.assertRaisesRegex(ValueError, "checksum inventory"):
            builder.validate_player_metadata(stage, builder.read(stage / "manifest.json"))

    def test_existing_colored_build_is_never_overwritten(self):
        output = self.root / "release"
        (output / "colored").mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, "Preserve previous"):
            builder.build(self.sources[512], self.sources[128], output)


if __name__ == "__main__":
    unittest.main()
