"""Geometry and full-boundary evidence integrity checks for biome textures."""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import numpy as np
from PIL import Image


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("biome_geometry_contract_tests", ROOT / "tools/validate_biome_geometry.py")
geometry = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(geometry)


class GeometryContractsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="dandy-biome-geometry-test-", dir=ROOT / "tests")
        self.pack = Path(self.temporary.name)
        self.scene = np.full((512, 1024, 4), (166, 200, 136, 161), dtype=np.uint8)
        # A source-colored water crossing has different neighboring pixels but
        # identical geography when seen from either tile's context.
        self.scene[200:240, :, :] = (65, 159, 214, 32)
        self.scene[216:224, :, :] = (204, 169, 117, 220)
        self.builder = SimpleNamespace(maps={"local-azeroth": {"id": "local-azeroth", "name": "Synthetic",
                                        "left": 1, "top": 2, "right": 3, "bottom": 3,
                                        "tiles": {"7/1/2": True, "7/2/2": True}}})
        self.manifest = {"asset_revision": "biome-v1", "maps": [{"id": "local-azeroth",
                         "tiles": {"7/1/2": True, "7/2/2": True}}], "files": []}
        self.evidence = {"status": "passed", "mismatches": 0, "strip_width_native_pixels": 4,
                         "neighbor_pairs": 1, "exact_rgba_strip_comparisons": 2,
                         "hashes": {"local-azeroth": {}}}
        clear = np.zeros((512, 4, 4), np.uint8)
        clear_row = np.zeros((4, 512, 4), np.uint8)
        for index, key in enumerate(("7/1/2", "7/2/2")):
            tile = self.scene[:, index * 512:(index + 1) * 512]
            path = self.pack / "Tiles/biome-v1/local-azeroth" / (key + ".tga")
            path.parent.mkdir(parents=True, exist_ok=True)
            Image.fromarray(tile).save(path, format="TGA", compression=None)
            strips = {"left_inside": tile[:, :4], "right_inside": tile[:, -4:],
                      "top_inside": tile[:4], "bottom_inside": tile[-4:],
                      "left_outside": clear if index == 0 else self.scene[:, 508:512],
                      "right_outside": clear if index == 1 else self.scene[:, 512:516],
                      "top_outside": clear_row, "bottom_outside": clear_row}
            self.evidence["hashes"]["local-azeroth"][key] = {
                name: hashlib.sha256(array.tobytes()).hexdigest() for name, array in strips.items()}
        self.write_evidence()

    def tearDown(self):
        self.temporary.cleanup()

    def write_evidence(self):
        raw = (json.dumps(self.evidence) + "\n").encode()
        (self.pack / "seams.json").write_bytes(raw)
        self.manifest["files"] = [{"path": "seams.json", "sha256": hashlib.sha256(raw).hexdigest()}]

    def test_context_guard_proof_matches_both_actual_packaged_sides(self):
        report = geometry.recorded_context_guards(self.builder, self.pack, self.manifest)
        self.assertEqual(report["neighbor_pairs"], 1)
        self.assertEqual(report["exact_rgba_strip_comparisons"], 2)
        self.assertEqual(report["packaged_inner_strips_checked"], 8)

    def test_recorded_context_discontinuity_cannot_hide_in_success_status(self):
        self.evidence["hashes"]["local-azeroth"]["7/2/2"]["left_outside"] = "0" * 64
        self.write_evidence()
        with self.assertRaisesRegex(AssertionError, "context mismatch"):
            geometry.recorded_context_guards(self.builder, self.pack, self.manifest)

    def test_changed_packaged_boundary_fails_recorded_geometry_evidence(self):
        path = self.pack / "Tiles/biome-v1/local-azeroth/7/2/2.tga"
        with Image.open(path) as image:
            pixels = np.asarray(image).copy()
        pixels[0, 0] = (255, 0, 0, 255)
        Image.fromarray(pixels).save(path, format="TGA", compression=None)
        with self.assertRaisesRegex(AssertionError, "Packaged pixels differ"):
            geometry.recorded_context_guards(self.builder, self.pack, self.manifest)

    def test_native_coordinate_roundtrip_and_invalid_index_rejection(self):
        report = geometry.native_geometry(self.builder.maps)
        self.assertEqual(report["catalog_neighbor_pairs"], 1)
        self.assertLess(report["max_tile_unit_roundtrip_error"], 1e-10)
        self.builder.maps["local-azeroth"]["tiles"]["7/64/64"] = True
        with self.assertRaisesRegex(AssertionError, "outside map bounds"):
            geometry.native_geometry(self.builder.maps)

    def test_clear_neighbor_has_no_fabricated_outside_context(self):
        # The rendered tile ends in nonempty land, while the explicit-clear
        # neighbor has a clear inside. Its nonexistent outside cannot be used
        # as a false claim that the rendered tile's own land edge is clear.
        for clear_key, rendered_key, outside in (("7/2/2", "7/1/2", "right_outside"),
                                                   ("7/1/2", "7/2/2", "left_outside")):
            with self.subTest(clear_key=clear_key):
                source = self.builder.maps["local-azeroth"]["tiles"]
                source[clear_key] = False
                source[rendered_key] = True
                self.manifest["maps"][0]["tiles"][clear_key] = False
                self.manifest["maps"][0]["tiles"][rendered_key] = True
                # Rebuild only the hashes required by this source coverage.
                rendered_path = self.pack / "Tiles/biome-v1/local-azeroth" / (rendered_key + ".tga")
                with Image.open(rendered_path) as image:
                    rgba = np.asarray(image)
                strips = {"left_inside": rgba[:, :4], "right_inside": rgba[:, -4:],
                          "top_inside": rgba[:4], "bottom_inside": rgba[-4:]}
                hashes = {name: hashlib.sha256(array.tobytes()).hexdigest() for name, array in strips.items()}
                hashes.update({name: hashlib.sha256(bytes(512 * 4 * 4)).hexdigest()
                               for name in ("left_outside", "right_outside", "top_outside", "bottom_outside")})
                self.evidence["hashes"]["local-azeroth"] = {rendered_key: hashes}
                self.evidence["exact_rgba_strip_comparisons"] = 1
                self.write_evidence()
                report = geometry.recorded_context_guards(self.builder, self.pack, self.manifest)
                self.assertEqual(report["neighbor_pairs"], 1)
                self.assertEqual(report["exact_rgba_strip_comparisons"], 1)
                self.assertEqual(report["packaged_inner_strips_checked"], 4)
                self.evidence["hashes"]["local-azeroth"][rendered_key][outside] = "0" * 64
                self.write_evidence()
                with self.assertRaisesRegex(AssertionError, "context mismatch"):
                    geometry.recorded_context_guards(self.builder, self.pack, self.manifest)


class BatchedCropContractsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.generator = geometry.load_generator(ROOT / "tools/generate_biome_automap.py")

    def make_builder(self):
        generator = self.generator
        builder = object.__new__(generator.Builder)
        builder.maps = {"local-synthetic": {"tiles": {f"7/{x}/{y}": True
                          for x in (10, 11) for y in (20, 21)}}}

        def read(mid, x, y):
            if not builder.maps[mid]["tiles"].get(f"7/{x}/{y}"):
                return Image.new("RGBA", (512, 512), generator.OCEAN)
            yy, xx = np.indices((512, 512), dtype=np.uint32)
            xx += x * 512
            yy += y * 512
            rgba = np.stack(((xx * 7 + yy * 3) % 251, (xx * 11 + yy * 5) % 253,
                             (xx + yy * 13) % 249, (xx + yy) % 200 + 20), axis=2).astype(np.uint8)
            return Image.fromarray(rgba)

        builder.read = read
        return builder

    @staticmethod
    def finite_style(image):
        # A real one-pixel context dependency catches lost halos, transposed
        # crops, wrong cell offsets, and guards taken from the cropped tile.
        source = np.asarray(image).copy()
        rgb = np.pad(source[..., :3].astype(np.uint16), ((1, 1), (1, 1), (0, 0)), mode="edge")
        source[..., :3] = ((rgb[1:-1, 1:-1] + rgb[:-2, 1:-1] + rgb[2:, 1:-1]
                           + rgb[1:-1, :-2] + rgb[1:-1, 2:]) // 5).astype(np.uint8)
        return Image.fromarray(source)

    def test_batch_preserves_four_positions_and_all_context_guards(self):
        builder = self.make_builder()
        with mock.patch.object(self.generator, "style", self.finite_style):
            batch = {key: (image, guards) for key, image, guards in
                     builder.render_batch("local-synthetic", 10, 20, 2)}
            self.assertEqual(set(batch), {"7/10/20", "7/10/21", "7/11/20", "7/11/21"})
            self.assertEqual(len({image.tobytes() for image, _ in batch.values()}), 4,
                             "Distinct global source cells must retain their distinct crop positions")
            for key, (actual, guards) in batch.items():
                _, x, y = map(int, key.split("/"))
                expected, single_guards = builder.render("local-synthetic", x, y, guards=True)
                self.assertEqual(actual.size, (512, 512))
                self.assertEqual(actual.tobytes(), expected.tobytes(), key)
                self.assertEqual(guards, single_guards, key)
                self.assertEqual(len(guards), 8)

    def test_batch_skips_explicit_false_and_unknown_source_keys(self):
        builder = self.make_builder()
        builder.maps["local-synthetic"]["tiles"]["7/11/21"] = False
        del builder.maps["local-synthetic"]["tiles"]["7/10/21"]
        with mock.patch.object(self.generator, "style", self.finite_style):
            cells = builder.render_batch("local-synthetic", 10, 20, 2)
        self.assertEqual({key for key, _, _ in cells}, {"7/10/20", "7/11/20"},
                         "Batching may render context but cannot fabricate files for false or missing catalog entries")


if __name__ == "__main__":
    unittest.main(verbosity=2)
