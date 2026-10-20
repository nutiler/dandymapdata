"""Independent semantic contracts for the selected 128-pixel addon library."""
from __future__ import annotations

import copy
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest

from PIL import Image


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("selected_biome_validation_tests", ROOT / "tools/validate_biome_resolution_pack.py")
validator = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(validator)


def lua(value):
    if isinstance(value, dict):
        return "{" + ",".join("[" + lua(key) + "]=" + lua(item) for key, item in value.items()) + "}"
    if type(value) is bool:
        return "true" if value else "false"
    return json.dumps(value)


def fixture():
    row = {"id": "local-azeroth", "name": "Original native map", "left": 1, "top": 2,
           "right": 3, "bottom": 3, "zoom": 7, "tiles": {"7/1/2": True, "7/2/2": False},
           "textureRoot": "Interface\\AddOns\\DandyMapAutomapBiomes\\Tiles\\biome-v1\\local-azeroth\\", "extension": ".tga"}
    master = {"maps": [row]}
    variant = copy.deepcopy(master)
    selected = {"schema": 1, "version": validator.VERSION, "native_zoom": 7,
                "tile_size": 128, "source_tile_size": 512, "asset_revision": validator.REVISION,
                "maps": [copy.deepcopy(row)]}
    selected["maps"][0]["textureRoot"] = row["textureRoot"].replace("biome-v1", validator.REVISION)
    return master, variant, selected


class SelectedResolutionContractsTests(unittest.TestCase):
    def test_smaller_art_retains_native_zoom_and_explicit_clear_coordinates(self):
        master, variant, selected = fixture()
        report = validator.validate_map_contract(master, variant, selected)
        self.assertEqual(report["true_textures"], 1)
        self.assertEqual(report["explicit_false_tiles"], 1)
        self.assertEqual(report["neighbor_coordinate_pairs"], 1)
        self.assertEqual(report["texel_world_roundtrips"], 50)

    def test_metadata_changes_cannot_silently_reposition_or_reveal_a_tile(self):
        for mutation in ("bounds", "name", "zoom", "false", "missing", "oldpath"):
            with self.subTest(mutation=mutation):
                master, variant, selected = fixture()
                row = selected["maps"][0]
                if mutation == "bounds": row["left"] = 0
                elif mutation == "name": row["name"] = "Changed name"
                elif mutation == "zoom": row["zoom"] = 5
                elif mutation == "false": row["tiles"]["7/2/2"] = True
                elif mutation == "missing": del row["tiles"]["7/2/2"]
                elif mutation == "oldpath": row["textureRoot"] = master["maps"][0]["textureRoot"]
                with self.assertRaises(ValueError):
                    validator.validate_map_contract(master, variant, selected)

    def test_only_declared_resolution_settings_can_change(self):
        master = {"tile_size": 512, "source_halo": 384, "palette": {"green": [166, 200, 136, 161]},
                  "water": {"rgb": [65, 159, 214], "fill_alpha": 32},
                  "road": {"center": [204, 169, 117, 220]}}
        selected = copy.deepcopy(master)
        selected.update(tile_size=128, source_tile_size=512,
                        resolution_reduction={"factor": 4, "neighbor_halo_source_pixels": 32})
        self.assertTrue(validator.validate_settings(master, selected)["approved_settings_unchanged"])
        selected["water"]["fill_alpha"] = 80
        with self.assertRaisesRegex(ValueError, "style settings changed"):
            validator.validate_settings(master, selected)

    def test_tga_requires_real_128_rgba_and_clean_transparent_rgb(self):
        for size, color, passes in ((128, (65, 159, 214, 32), True),
                                    (64, (65, 159, 214, 32), False),
                                    (128, (255, 255, 0, 0), False)):
            with self.subTest(size=size, color=color):
                stream = io.BytesIO()
                Image.new("RGBA", (size, size), color).save(stream, format="TGA", compression=None)
                if passes:
                    self.assertEqual(validator.validate_tga(stream.getvalue(), "fixture.tga")["translucent_pixels"], 128 * 128)
                else:
                    with self.assertRaises(ValueError):
                        validator.validate_tga(stream.getvalue(), "fixture.tga")


class RegistrationIsolationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="dandy-biome-resolution-test-", dir=ROOT / "tests")
        self.pack = Path(self.temporary.name)
        _, _, self.manifest = fixture()
        self.registration = {key: self.manifest[key] for key in
                             ("schema", "version", "native_zoom", "tile_size", "source_tile_size", "asset_revision")}
        self.registration["maps"] = {row["id"]: row for row in self.manifest["maps"]}
        self.write_registration()

    def tearDown(self):
        self.temporary.cleanup()

    def write_registration(self, suffix=""):
        (self.pack / "Data.lua").write_text(validator.NAME + "=" + lua(self.registration) + "\n" + suffix, encoding="utf-8")

    def test_isolated_data_registration_explicitly_distinguishes_source_resolution(self):
        result = validator.validate_registration(self.pack, self.manifest)
        self.assertEqual((result["tile_size"], result["source_tile_size"], result["native_zoom"]), (128, 512, 7))

    def test_source_resolution_cannot_be_reinterpreted_as_128(self):
        self.registration["source_tile_size"] = 128
        self.write_registration()
        with self.assertRaisesRegex(ValueError, "source_tile_size"):
            validator.validate_registration(self.pack, self.manifest)

    def test_runtime_function_or_unrelated_global_is_rejected(self):
        for suffix in (validator.NAME + ".run=function()end", "DANDEMapData={}"):
            with self.subTest(suffix=suffix):
                self.write_registration(suffix)
                with self.assertRaises(ValueError):
                    validator.validate_registration(self.pack, self.manifest)

    def test_truthy_numeric_tile_values_are_not_boolean_registration(self):
        self.registration["maps"]["local-azeroth"]["tiles"]["7/1/2"] = 1
        self.write_registration()
        with self.assertRaisesRegex(ValueError, "boolean"):
            validator.validate_registration(self.pack, self.manifest)

    def test_toc_keeps_suite_branding_and_loads_no_runtime_chat(self):
        toc = ("## Interface: 16001\n## Version: " + validator.VERSION + "\n"
               "## Title: |cff78d66bDandy|r|cffffff00Map|r - Biome Automap Textures\n"
               "## Category: Dandy Suite\n## Group: DandyMap\n"
               "## IconTexture: Interface\\Icons\\INV_Misc_Flower_02\nData.lua\n")
        path = self.pack / (validator.NAME + ".toc")
        path.write_text(toc, encoding="utf-8")
        self.assertFalse(validator.validate_toc(self.pack, self.manifest)["runtime_chat"])
        path.write_text(toc + "ChatMessages.lua\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "only Data.lua"):
            validator.validate_toc(self.pack, self.manifest)


if __name__ == "__main__":
    unittest.main(verbosity=2)
