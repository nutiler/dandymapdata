"""Observable material and alpha contracts for the locked biome automap style.

Fixtures express recognizable source materials rather than repeating classifier
thresholds: a forest, a pond and stream, a broad rocky mass, a road, and a roof.
These are quality gates for the assembled generator, including its helper
modules. They do not assert that arbitrary source images are collision data.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import unittest

import numpy as np
from PIL import Image, ImageFilter


ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
sys.path.insert(0, str(TOOLS))
SPEC = importlib.util.spec_from_file_location("biome_generator_quality_tests", TOOLS / "generate_biome_automap.py")
generator = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(generator)

FOREST = (50, 95, 25, 255)
WATER = (12, 58, 65, 255)
WATER_RGB = (65, 159, 214)
ROAD_CENTER = (204, 169, 117, 220)
ROAD_EDGE = (126, 91, 58, 205)
BUILDING = (242, 240, 225, 160)


def forest(size=256):
    return np.full((size, size, 4), FOREST, dtype=np.uint8)


def render(pixels):
    return np.asarray(generator.style(Image.fromarray(pixels)))


class MaterialQualityTests(unittest.TestCase):
    def test_solid_forest_is_translucent_green_land(self):
        output = render(forest())
        center = output[64:192, 64:192]
        self.assertTrue(np.all(np.abs(center[..., :3].astype(np.int16) - (166, 200, 136)) <= 1)
                        and np.all(center[..., 3] == 161),
                        "A simple green forest should remain filled green playable land, allowing one-unit RGBA resampling rounding")

    def test_wide_pond_has_faint_blue_fill_and_blue_shoreline(self):
        pixels = forest()
        pixels[64:192, 64:192] = WATER
        output = render(pixels)
        self.assertTrue(np.all(output[96:160, 96:160] == (*WATER_RGB, 32)),
                        "Wide-water interiors must use the approved faint blue alpha32")
        self.assertTrue(np.all(output[64, 88:168] == (*WATER_RGB, 145)),
                        "The blue bank must remain distinguishable from the faint interior")
        self.assertGreater(int(output[32, 128, 3]), 100,
                           "A water fill must not eat neighboring forest ground")

    def test_narrow_stream_center_is_stronger_than_lake_fill(self):
        pixels = forest()
        pixels[125:132, 32:224] = WATER
        output = render(pixels)
        self.assertTrue(np.all(output[128, 64:192] == (*WATER_RGB, 80)),
                        "A seven-pixel stream should retain a continuous readable alpha80 center")
        self.assertTrue(np.all(output[125, 64:192] == (*WATER_RGB, 145)),
                        "Narrow streams should also retain their thin blue banks")

    def test_broad_noisy_rock_has_transparent_zero_rgb_interior(self):
        pixels = forest(512)
        # Four-pixel rock facets survive the native image's material-analysis
        # scale, unlike random single-pixel photographic sensor noise.
        rng = np.random.default_rng(9071)
        rock = rng.integers(58, 163, size=(64, 64), dtype=np.uint8)
        rock = np.repeat(np.repeat(rock, 4, axis=0), 4, axis=1)
        pixels[128:384, 128:384, :3] = rock[..., None]
        output = render(pixels)
        interior = output[192:320, 192:320]
        clear = interior[..., 3] == 0
        self.assertGreater(float(clear.mean()), .90,
                           "The interior of a broad rocky mountain should be a clear cutout")
        self.assertTrue(np.all(interior[clear, :3] == 0),
                        "Transparent mountain interiors cannot retain hidden colored RGB")
        self.assertGreater(int(output[64, 64, 3]), 100,
                           "Rock cleanup must preserve surrounding forest")

    def test_source_road_remains_continuous_and_stronger_than_ground(self):
        for color in ((111, 111, 98, 255), (128, 112, 86, 255)):
            with self.subTest(native_color=color):
                pixels = forest()
                pixels[125:132, 16:240] = color
                output = render(pixels)
                self.assertTrue(np.all(output[128, 48:208] == ROAD_CENTER),
                                "An unbroken neutral/tan native road must have an unbroken brown center")
                self.assertGreater(int(output[128, 128, 3]), int(output[80, 128, 3]))
                self.assertTrue(np.any(np.all(output[120:137, 48:208] == ROAD_EDGE, axis=2)),
                                "Roads must retain a distinguishable darker brown edge")

    def test_compact_blue_roof_becomes_hollow_ivory_footprint_not_water(self):
        pixels = forest()
        pixels[120:136, 120:136] = (69, 102, 172, 255)
        output = render(pixels)
        feature = output[116:140, 116:140]
        ivory = np.all(feature == BUILDING, axis=2)
        self.assertGreater(int(ivory.sum()), 32,
                           "A compact colored roof should leave a recognizable pale footprint")
        self.assertFalse(np.any(np.all(feature[..., :3] == WATER_RGB, axis=2)),
                         "Blue roofs must not be classified as water")
        self.assertFalse(np.array_equal(output[128, 128], BUILDING),
                         "Building footprints should be hollow rather than solid ivory blocks")

    def test_known_ocean_and_transparent_exterior_remain_empty(self):
        pixels = forest()
        pixels[:64] = generator.OCEAN
        pixels[-64:] = (255, 255, 0, 0)
        output = render(pixels)
        self.assertTrue(np.all(output[:64] == 0), "Known exterior ocean should not receive fill or a crop-edge shoreline")
        self.assertTrue(np.all(output[-64:] == 0), "Invalid RGB under transparent source exterior must be cleaned")
        self.assertGreater(int(output[128, 128, 3]), 100)

    def test_rendering_is_deterministic_and_does_not_mutate_source(self):
        pixels = forest()
        pixels[64:144, 48:112] = WATER
        pixels[177:184, 16:240] = (120, 110, 86, 255)
        pixels[32:48, 184:200] = (69, 102, 172, 255)
        image = Image.fromarray(pixels)
        before = image.tobytes()
        first = generator.style(image)
        second = generator.style(image)
        self.assertEqual(image.tobytes(), before, "Styling cannot mutate original source artwork")
        self.assertEqual(first.mode, "RGBA")
        self.assertEqual(first.size, image.size)
        self.assertEqual(first.tobytes(), second.tobytes(), "Identical sources/settings must give identical RGBA bytes")
        rgba = np.asarray(first)
        self.assertTrue(np.all(rgba[rgba[..., 3] == 0, :3] == 0))


class BinaryFilterCompatibilityTests(unittest.TestCase):
    def test_integral_filters_match_pillow_for_edges_extrema_and_noise(self):
        rng = np.random.default_rng(4492)
        masks = [np.zeros((29, 37), bool), np.ones((29, 37), bool),
                 rng.random((29, 37)) > .49]
        frame = np.zeros((29, 37), bool)
        frame[[0, -1], :] = True
        frame[:, [0, -1]] = True
        masks.append(frame)
        for index, mask in enumerate(masks):
            source = Image.fromarray(np.uint8(mask) * 255)
            for kind in (ImageFilter.MinFilter, ImageFilter.MaxFilter, ImageFilter.MedianFilter):
                for size in (3, 5, 11, 21):
                    with self.subTest(mask=index, filter=kind.__name__, size=size):
                        expected = np.asarray(source.filter(kind(size))) > 127
                        actual = generator.filt(mask, kind, size)
                        self.assertEqual(actual.shape, mask.shape)
                        self.assertTrue(np.array_equal(actual, expected),
                                        "Optimized integral masks must keep Pillow's boundary/majority semantics")


if __name__ == "__main__":
    unittest.main(verbosity=2)
