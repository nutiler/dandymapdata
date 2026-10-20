"""Area coverage, alpha association and neighbor alignment for resolution studies."""
from __future__ import annotations

from pathlib import Path
import sys
import unittest

import numpy as np
from PIL import Image


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from compare_biome_resolutions import area_downsample, render_display


def independent_area_reference(image: Image.Image, factor: int) -> np.ndarray:
    """Scalar integer arithmetic is independent of the optimized implementation."""
    source = np.asarray(image)
    height, width = source.shape[:2]
    output = np.zeros((height // factor, width // factor, 4), dtype=np.uint8)
    count = factor * factor
    for y in range(output.shape[0]):
        for x in range(output.shape[1]):
            block = source[y * factor:(y + 1) * factor, x * factor:(x + 1) * factor]
            alpha = sum(int(pixel[3]) for row in block for pixel in row)
            rounded_alpha = (alpha + count // 2) // count
            if rounded_alpha:
                output[y, x, 3] = rounded_alpha
                for channel in range(3):
                    associated = sum(int(pixel[channel]) * int(pixel[3]) for row in block for pixel in row)
                    output[y, x, channel] = (associated + alpha // 2) // alpha
    return output


class ResolutionTests(unittest.TestCase):
    def test_uniform_locked_colors_and_opacities_remain_exact(self):
        for color in ((65, 159, 214, 32), (65, 159, 214, 80), (65, 159, 214, 145),
                      (166, 200, 136, 161), (242, 240, 225, 190),
                      (126, 91, 58, 205), (204, 169, 117, 220), (255, 255, 255, 255)):
            source = Image.new("RGBA", (32, 16), color)
            for factor in (4, 8):
                result = np.asarray(area_downsample(source, (32 // factor, 16 // factor)))
                self.assertTrue(np.all(result == np.array(color)), color)

    def test_transparent_rgb_cannot_bleed_and_zero_alpha_rgb_is_clean(self):
        source = np.full((8, 8, 4), (255, 0, 255, 0), dtype=np.uint8)
        source[:4] = (65, 159, 214, 32)
        result = np.asarray(area_downsample(Image.fromarray(source), (1, 1)))
        self.assertEqual(result[0, 0].tolist(), [65, 159, 214, 16])
        tiny = Image.new("RGBA", (2, 2), (255, 255, 255, 0))
        tiny.putpixel((0, 0), (65, 159, 214, 1))
        self.assertEqual(np.asarray(area_downsample(tiny, (1, 1)))[0, 0].tolist(), [0, 0, 0, 0])

    def test_half_up_integer_rounding_and_area_coverage(self):
        for covered_rows, expected_alpha in ((4, 110), (2, 55)):
            source = np.zeros((8, 8, 4), dtype=np.uint8)
            source[:covered_rows] = (204, 169, 117, 220)
            result = np.asarray(area_downsample(Image.fromarray(source), (1, 1)))
            self.assertEqual(result[0, 0].tolist(), [204, 169, 117, expected_alpha])
        source = np.zeros((2, 2, 4), dtype=np.uint8)
        source[..., 3] = 32
        source[0, :, :3] = 1
        self.assertEqual(np.asarray(area_downsample(Image.fromarray(source), (1, 1)))[0, 0].tolist(), [1, 1, 1, 32])
        source[..., :3] = 200
        source[..., 3] = 0
        source[0, :, 3] = 1
        self.assertEqual(np.asarray(area_downsample(Image.fromarray(source), (1, 1)))[0, 0].tolist(), [200, 200, 200, 1])

    def test_matches_scalar_reference_and_does_not_mutate_input(self):
        rng = np.random.default_rng(24831)
        source = Image.fromarray(rng.integers(0, 256, (16, 32, 4), dtype=np.uint8))
        before = source.tobytes()
        for factor in (4, 8):
            result = np.asarray(area_downsample(source, (32 // factor, 16 // factor)))
            self.assertTrue(np.array_equal(result, independent_area_reference(source, factor)))
        self.assertEqual(source.tobytes(), before)

    def test_padded_cells_equal_whole_mosaic_at_64_and_128(self):
        yy, xx = np.indices((1024, 1024))
        source = np.zeros((1024, 1024, 4), dtype=np.uint8)
        source[..., 0] = (xx // 8) % 256
        source[..., 1] = (yy // 5) % 256
        source[..., 2] = ((xx + yy) // 7) % 256
        source[..., 3] = np.where((xx - yy) % 97 < 14, 145, 32)
        # Explicit clear/false top-right cell must remain clear despite padding.
        source[:512, 512:] = 0
        image = Image.fromarray(source)
        for size in (64, 128):
            factor = 512 // size
            border = 32 // factor
            whole = area_downsample(image, (2 * size, 2 * size))
            for dy in range(2):
                for dx in range(2):
                    native_box = (dx * 512 - 32, dy * 512 - 32,
                                  (dx + 1) * 512 + 32, (dy + 1) * 512 + 32)
                    padded = image.crop(native_box)
                    reduced = area_downsample(padded, (padded.width // factor, padded.height // factor))
                    tile = reduced.crop((border, border, border + size, border + size))
                    expected = whole.crop((dx * size, dy * size, (dx + 1) * size, (dy + 1) * size))
                    self.assertEqual(tile.tobytes(), expected.tobytes(), (size, dx, dy))
                    if (dx, dy) == (1, 0):
                        self.assertFalse(np.any(np.asarray(tile)))

    def test_invalid_downsample_scales_are_rejected(self):
        source = Image.new("RGBA", (8, 8))
        for size in ((3, 3), (16, 16), (8, 4), (0, 0)):
            with self.assertRaises((ValueError, AssertionError)):
                area_downsample(source, size)

    def test_display_models_are_distinct_and_uniform_clamp_is_stable(self):
        for method in ("area-linear", "linear"):
            color = (65, 159, 214, 32)
            result = render_display(Image.new("RGBA", (8, 8), color), 32, method=method)
            self.assertEqual(result.size, (32, 32))
            self.assertTrue(np.all(np.asarray(result) == np.array(color)))
        source = Image.new("RGBA", (8, 8))
        pixels = np.array(source)
        pixels[3:5, 3:5] = (204, 169, 117, 220)
        image = Image.fromarray(pixels)
        area = np.asarray(render_display(image, 1, method="area-linear"))
        linear = np.asarray(render_display(image, 1, method="linear"))
        self.assertEqual(int(area[0, 0, 3]), 14)
        self.assertEqual(int(linear[0, 0, 3]), 220)


if __name__ == "__main__":
    unittest.main()
