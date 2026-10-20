"""Independent contracts for the local biome asset package and archive."""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import struct
import tempfile
import unittest
import zipfile
import zlib

from PIL import Image, ImageDraw


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("biome_packager", ROOT / "tools/package_biome_automap.py")
packager = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(packager)


def lua(value):
    if isinstance(value, dict):
        return "{" + ",".join("[" + lua(k) + "]=" + lua(v) for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "{" + ",".join(lua(v) for v in value) + "}"
    if type(value) is bool:
        return "true" if value else "false"
    return json.dumps(value, ensure_ascii=False)


def file_hashes(pack):
    return {p.relative_to(pack).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in pack.rglob("*") if p.is_file()}


class PackagingTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="dandy-biome-package-test-", dir=ROOT / "tests")
        self.root = Path(self.temporary.name)
        assert self.root.resolve().parent == (ROOT / "tests").resolve()
        self.pack = self.root / "DandyMapAutomapBiomes"
        self.pack.mkdir()
        self.tile_name = "Tiles/biome-v1/local-azeroth/7/1/2.tga"
        self.tile = self.pack / self.tile_name
        self.tile.parent.mkdir(parents=True)
        image = Image.new("RGBA", (512, 512), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        draw.rectangle((32, 32, 479, 479), fill=(132, 156, 98, 88), outline=(241, 239, 222, 192), width=2)
        image.save(self.tile, format="TGA", compression=None)
        self.manifest = {"schema": 1, "name": packager.NAME, "version": "1.0.0-local.1",
                         "interface": 16001, "native_zoom": 7, "tile_size": 512,
                         "asset_revision": "biome-v1", "maps": [
                             {"id": "local-azeroth", "name": "Eastern Kingdoms", "left": 1,
                              "top": 2, "right": 3, "bottom": 4,
                              "textureRoot": "Interface\\AddOns\\DandyMapAutomapBiomes\\Tiles\\biome-v1\\local-azeroth\\",
                              "extension": ".tga", "tiles": {"7/1/2": True, "7/2/2": False}}]}
        toc = ("## Interface: 16001\n"
               "## Title: |cff78d66bDandy|r|cffffff00Map|r Automap Biomes\n"
               "## Category: Dandy Suite\n## Group: DandyMap\n"
               "## IconTexture: Interface\\Icons\\INV_Misc_Flower_02\n"
               "## Version: 1.0.0-local.1\nData.lua\n")
        (self.pack / f"{packager.NAME}.toc").write_text(toc, encoding="utf-8")
        (self.pack / "README.md").write_text("Local biome pack. Runtime integration is separate.\n", encoding="utf-8")
        (self.pack / "settings.json").write_text('{"water_alpha":32}\n', encoding="utf-8")
        self.write_registration()
        self.write_manifest()

    def tearDown(self):
        self.temporary.cleanup()

    def write_registration(self):
        data = {key: self.manifest[key] for key in ("schema", "version", "native_zoom", "tile_size", "asset_revision")}
        if "source_tile_size" in self.manifest:
            data["source_tile_size"] = self.manifest["source_tile_size"]
        data["maps"] = {row["id"]: dict(row, zoom=7) for row in self.manifest["maps"]}
        (self.pack / "Data.lua").write_text(packager.NAME + "=" + lua(data) + "\n", encoding="utf-8")

    def write_manifest(self):
        self.manifest["files"] = [{"path": p.relative_to(self.pack).as_posix(), "bytes": p.stat().st_size,
                                   "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
                                  for p in sorted(self.pack.rglob("*")) if p.is_file() and p.name != "manifest.json"]
        (self.pack / "manifest.json").write_text(json.dumps(self.manifest, indent=2) + "\n", encoding="utf-8")

    def test_packaging_is_exact_deterministic_and_read_only(self):
        before = file_hashes(self.pack)
        first = packager.package(self.pack, self.root / "release1")
        second = packager.package(self.pack, self.root / "release2")
        self.assertEqual(first["sha256"], second["sha256"])
        self.assertEqual(before, file_hashes(self.pack))
        self.assertEqual(first["installed_bytes"], sum(p.stat().st_size for p in self.pack.rglob("*") if p.is_file()))
        self.assertEqual(first["texture_count"], 1)
        self.assertEqual(first["false_tile_count"], 1)
        self.assertGreater(first["alpha_pixels"]["transparent_pixels"], 0)
        self.assertGreater(first["alpha_pixels"]["translucent_pixels"], 0)
        self.assertEqual(first["alpha_pixels"]["opaque_pixels"], 0)
        with zipfile.ZipFile(first["zip"]) as archive:
            for name in before:
                self.assertEqual(archive.read(packager.NAME + "/" + name), (self.pack / name).read_bytes())
        with self.assertRaisesRegex(ValueError, "fresh empty"):
            packager.package(self.pack, self.root / "release1")

    def test_unlisted_and_changed_files_rejected(self):
        (self.pack / "unlisted.txt").write_text("unexpected", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "file set"):
            packager.validate_pack(self.pack)
        (self.pack / "unlisted.txt").unlink()
        (self.pack / "README.md").write_text("changed", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "size/hash"):
            packager.validate_pack(self.pack)

    def test_false_tile_and_coordinate_mismatch_rejected(self):
        self.manifest["maps"][0]["tiles"]["7/1/2"] = False
        self.write_registration()
        self.write_manifest()
        with self.assertRaisesRegex(ValueError, "False tile"):
            packager.validate_pack(self.pack)
        self.manifest["maps"][0]["tiles"] = {"7/4/2": True}
        self.write_registration()
        self.write_manifest()
        with self.assertRaisesRegex(ValueError, "outside native bounds"):
            packager.validate_pack(self.pack)

    def test_lua_and_toc_mismatch_rejected(self):
        registration = self.pack / "Data.lua"
        registration.write_text(registration.read_text().replace('"native_zoom"]=7', '"native_zoom"]=6'), encoding="utf-8")
        self.write_manifest()
        with self.assertRaisesRegex(ValueError, "registration mismatch"):
            packager.validate_pack(self.pack)
        self.write_registration()
        toc = self.pack / f"{packager.NAME}.toc"
        toc.write_text(toc.read_text().replace("## Group: DandyMap", "## Group: DandyMapDev"), encoding="utf-8")
        self.write_manifest()
        with self.assertRaisesRegex(ValueError, "category/group"):
            packager.validate_pack(self.pack)

    def test_dimensions_alpha_header_and_transparent_rgb_rejected(self):
        Image.new("RGBA", (64, 64), (200, 200, 200, 90)).save(self.tile, format="TGA")
        self.write_manifest()
        with self.assertRaisesRegex(ValueError, "dimension"):
            packager.validate_pack(self.pack)
        Image.new("RGBA", (512, 512), (200, 200, 200, 0)).save(self.tile, format="TGA")
        self.write_manifest()
        with self.assertRaisesRegex(ValueError, "Fully clear"):
            packager.validate_pack(self.pack)
        image = Image.new("RGBA", (512, 512), (200, 200, 200, 0))
        image.putpixel((250, 250), (220, 200, 140, 100))
        image.save(self.tile, format="TGA")
        self.write_manifest()
        with self.assertRaisesRegex(ValueError, "Invalid RGB"):
            packager.validate_pack(self.pack)
        raw = bytearray(self.tile.read_bytes())
        raw[17] &= 0xF0
        self.tile.write_bytes(raw)
        self.write_manifest()
        with self.assertRaisesRegex(ValueError, "eight alpha bits"):
            packager.validate_pack(self.pack)

    def test_unsafe_and_duplicate_paths_rejected(self):
        for name in ("../secret", "/absolute", "C:/private", "Tiles\\bad.tga", "Data.lua/../x"):
            with self.assertRaises(ValueError):
                packager.safe_relative(name)
        self.manifest["files"].append(dict(self.manifest["files"][0], path=self.manifest["files"][0]["path"].upper()))
        (self.pack / "manifest.json").write_text(json.dumps(self.manifest), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            packager.validate_pack(self.pack)


class Packaging128Tests(unittest.TestCase):
    def setUp(self):
        self.fixture = PackagingTests()
        self.fixture.setUp()
        self.pack = self.fixture.pack
        self.root = self.fixture.root
        self.manifest = self.fixture.manifest
        self.fixture.tile.unlink()
        self.fixture.tile_name = "Tiles/biome-v1-128/local-azeroth/7/1/2.tga"
        self.fixture.tile = self.pack / self.fixture.tile_name
        self.fixture.tile.parent.mkdir(parents=True)
        image = Image.new("RGBA", (128, 128), (0, 0, 0, 0))
        ImageDraw.Draw(image).rectangle((8, 8, 119, 119), fill=(65, 159, 214, 32),
                                       outline=(242, 240, 225, 190), width=2)
        image.save(self.fixture.tile, format="TGA", compression=None)
        self.manifest.update(version="1.0.0-local.2", tile_size=128, source_tile_size=512,
                             asset_revision="biome-v1-128")
        self.manifest["maps"][0]["textureRoot"] = "Interface\\AddOns\\DandyMapAutomapBiomes\\Tiles\\biome-v1-128\\local-azeroth\\"
        toc = self.pack / f"{packager.NAME}.toc"
        toc.write_text(toc.read_text().replace("1.0.0-local.1", "1.0.0-local.2"), encoding="utf-8")
        self.fixture.write_registration()
        self.fixture.write_manifest()

    def tearDown(self):
        self.fixture.tearDown()

    def test_128_package_registration_alpha_and_exact_archive(self):
        before = file_hashes(self.pack)
        validated = packager.validate_pack(self.pack)
        result = packager.package(self.pack, self.root / "release128")
        self.assertEqual(result["tile_size"], 128)
        self.assertEqual(result["native_zoom"], 7)
        self.assertEqual(result["source_tile_size"], 512)
        self.assertEqual(result["version"], "1.0.0-local.2")
        self.assertEqual(result["false_tile_count"], 1)
        self.assertEqual(result["texture_count"], 1)
        self.assertGreater(result["alpha_pixels"]["transparent_pixels"], 0)
        self.assertGreater(result["alpha_pixels"]["translucent_pixels"], 0)
        self.assertEqual(result["alpha_pixels"]["opaque_pixels"], 0)
        self.assertEqual(before, file_hashes(self.pack))
        packager.verify_archive(Path(result["zip"]), validated)
        with zipfile.ZipFile(result["zip"]) as archive:
            for name in before:
                self.assertEqual(archive.read(packager.NAME + "/" + name), (self.pack / name).read_bytes())
        self.assertFalse((self.pack / "Tiles/biome-v1-128/local-azeroth/7/2/2.tga").exists())

    def test_128_dimensions_are_explicit_and_512_default_remains(self):
        with self.assertRaisesRegex(ValueError, "dimension"):
            packager.validate_texture(self.fixture.tile)
        packager.validate_texture(self.fixture.tile, 128)
        Image.new("RGBA", (512, 512), (65, 159, 214, 32)).save(self.fixture.tile, format="TGA")
        self.fixture.write_manifest()
        with self.assertRaisesRegex(ValueError, "dimension"):
            packager.validate_pack(self.pack)
        self.manifest["tile_size"] = 64
        self.fixture.write_manifest()
        with self.assertRaisesRegex(ValueError, "tile size"):
            packager.validate_pack(self.pack)

    def test_128_clear_cells_and_false_files_are_not_silent_fallbacks(self):
        self.manifest["maps"][0]["tiles"]["7/1/2"] = False
        self.fixture.write_registration()
        self.fixture.write_manifest()
        with self.assertRaisesRegex(ValueError, "False tile"):
            packager.validate_pack(self.pack)
        self.manifest["maps"][0]["tiles"]["7/1/2"] = True
        Image.new("RGBA", (128, 128)).save(self.fixture.tile, format="TGA")
        self.fixture.write_registration()
        self.fixture.write_manifest()
        with self.assertRaisesRegex(ValueError, "Fully clear"):
            packager.validate_pack(self.pack)

    def test_128_registration_cannot_claim_512_texture_resolution(self):
        registration = self.pack / "Data.lua"
        registration.write_text(registration.read_text().replace('["tile_size"]=128', '["tile_size"]=512'), encoding="utf-8")
        self.fixture.write_manifest()
        with self.assertRaisesRegex(ValueError, "registration mismatch: tile_size"):
            packager.validate_pack(self.pack)
        self.fixture.write_registration()
        registration.write_text(registration.read_text().replace('["source_tile_size"]=512', '["source_tile_size"]=128'), encoding="utf-8")
        self.fixture.write_manifest()
        with self.assertRaisesRegex(ValueError, "registration mismatch: source_tile_size"):
            packager.validate_pack(self.pack)

    def test_corrupted_real_128_zip_payload_is_rejected(self):
        validated = packager.validate_pack(self.pack)
        result = packager.package(self.pack, self.root / "corruption-evidence")
        archive_path = Path(result["zip"])
        with zipfile.ZipFile(archive_path) as archive:
            info = archive.getinfo(packager.NAME + "/" + self.fixture.tile_name)
        # Mutate the compressed texture payload, preserving central-directory
        # metadata, so the real archive verifier must catch decompression or CRC.
        with archive_path.open("r+b") as stream:
            stream.seek(info.header_offset + 26)
            name_length, extra_length = struct.unpack("<HH", stream.read(4))
            offset = info.header_offset + 30 + name_length + extra_length + info.compress_size // 2
            stream.seek(offset)
            value = stream.read(1)
            stream.seek(offset)
            stream.write(bytes((value[0] ^ 0x40,)))
        with self.assertRaises((zipfile.BadZipFile, zlib.error, ValueError)):
            packager.verify_archive(archive_path, validated)


if __name__ == "__main__":
    unittest.main()
