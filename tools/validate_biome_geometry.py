"""Verify native geometry and finite-halo tile consistency of biome textures.

Exact source-context rendering tests prove that representative cell boundaries
do not depend on whether adjacent cells are rendered separately or together.
Boundary jump statistics cover every packaged native adjacency but are visual
review flags, not a claim that different neighboring pixels should be equal.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import importlib.util
import json
from pathlib import Path
import time

import numpy as np
from PIL import Image


SAMPLES = (
    ("elwynn-roads-and-water", "local-azeroth", 30, 49),
    ("kalimdor-terrain", "local-kalimdor", 36, 31),
    ("zephras-coast", "local-2991", 28, 26),
)
YARDS = 1600 / 3
PIXELS = 512


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def load_generator(path: Path):
    spec = importlib.util.spec_from_file_location("dandy_biome_generator_geometry", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def world(tx: float, ty: float) -> tuple[float, float]:
    return (32 - ty) * YARDS, (32 - tx) * YARDS


def tile(north: float, west: float) -> tuple[float, float]:
    return 32 - west / YARDS, 32 - north / YARDS


def native_geometry(maps: dict) -> dict:
    """Check all native addresses, world directions, and exact adjacent bounds."""
    samples = 0
    max_error = 0.0
    catalog_pairs = true_pairs = 0
    per_map = {}
    # Pixel centers, outer corners and half-cell locations exercise both axes.
    offsets = (0, .5 / PIXELS, .5, (PIXELS - .5) / PIXELS, 1)
    for mid, row in sorted(maps.items()):
        coords = {tuple(map(int, key.split("/")[1:])): exists for key, exists in row["tiles"].items()}
        pairs = rendered_pairs = 0
        for (x, y), exists in sorted(coords.items()):
            require(row["left"] <= x < row["right"] and row["top"] <= y < row["bottom"],
                    f"Native tile starts outside map bounds: {mid}/7/{x}/{y}")
            for ox in offsets:
                for oy in offsets:
                    tx, ty = x + ox, y + oy
                    north, west = world(tx, ty)
                    rx, ry = tile(north, west)
                    max_error = max(max_error, abs(rx - tx), abs(ry - ty))
                    require(abs(rx - tx) < 1e-10 and abs(ry - ty) < 1e-10,
                            f"Pixel/world round-trip mismatch: {mid}/{x}/{y}")
                    samples += 1
            n0, w0 = world(x, y)
            ne, we = world(x + 1, y)
            ns, ws = world(x, y + 1)
            require(ne == n0 and we < w0 and ns < n0 and ws == w0,
                    f"Native image orientation changed: {mid}/{x}/{y}")
            for dx, dy in ((1, 0), (0, 1)):
                neighbor = x + dx, y + dy
                if neighbor not in coords:
                    continue
                # The last edge of A and the first edge of B use the same tile
                # coordinate, including the world north/west axis convention.
                if dx:
                    edge_a = (world(x + 1, y), world(x + 1, y + 1))
                    edge_b = (world(neighbor[0], neighbor[1]), world(neighbor[0], neighbor[1] + 1))
                else:
                    edge_a = (world(x, y + 1), world(x + 1, y + 1))
                    edge_b = (world(neighbor[0], neighbor[1]), world(neighbor[0] + 1, neighbor[1]))
                require(edge_a == edge_b, f"Neighbor coordinate seam: {mid}/{x}/{y}")
                pairs += 1
                if exists and coords[neighbor]:
                    rendered_pairs += 1
        catalog_pairs += pairs
        true_pairs += rendered_pairs
        per_map[mid] = {"native_keys": len(coords), "catalog_neighbor_pairs": pairs,
                        "true_source_neighbor_pairs": rendered_pairs}
    return {"pixel_world_roundtrip_samples": samples, "max_tile_unit_roundtrip_error": max_error,
            "orientation": "east/right; south/down; no rotation or warp",
            "catalog_neighbor_pairs": catalog_pairs, "true_source_neighbor_pairs": true_pairs,
            "maps": per_map}


def texture_path(pack: Path, manifest: dict, mid: str, key: str) -> Path:
    return pack / "Tiles" / manifest["asset_revision"] / mid / (key + ".tga")


def pack_mapping(builder, pack: Path, manifest: dict) -> dict:
    require(manifest["native_zoom"] == 7 and manifest["tile_size"] == PIXELS,
            "Pack native zoom or resolution differs from source basis")
    rows = {row["id"]: row for row in manifest["maps"]}
    require(set(rows) == set(builder.maps), "Pack map IDs differ from reviewed source coverage")
    false_transitions = []
    counts = Counter()
    for mid, src in builder.maps.items():
        out = rows[mid]
        for name in ("id", "name", "left", "top", "right", "bottom"):
            require(src[name] == out[name], f"Source/pack map geometry mismatch: {mid}.{name}")
        require(out.get("zoom") == 7, f"Pack map zoom differs: {mid}")
        require(set(src["tiles"]) == set(out["tiles"]), f"Pack native tile indexes differ: {mid}")
        for key, exists in src["tiles"].items():
            available = out["tiles"][key]
            require(isinstance(available, bool), f"Invalid pack availability: {mid}/{key}")
            require(exists or not available, f"Explicit clear source tile was filled: {mid}/{key}")
            path = texture_path(pack, manifest, mid, key)
            require(path.is_file() == available, f"Availability/file mismatch: {mid}/{key}")
            counts["keys_checked"] += 1
            if not exists:
                counts["source_explicit_clears_preserved"] += 1
            elif not available:
                # A source tile may legitimately become clear after mountain
                # cutouts and exterior cleanup; prove it independently.
                _, x, y = map(int, key.split("/"))
                require(builder.render(mid, x, y).getchannel("A").getbbox() is None,
                        f"Nonempty source-derived render omitted from pack: {mid}/{key}")
                false_transitions.append({"map_id": mid, "key": key, "reason": "Independently rendered fully transparent"})
            else:
                counts["output_texture_references"] += 1
    return {**counts, "source_true_to_clear": false_transitions,
            "source_true_to_clear_verified": len(false_transitions)}


def context_equality(builder, pack: Path | None, manifest: dict | None) -> dict:
    samples = []
    rows = {row["id"]: row for row in manifest["maps"]} if manifest else None
    for label, mid, x, y in SAMPLES:
        full = np.asarray(builder.render(mid, x, y, 2, 2))
        row = {"label": label, "map_id": mid, "top_left_key": f"7/{x}/{y}", "tiles": []}
        for dy in (0, 1):
            for dx in (0, 1):
                key = f"7/{x + dx}/{y + dy}"
                require(builder.maps[mid]["tiles"].get(key) is True,
                        f"Representative cell must be a real source texture: {mid}/{key}")
                individual = np.asarray(builder.render(mid, x + dx, y + dy))
                uninterrupted = full[dy * PIXELS:(dy + 1) * PIXELS, dx * PIXELS:(dx + 1) * PIXELS]
                difference = np.abs(individual.astype(np.int16) - uninterrupted.astype(np.int16))
                mismatch = int(np.any(difference != 0, axis=2).sum())
                require(mismatch == 0, f"Finite halo mismatch in {mid}/{key}: {mismatch} pixels")
                pack_matches = None
                if pack:
                    if rows[mid]["tiles"][key]:
                        with Image.open(texture_path(pack, manifest, mid, key)) as image:
                            image.load()
                            packaged = np.asarray(image)
                    else:
                        packaged = np.zeros_like(individual)
                    pack_matches = bool(np.array_equal(packaged, individual))
                    require(pack_matches, f"Packaged sample differs from independently rendered source: {mid}/{key}")
                row["tiles"].append({"key": key, "rgba_mismatch_pixels": mismatch,
                                     "max_channel_delta": int(difference.max()),
                                     "individual_rgba_sha256": hashlib.sha256(individual.tobytes()).hexdigest(),
                                     "packaged_rgba_matches": pack_matches})
        samples.append(row)
        print(json.dumps({"phase": "context_equality", "sample": label, "cells": 4, "status": "passed"}), flush=True)
    return {"neighborhoods": len(samples), "independent_native_cells": len(samples) * 4,
            "exact_rgba_equal": True, "samples": samples,
            "method": "Independent single-cell styling compared byte-for-byte against the same cell cropped from uninterrupted 2x2 styling"}


def boundary_statistics(pack: Path, manifest: dict) -> dict:
    """Measure every shared output edge and flag possible grid discontinuities.

    Adjacent native pixels can differ due to real source geography. These
    statistics never equate unlike pixel positions or fail a correct map merely
    because a road or coast crosses a tile boundary.
    """
    all_rows, flags = [], []
    for row in manifest["maps"]:
        mid = row["id"]
        strips = {}
        for key, available in row["tiles"].items():
            if not available:
                rgba = np.zeros((PIXELS, PIXELS, 4), dtype=np.uint8)
            else:
                with Image.open(texture_path(pack, manifest, mid, key)) as image:
                    image.load()
                    rgba = np.asarray(image)
                    require(image.mode == "RGBA" and image.size == (PIXELS, PIXELS), f"Unexpected boundary texture: {mid}/{key}")
            _, x, y = map(int, key.split("/"))
            strips[x, y] = {"left": rgba[:, :2].copy(), "right": rgba[:, -2:].copy(),
                            "top": rgba[:2].copy(), "bottom": rgba[-2:].copy()}
        for (x, y), a in sorted(strips.items()):
            for dx, dy, side_a, side_b in ((1, 0, "right", "left"), (0, 1, "bottom", "top")):
                if (x + dx, y + dy) not in strips:
                    continue
                aa = a[side_a].astype(np.int16)
                bb = strips[x + dx, y + dy][side_b].astype(np.int16)
                if dx:
                    inside_a, edge_a, edge_b, inside_b = aa[:, 0], aa[:, 1], bb[:, 0], bb[:, 1]
                else:
                    inside_a, edge_a, edge_b, inside_b = aa[0], aa[1], bb[0], bb[1]
                step = np.abs(edge_a - edge_b)
                nearby = .5 * (np.abs(inside_a - edge_a).astype(np.float32) + np.abs(edge_b - inside_b))
                mean = float(step.mean())
                interior = float(nearby.mean())
                fraction = float((step.max(axis=1) > 64).mean())
                record = {"map_id": mid, "a": f"7/{x}/{y}", "b": f"7/{x + dx}/{y + dy}",
                          "axis": "x" if dx else "y", "mean_abs_rgba_step": mean,
                          "nearby_mean_abs_rgba_step": interior, "fraction_max_channel_jump_above_64": fraction}
                all_rows.append(record)
                if mean > 32 and mean > max(interior * 3, 1) and fraction > .25:
                    flags.append(record)
    means = np.array([row["mean_abs_rgba_step"] for row in all_rows])
    return {"neighbor_pairs_measured": len(all_rows), "possible_discontinuity_flags": flags,
            "flag_count": len(flags),
            "mean_step_percentiles": {str(p): float(np.percentile(means, p)) for p in (0, 50, 95, 99, 100)} if len(means) else {},
            "method": "Every adjacent manifest cell compared at its shared outer pixel strip; internal one-pixel steps provide local context",
            "interpretation": "Statistical review flags are not automatic failures. Exact-context tests compare corresponding geography and provide the seam-invariance assertion.",
            "pairs": all_rows}


def recorded_context_guards(builder, pack: Path, manifest: dict) -> dict:
    """Anchor every recorded context seam to actual packaged inner strips."""
    raw = (pack / "seams.json").read_bytes()
    declared = {row["path"]: row for row in manifest["files"]}
    require("seams.json" in declared and hashlib.sha256(raw).hexdigest() == declared["seams.json"]["sha256"],
            "Recorded context evidence differs from package manifest")
    evidence = json.loads(raw.decode("utf-8-sig"))
    require(evidence["status"] == "passed" and evidence["mismatches"] == 0
            and evidence["strip_width_native_pixels"] == 4, "Invalid recorded context evidence")
    hashes = evidence["hashes"]
    require(set(hashes) == set(builder.maps), "Recorded context map coverage differs")
    clear = hashlib.sha256(bytes(PIXELS * 4 * 4)).hexdigest()
    rows = {row["id"]: row for row in manifest["maps"]}
    pairs = comparisons = inner_strips = 0
    for mid, source in builder.maps.items():
        require(set(hashes[mid]) == {key for key, exists in source["tiles"].items() if exists},
                f"Recorded context true-tile coverage differs: {mid}")
        for key, exists in source["tiles"].items():
            if not exists:
                continue
            if rows[mid]["tiles"][key]:
                path = texture_path(pack, manifest, mid, key)
                with Image.open(path) as image:
                    image.load()
                    require(image.mode == "RGBA" and image.size == (PIXELS, PIXELS),
                            f"Invalid packaged guard texture: {mid}/{key}")
                    rgba = np.asarray(image)
            else:
                rgba = np.zeros((PIXELS, PIXELS, 4), dtype=np.uint8)
            strips = {"left_inside": rgba[:, :4], "right_inside": rgba[:, -4:],
                      "top_inside": rgba[:4], "bottom_inside": rgba[-4:]}
            for side, pixels in strips.items():
                require(hashlib.sha256(pixels.tobytes()).hexdigest() == hashes[mid][key][side],
                        f"Packaged pixels differ from independently recorded context strip: {mid}/{key}/{side}")
                inner_strips += 1

        def guard(key, which):
            return hashes[mid][key][which] if source["tiles"][key] else clear

        for key in source["tiles"]:
            _, x, y = map(int, key.split("/"))
            for dx, dy, side, other in ((1, 0, "right", "left"), (0, 1, "bottom", "top")):
                neighbor = f"7/{x + dx}/{y + dy}"
                if neighbor not in source["tiles"]:
                    continue
                pairs += 1
                for position, opposite in (("outside", "inside"), ("inside", "outside")):
                    # An explicitly clear source cell has no rendered outside
                    # context. Its inside strip is genuinely clear, but its
                    # nonexistent outside strip must not erase land in the
                    # neighboring rendered cell. True/true pairs compare both
                    # directions; true/false pairs compare only true-outside
                    # against false-inside; false/false pairs need no pixels.
                    outside_key = key if position == "outside" else neighbor
                    if not source["tiles"][outside_key]:
                        continue
                    require(guard(key, side + "_" + position) == guard(neighbor, other + "_" + opposite),
                            f"Recorded full-catalog context mismatch: {mid}/{key}/{side}/{position}")
                    comparisons += 1
    require(evidence["neighbor_pairs"] == pairs and evidence["exact_rgba_strip_comparisons"] == comparisons,
            "Recorded context count differs from independently enumerated native adjacency")
    return {"status": "passed", "neighbor_pairs": pairs,
            "exact_rgba_strip_comparisons": comparisons, "packaged_inner_strips_checked": inner_strips,
            "strip_width_native_pixels": 4, "mismatches": 0,
            "seam_evidence_sha256": hashlib.sha256(raw).hexdigest(),
            "method": "Recheck both directional context hashes for true/true adjacency, true-outside against clear-inside for true/false adjacency, and all true-source inside strips against packaged RGBA; clear cells have no rendered outside context"}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--pack", type=Path)
    parser.add_argument("--output", type=Path, required=True, help="New JSON report file")
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError("Preserve earlier validation evidence; choose a new report file")
    generator_path = Path(__file__).with_name("generate_biome_automap.py")
    generator_raw = generator_path.read_bytes()
    generator = load_generator(generator_path)
    builder = generator.Builder(args.source)
    code_before = {name: generator_path.with_name(name).read_bytes()
                   for name in (generator_path.name, "biome_materials.py", "biome_roads.py")}
    module_hashes = {name: hashlib.sha256(raw).hexdigest() for name, raw in code_before.items()
                     if name != generator_path.name}
    manifest = json.loads((args.pack / "manifest.json").read_text(encoding="utf-8-sig")) if args.pack else None
    if manifest:
        require(manifest["generator_sha256"] == hashlib.sha256(generator_raw).hexdigest(),
                "Generator changed after this pack was built")
        require(manifest["settings"] == generator.SETTINGS, "Pack/settings differ from current frozen generator")
        require(manifest["module_sha256"] == module_hashes, "Material/road modules differ from frozen package provenance")
        for name, expected in module_hashes.items():
            require(hashlib.sha256((args.pack / name).read_bytes()).hexdigest() == expected,
                    f"Packaged generator helper differs from frozen source: {name}")
        require(manifest["provenance"]["source_manifest_sha256"] == hashlib.sha256(builder.data_bytes).hexdigest(),
                "Source catalog differs from pack provenance")
    started = time.monotonic()
    report = {"schema": 1, "status": "passed", "generator_sha256": hashlib.sha256(generator_raw).hexdigest(),
              "validator_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              "source_manifest_sha256": hashlib.sha256(builder.data_bytes).hexdigest(),
              "module_sha256": module_hashes,
              "settings": generator.SETTINGS, "geometry": native_geometry(builder.maps)}
    if manifest:
        report["pack_mapping"] = pack_mapping(builder, args.pack, manifest)
    report["context_equality"] = context_equality(builder, args.pack, manifest)
    if manifest:
        report["all_boundary_statistics"] = boundary_statistics(args.pack, manifest)
        report["all_recorded_context_guards"] = recorded_context_guards(builder, args.pack, manifest)
    for relative, expected in builder.hashes.items():
        require(hashlib.sha256((builder.source / relative).read_bytes()).hexdigest() == expected,
                f"Source changed during geometry validation: {relative}")
    require(generator_path.read_bytes() == generator_raw, "Generator changed during geometry validation")
    for name, raw in code_before.items():
        require(generator_path.with_name(name).read_bytes() == raw,
                f"Generator helper changed during geometry validation: {name}")
    report["source_hashes_rechecked"] = len(builder.hashes)
    report["elapsed_seconds"] = round(time.monotonic() - started, 3)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": "passed", "report": str(args.output),
                      "independent_native_cells": report["context_equality"]["independent_native_cells"],
                      "catalog_neighbor_pairs": report["geometry"]["catalog_neighbor_pairs"],
                      "elapsed_seconds": report["elapsed_seconds"]}), flush=True)


if __name__ == "__main__":
    main()
