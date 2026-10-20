"""Conservative native-art road pixels for the offline biome automap.

This is a finite-neighborhood material classifier, not a route finder. It never
joins endpoints or draws a new connection. Ambiguous source paths may be absent.
Pillow and NumPy are the only dependencies; all distances are native pixels.
"""
from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

# Every decision uses a bounded neighborhood. This includes the connected-mark
# threshold and bridge anchors. The parent generator supplies a 384px halo.
ROAD_SUPPORT = 256
_DIRECTIONS = ((1, 0), (2, 1), (1, 1), (1, 2),
               (0, 1), (-1, 2), (-1, 1), (-2, 1))


def _shift(a: np.ndarray, dx: int, dy: int) -> np.ndarray:
    """Sample a[x+dx,y+dy], treating outside this supplied frame as zero."""
    result = np.zeros_like(a)
    h, w = a.shape
    x0, x1 = max(0, -dx), min(w, w - dx)
    y0, y1 = max(0, -dy), min(h, h - dy)
    if x1 > x0 and y1 > y0:
        result[y0:y1, x0:x1] = a[y0 + dy:y1 + dy, x0 + dx:x1 + dx]
    return result


def _mean(a: np.ndarray, radius: float) -> np.ndarray:
    image = Image.fromarray(np.uint8(np.clip(a * 255, 0, 255)))
    return np.asarray(image.filter(ImageFilter.BoxBlur(radius)), dtype=np.float32) / 255


def _offset(t: float, n: float, ux: float, uy: float) -> tuple[int, int]:
    return round(t * ux - n * uy), round(t * uy + n * ux)


def _box_sum(a: np.ndarray, radius: int) -> np.ndarray:
    padded = np.pad(a, radius, mode='constant')
    summed = np.pad(padded.cumsum(0, dtype=np.float64).cumsum(1), ((1, 0), (1, 0)))
    size = 2 * radius + 1
    return summed[size:, size:] - summed[:-size, size:] - summed[size:, :-size] + summed[:-size, :-size]


def _linear_shape(mask: np.ndarray, radius: int = 16) -> tuple[np.ndarray, np.ndarray]:
    """Local second moments favor source strips over round pebbles/broad paving."""
    yy, xx = np.indices(mask.shape, dtype=np.float64)
    weight = mask.astype(np.float64)
    count = _box_sum(weight, radius)
    norm = np.maximum(count, 1)
    mx = _box_sum(weight * xx, radius) / norm
    my = _box_sum(weight * yy, radius) / norm
    vx = np.maximum(_box_sum(weight * xx * xx, radius) / norm - mx * mx, 0)
    vy = np.maximum(_box_sum(weight * yy * yy, radius) / norm - my * my, 0)
    covariance = _box_sum(weight * xx * yy, radius) / norm - mx * my
    coherence = np.sqrt((vx - vy) ** 2 + 4 * covariance ** 2) / np.maximum(vx + vy, .001)
    return coherence.astype(np.float32), count


def _remove_small(mask: np.ndarray, minimum: int = 128) -> np.ndarray:
    """Reject tiny connected marks without extending any source feature.

    Despite visiting each supplied component, this decision has bounded support:
    a component of >=N pixels has N reachable pixels within N-1 8-neighbor steps
    from every member. A halo of N-1 therefore makes the interior result stable.
    """
    h, w = mask.shape
    seen = np.zeros(mask.shape, dtype=bool)
    result = np.zeros(mask.shape, dtype=bool)
    ys, xs = np.nonzero(mask)
    for y, x in zip(ys.tolist(), xs.tolist()):
        if seen[y, x]:
            continue
        component = [(y, x)]
        seen[y, x] = True
        at = 0
        while at < len(component):
            cy, cx = component[at]; at += 1
            for ny in range(max(0, cy - 1), min(h, cy + 2)):
                for nx in range(max(0, cx - 1), min(w, cx + 2)):
                    if mask[ny, nx] and not seen[ny, nx]:
                        seen[ny, nx] = True
                        component.append((ny, nx))
        if len(component) >= minimum:
            cy, cx = zip(*component)
            result[np.asarray(cy), np.asarray(cx)] = True
    return result


def _classification(image: Image.Image) -> dict[str, np.ndarray]:
    rgba = np.asarray(image.convert('RGBA'))
    rgb = np.asarray(image.convert('RGB').filter(ImageFilter.GaussianBlur(.65)), dtype=np.float32)
    r, g, b = rgb.transpose(2, 0, 1)
    valid = (rgba[..., 3] > 0) & ~np.all(np.abs(rgb - (1, 29, 41)) <= 3, axis=2)
    water = (r < 75) & (g > r * 1.30 + 3) & (b > r * 1.03) & (b > g * .73)
    roof = (b > r * 1.12) & (b > g * 1.08)
    neutral = (r > 42) & (r < 205) & (g > r * .73) & (g < r * 1.36) & (b > r * .52) & (b < r * 1.16)
    candidate = neutral & valid & ~water & ~roof
    green = ((g > r * .72) & (g > b * 1.70) & valid & ~water).astype(np.float32)
    green = _mean(green, 2)
    candidate_density = _mean(candidate.astype(np.float32), 2)
    gray = np.asarray(image.convert('L'), dtype=np.float32)
    low_gray = np.asarray(image.convert('L').filter(ImageFilter.GaussianBlur(1.2)), dtype=np.float32)
    detail = _mean(np.abs(gray - low_gray) / 255, 2) * 255
    coherence, count = _linear_shape(candidate)
    broad_gray = np.asarray(image.convert('L').filter(ImageFilter.GaussianBlur(6)), dtype=np.float32)
    light_ridge = candidate & (g < r * 1.18) & (b > r * .65) & (gray - broad_gray > 3)
    ridge_coherence, ridge_count = _linear_shape(light_ridge)
    dim_ground = _mean(((g > r * 1.02) & (g > b * .88) & (b > r * .55) & valid & ~water & ~roof).astype(np.float32), 2)
    line = candidate.astype(np.uint8)
    countryside = np.zeros(candidate.shape, dtype=bool)
    gray_country = np.zeros(candidate.shape, dtype=bool)
    orientations = []
    for vx, vy in _DIRECTIONS:
        norm = float(np.hypot(vx, vy)); ux, uy = vx / norm, vy / norm
        evidence = np.zeros(candidate.shape, dtype=np.uint8)
        ridge_evidence = np.zeros(candidate.shape, dtype=np.uint8)
        for t in range(-12, 13, 4):
            for n in (-1, 0, 1):
                dx, dy = _offset(t, n, ux, uy)
                evidence += _shift(line, dx, dy)
                ridge_evidence += _shift(light_ridge.astype(np.uint8), dx, dy)
        flank_means = []
        neutral_flanks = []
        dim_flanks = []
        for side in (-1, 1):
            flank = np.zeros(candidate.shape, dtype=np.float32)
            neutral_flank = np.zeros(candidate.shape, dtype=np.float32)
            dim_flank = np.zeros(candidate.shape, dtype=np.float32)
            for t in (-6, 0, 6):
                dx, dy = _offset(t, 9 * side, ux, uy)
                flank += _shift(green, dx, dy)
                neutral_flank += _shift(candidate_density, dx, dy)
                dim_flank += _shift(dim_ground, dx, dy)
            flank_means.append(flank / 3)
            neutral_flanks.append(neutral_flank / 3)
            dim_flanks.append(dim_flank / 3)
        continuity = evidence >= 13
        supported = (continuity & (np.minimum(*flank_means) > .20)
                     & (np.maximum(*neutral_flanks) < .65) & (detail < 10.0)
                     & (coherence > .60) & (count >= 75))
        countryside |= candidate & supported
        gray_supported = ((ridge_evidence >= 10) & (np.minimum(*dim_flanks) > .25)
                          & (ridge_coherence > .45) & (ridge_count >= 40) & (detail < 10))
        gray_country |= light_ridge & gray_supported
        orientations.append((ux, uy, continuity))

    countryside = _remove_small(countryside)
    gray_country = _remove_small(gray_country)
    countryside |= gray_country

    # A source-colored span is accepted only where it has water beside it and
    # already-supported road pixels at BOTH ends. No endpoint bridging is drawn.
    near_water = (r < 80) & (g > r * 1.10 + 2) & (b > r * .72) & (b > g * .65)
    water_context = _mean(near_water.astype(np.float32), 20)
    wood = (r > 30) & (r < 195) & (r > g * 1.30) & (g > r * .45) & (g > b * 1.35) & (b > r * .10)
    bridge_surface = (candidate | wood) & valid & ~water & ~roof
    span = (candidate | wood).astype(np.uint8)
    span_coherence, _ = _linear_shape(candidate | wood, 20)
    bridge = np.zeros(candidate.shape, dtype=bool)
    paved = candidate & (_mean(candidate.astype(np.float32), 8) > .55) & (water_context < .04)
    anchors = countryside | paved
    for ux, uy, continuity in orientations:
        span_evidence = np.zeros(candidate.shape, dtype=np.uint8)
        for t in range(-12, 13, 4):
            for n in (-1, 0, 1):
                dx, dy = _offset(t, n, ux, uy)
                span_evidence += _shift(span, dx, dy)
        flank_water = []
        for side in (-1, 1):
            flank = np.zeros(candidate.shape, dtype=np.float32)
            for t in (-6, 0, 6):
                for n in (20, 28):
                    dx, dy = _offset(t, n * side, ux, uy)
                    flank += _shift(near_water.astype(np.float32), dx, dy)
            flank_water.append(flank / 6)
        ends = []
        country_ends = []
        for side in (-1, 1):
            anchor = np.zeros(candidate.shape, dtype=bool)
            country_anchor = np.zeros(candidate.shape, dtype=bool)
            for t in (12, 24, 36, 48):
                for n in (-8, -4, 0, 4, 8):
                    dx, dy = _offset(t * side, n, ux, uy)
                    anchor |= _shift(anchors, dx, dy)
                    country_anchor |= _shift(countryside, dx, dy)
            ends.append(anchor)
            country_ends.append(country_anchor)
        wet_span = ends[0] & ends[1] & (np.minimum(*flank_water) > .12) & (water_context > .05)
        wood_span = wood & country_ends[0] & country_ends[1]
        bridge |= bridge_surface & (span_evidence >= 13) & (wet_span | wood_span) & (span_coherence > .30)
    # Deck shadows and stone approach caps may interrupt the material seeds.
    # Recover only source-colored pixels close to an already proven bridge;
    # eight bounded steps do not search for or connect new route endpoints.
    bridge_area = np.asarray(Image.fromarray(np.uint8(bridge) * 255).filter(ImageFilter.MaxFilter(31))) > 0
    carrier = bridge_surface & (span_coherence > .30) & bridge_area
    recovered = (countryside | bridge) & bridge_area
    for _ in range(8):
        grown = np.asarray(Image.fromarray(np.uint8(recovered) * 255).filter(ImageFilter.MaxFilter(3))) > 0
        recovered |= grown & carrier
    bridge |= recovered & ~countryside
    road = countryside | bridge
    return {'candidate': candidate, 'country': countryside, 'bridge': bridge, 'road': road}


def extract_roads(image: Image.Image) -> np.ndarray:
    """Return a bool mask in the input's exact dimensions and native pixel frame."""
    return _classification(image)['road']


def _preview(source: Path, output: Path) -> None:
    # Import solely for manifest-aware read-only native tile assembly.
    from generate_biome_automap import Builder, HALO
    builder = Builder(source)
    output.mkdir(parents=True, exist_ok=True)
    for name, mid, x, y in [('elwynn', 'local-azeroth', 30, 49),
                             ('stormwind', 'local-azeroth', 29, 47),
                             ('duskwood', 'local-azeroth', 33, 50)]:
        image = builder.neighborhood(mid, x, y, 2, 2)
        masks = _classification(image)
        box = (HALO, HALO, HALO + 1024, HALO + 1024)
        native = np.asarray(image.crop(box).convert('RGB'))
        pictures = [Image.fromarray(native)]
        for key in ('candidate', 'country', 'bridge', 'road'):
            mask = masks[key][HALO:HALO + 1024, HALO:HALO + 1024]
            paint = native.copy(); paint[mask] = (255, 75, 40)
            pictures.append(Image.fromarray(paint))
            Image.fromarray(np.uint8(mask) * 255).save(output / f'{name}-{key}.png')
        sheet = Image.new('RGB', (5 * 400, 424), (24, 32, 34))
        draw = ImageDraw.Draw(sheet)
        for j, (label, picture) in enumerate(zip(('native', 'candidate', 'country', 'bridge', 'road'), pictures)):
            sheet.paste(picture.resize((400, 400), Image.Resampling.LANCZOS), (j * 400, 24))
            draw.text((j * 400 + 4, 5), name + ': ' + label, fill='white')
        sheet.save(output / f'{name}-comparison.png')
        image.crop(box).save(output / f'{name}-native.png')
        print(name, {key: int(value[HALO:HALO + 1024, HALO:HALO + 1024].sum()) for key, value in masks.items()}, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--preview', type=Path, required=True)
    args = parser.parse_args()
    _preview(args.source, args.preview)
