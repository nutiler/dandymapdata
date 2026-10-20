"""Bounded native-image material masks for the offline biome automap.

These are conservative visual material estimates, not collision or walkability.
Only Pillow and NumPy are used. All analysis is local to the supplied padded
neighborhood. A 384-native-pixel halo exceeds the combined filter supports.
No palette, opacity, coordinate, orientation or texture format is changed here.
"""
from __future__ import annotations

import numpy as np
from PIL import Image, ImageFilter


OCEAN = np.array((1, 29, 41), dtype=np.float32)
ANALYSIS_SCALE = 4
SETTINGS = {
    "analysis_scale": ANALYSIS_SCALE,
    "mountain": "Broad local rock density with native-color support; roof-density city protection",
    "water": "Dark teal native water only; bright blue/purple roof exclusion",
    "semantic_limit": "Visual material estimates, not collision, walkability, or exact structures",
    "maximum_context_source_pixels": 320,
}


def filtered(mask: np.ndarray, kind, size: int) -> np.ndarray:
    radius = size // 2
    padded = np.pad(mask.astype(np.uint8), radius, mode="edge")
    summed = np.pad(padded, ((1, 0), (1, 0))).cumsum(0, dtype=np.uint32).cumsum(1, dtype=np.uint32)
    total = summed[size:, size:] - summed[:-size, size:] - summed[size:, :-size] + summed[:-size, :-size]
    if kind is ImageFilter.MinFilter:
        return total == size * size
    if kind is ImageFilter.MaxFilter:
        return total > 0
    if kind is ImageFilter.MedianFilter:
        return total > size * size // 2
    raise ValueError("Unsupported bounded binary filter")


def blurred(values: np.ndarray, radius: float) -> np.ndarray:
    return np.asarray(Image.fromarray(np.uint8(np.clip(values, 0, 255))).filter(
        ImageFilter.GaussianBlur(radius)), dtype=np.float32)


def resized_mask(mask: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    return np.asarray(Image.fromarray(np.uint8(mask) * 255).resize(size, Image.Resampling.BILINEAR)) > 127


def propagate(seed: np.ndarray, support: np.ndarray, steps: int) -> np.ndarray:
    result = seed.copy()
    for _ in range(steps):
        neighbor = result.copy()
        neighbor[1:] |= result[:-1]
        neighbor[:-1] |= result[1:]
        neighbor[:, 1:] |= result[:, :-1]
        neighbor[:, :-1] |= result[:, 1:]
        neighbor[1:, 1:] |= result[:-1, :-1]
        neighbor[1:, :-1] |= result[:-1, 1:]
        neighbor[:-1, 1:] |= result[1:, :-1]
        neighbor[:-1, :-1] |= result[1:, 1:]
        expanded = result | (neighbor & support)
        if np.array_equal(expanded, result):
            break
        result = expanded
    return result


def extract_materials(image: Image.Image) -> dict[str, np.ndarray]:
    rgba = np.asarray(image.convert("RGBA"))
    height, width = rgba.shape[:2]
    rgb = rgba[..., :3].astype(np.float32)
    r, g, b = rgb.transpose(2, 0, 1)
    exterior = (rgba[..., 3] == 0) | np.all(np.abs(rgb - OCEAN) <= 2, axis=2)
    valid = ~exterior

    # Roof hues are intentionally identified before water and neutral stone.
    # Their broad local density protects paved cities from rock cutouts.
    blue_roof = ((b > r * 1.12) & (b > g * 1.08) & (r > 35) & (g > 42)
                 | (b > g * 1.15) & (b > 90) & (g > 45))
    purple_roof = (r > g * 1.15) & (b > g * 1.15) & (r > 48) & (b > 45)
    red_roof = (r > g * 1.6) & (r > b * 1.7) & (b > g * .55) & (g > 30) & (r > 112)
    roof = (blue_roof | purple_roof | red_roof) & valid
    roof = filtered(filtered(roof, ImageFilter.MaxFilter, 3), ImageFilter.MinFilter, 3)
    roof = filtered(roof, ImageFilter.MedianFilter, 3)

    strong_water = ((g > r * 1.30 + 3) & (b > r * 1.02) & (b > g * .73)
                    & (r < 60) & (g < 105) & (b < 125) & ~blue_roof & valid)
    # Seed-connected dark brown/green shallows remain inside the source's banks.
    # Bounded propagation can fill a brown river center without a closing filter
    # bridging islands or flooding through bright green/yellow shoreline material.
    water_support = ((r < 65) & (g < 110) & (b < 125) & (g > r * .95)
                     & (g < r * 1.5 + 7) & (b > r * .50) & ~roof & valid)
    water = propagate(strong_water, water_support, 32)
    # Remove tiny source texture holes inside water without joining large islands.
    water = filtered(filtered(water, ImageFilter.MaxFilter, 7), ImageFilter.MinFilter, 7) & valid

    size = (width // ANALYSIS_SCALE, height // ANALYSIS_SCALE)
    small = image.convert("RGB").resize(size, Image.Resampling.BOX)
    srgb = np.asarray(small, dtype=np.float32)
    sr, sg, sb = srgb.transpose(2, 0, 1)
    hi, lo = srgb.max(2), srgb.min(2)
    saturation = (hi - lo) / np.maximum(hi, 1)
    luminance = srgb @ np.array((.299, .587, .114))
    roughness = blurred(np.abs(luminance - blurred(luminance, .8)) * 5, 1.2) / 5
    green = (sg > sr * 1.11 + 2) & (sg > sb * 1.12)
    neutral_rock = ((saturation < .46) & (sr < sg * 1.20) & (sb > sg * .60)
                    & (hi > 46) & (roughness > 1.3) & ~green)
    warm_support = (sr > sg * 1.20) & (sg > sb * 1.05) & (saturation < .75) & ~green
    warm_core = warm_support & (sr > 190) & (sg > 120) & (roughness > 2)
    rock = neutral_rock | warm_core

    # Averaging material evidence removes individual boulders, rocky grain and
    # tree shadows. A nearby rock-colored envelope prevents expansion into green
    # forest or adjacent roads solely to make a visually convenient shape.
    density = blurred(neutral_rock * 255, 3.5) / 255
    warm_density = blurred(warm_core * 255, 3.5) / 255
    mountain = (density > .43) | ((warm_density > .12) & warm_support)
    mountain = filtered(filtered(mountain, ImageFilter.MaxFilter, 11), ImageFilter.MinFilter, 11)
    mountain = filtered(filtered(mountain, ImageFilter.MinFilter, 5), ImageFilter.MaxFilter, 5)
    rock_envelope = filtered(rock, ImageFilter.MaxFilter, 9)
    mountain &= rock_envelope

    roof_small = np.asarray(Image.fromarray(np.uint8(roof) * 255).resize(size, Image.Resampling.BOX), dtype=np.float32)
    city_density = blurred(roof_small, 14) / 255
    broad_city_density = blurred(roof_small, 24) / 255
    city = (city_density > .035) | (broad_city_density > .012)
    city = filtered(city, ImageFilter.MaxFilter, 9)
    mountain &= ~city
    mountain = resized_mask(mountain, (width, height))
    city = resized_mask(city, (width, height))
    mountain &= valid & ~water & ~(filtered(roof, ImageFilter.MaxFilter, 5) & city)

    # Only actual compact colored roof features produce building linework.
    structural_roof = (blue_roof | purple_roof | (red_roof & city)) & valid
    structural_roof = filtered(filtered(structural_roof, ImageFilter.MaxFilter, 3), ImageFilter.MinFilter, 3)
    structural_roof = filtered(structural_roof, ImageFilter.MedianFilter, 3)
    broad_roof = filtered(filtered(structural_roof, ImageFilter.MinFilter, 19), ImageFilter.MaxFilter, 21)
    footprints = structural_roof & ~broad_roof & ~water & ~mountain
    buildings = footprints & ~filtered(footprints, ImageFilter.MinFilter, 3)
    return {"mountain": mountain, "water": water, "buildings": buildings,
            "roof": roof, "city": city, "valid": valid, "exterior": exterior}
