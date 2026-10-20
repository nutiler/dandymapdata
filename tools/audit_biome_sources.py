"""Audit read-only source coverage for the reviewed DandyMap biome automap.

The source catalog is authoritative. Only the three outdoor datasets reviewed
by DandyMap/tools/AUTOMAP-OUTLINES.md are selected. This script does not infer
floor transforms, collision, walkability, routes, or additional map coverage.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import struct
import sys

from lupa import LuaRuntime
from PIL import Image, __version__ as pillow_version


SELECTED = ("local-azeroth", "local-kalimdor", "local-2991")
ENGINE_MAP_IDS = {"local-azeroth": 0, "local-kalimdor": 1, "local-2991": 2991}
NATIVE_ZOOM = 7
TILE_SIZE = 512
ADT_YARDS = 1600 / 3
KEY_PATTERN = re.compile(r"([0-7])/(\d+)/(\d+)\Z")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def snapshot(root: Path) -> dict[str, dict[str, int]]:
    result = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"Source symlink needs separate review: {path}")
        if path.is_file():
            stat = path.stat()
            result[path.relative_to(root).as_posix()] = {
                "bytes": stat.st_size, "mtime_ns": stat.st_mtime_ns,
            }
    return result


def number(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"Invalid finite number for {label}: {value!r}")
    return value


def tga_header(path: Path) -> dict[str, int]:
    with path.open("rb") as stream:
        header = stream.read(18)
    if len(header) != 18:
        raise ValueError(f"Truncated TGA: {path}")
    ident, color_map, kind = header[:3]
    width, height, bits, descriptor = struct.unpack_from("<HHBB", header, 12)
    if color_map != 0 or kind != 2 or bits != 32 or descriptor & 15 != 8:
        raise ValueError(f"Expected uncompressed true-color RGBA TGA: {path}")
    if (width, height) != (TILE_SIZE, TILE_SIZE):
        raise ValueError(f"Expected native-sized source texture: {path}: {width}x{height}")
    expected = 18 + ident + width * height * 4
    if path.stat().st_size < expected:
        raise ValueError(f"Truncated TGA pixel payload: {path}")
    return {"width": width, "height": height, "bits": bits, "alpha_bits": descriptor & 15,
            "origin": "top-left" if descriptor & 32 else "bottom-left"}


def audit(source: Path, output: Path) -> dict:
    source = source.resolve(strict=True)
    output = output.resolve()
    if not source.is_dir() or output == source or source in output.parents:
        raise ValueError("Audit output must be a separate directory outside the source pack")
    if output.exists() and any(output.iterdir()):
        raise FileExistsError("Preserve earlier audit evidence; choose an empty output directory")
    output.mkdir(parents=True, exist_ok=True)
    before = snapshot(source)
    source_hashes: dict[str, dict] = {}

    def hashed(relative: str) -> bytes:
        path = source / relative
        raw = path.read_bytes()
        source_hashes[relative] = {"bytes": len(raw), "sha256": sha256(raw)}
        return raw

    manifest_raw = hashed("Data.lua")
    lua = LuaRuntime(unpack_returned_tuples=True)
    lua.execute(manifest_raw.decode("utf-8-sig"))
    catalog = lua.globals().DANDEMapData
    if catalog is None or catalog.version != 1 or catalog.maps is None or catalog.tiles is None:
        raise ValueError("Unsupported source catalog schema")
    wmo = json.loads(hashed("WMORecords.json").decode("utf-8-sig"))
    if not isinstance(wmo, dict):
        raise ValueError("Expected WMO records object")
    for name in ("WMOExports.lua", "DandyMapData.toc", "README.md", "Ocean.tga"):
        if (source / name).is_file():
            hashed(name)
    metadata_count = 0
    for path in sorted((source / "Metadata").glob("*.json")):
        relative = path.relative_to(source).as_posix()
        json.loads(hashed(relative).decode("utf-8-sig"))
        metadata_count += 1

    map_rows, selected_tiles, header_counts = [], [], Counter()
    seen_maps = set()
    total_true = total_false = native_true = native_false = checked_files = 0
    for _, entry in sorted(catalog.maps.items()):
        map_id = entry.id
        if not isinstance(map_id, str) or map_id in seen_maps or not isinstance(entry.name, str):
            raise ValueError(f"Invalid or duplicate source dataset: {map_id!r}")
        seen_maps.add(map_id)
        bounds = {name: number(entry[name], f"{map_id}.{name}") for name in ("left", "top", "right", "bottom")}
        if bounds["right"] <= bounds["left"] or bounds["bottom"] <= bounds["top"]:
            raise ValueError(f"Empty map bounds: {map_id}")
        if entry.textureRoot != "Interface\\AddOns\\DandyMapData\\Tiles\\" + map_id + "\\" or entry.extension != ".tga":
            raise ValueError(f"Unexpected source texture addressing: {map_id}")
        tiles = catalog.tiles[map_id]
        if tiles is None:
            raise ValueError(f"Missing tile catalog: {map_id}")
        counts = {"true": 0, "false": 0, "native_true": 0, "native_false": 0}
        clear_keys = []
        for key, exists in sorted(tiles.items()):
            match = KEY_PATTERN.fullmatch(key) if isinstance(key, str) else None
            if match is None or not isinstance(exists, bool):
                raise ValueError(f"Invalid catalog tile entry: {map_id}: {key!r}={exists!r}")
            zoom, x, y = map(int, match.groups())
            span = 2 ** (NATIVE_ZOOM - zoom)
            # Coarse tiles can extend beyond bounds, but must intersect the map.
            if not (x * span < bounds["right"] and (x + 1) * span > bounds["left"]
                    and y * span < bounds["bottom"] and (y + 1) * span > bounds["top"]):
                raise ValueError(f"Tile does not intersect source map bounds: {map_id}/{key}")
            counts["true" if exists else "false"] += 1
            if zoom == NATIVE_ZOOM:
                counts["native_true" if exists else "native_false"] += 1
                if not exists:
                    clear_keys.append(key)
            if not exists:
                continue
            relative = f"Tiles/{map_id}/{key}.tga"
            path = source / relative
            if not path.is_file():
                raise FileNotFoundError(f"Missing authoritative catalog texture: {relative}")
            header = tga_header(path)
            header_counts[f'{header["width"]}x{header["height"]}/{header["bits"]}bit/{header["alpha_bits"]}alpha'] += 1
            checked_files += 1
            if map_id in SELECTED and zoom == NATIVE_ZOOM:
                hashed(relative)
                with Image.open(path) as image:
                    image.load()
                    if image.mode != "RGBA" or image.size != (TILE_SIZE, TILE_SIZE):
                        raise ValueError(f"Decoded RGBA source mismatch: {relative}")
                    alpha_min, alpha_max = image.getchannel("A").getextrema()
                selected_tiles.append({
                    "map_id": map_id, "key": key, "source": relative,
                    "sha256": source_hashes[relative]["sha256"], "bytes": path.stat().st_size,
                    "native_zoom": NATIVE_ZOOM, "width": TILE_SIZE, "height": TILE_SIZE,
                    "tile_bounds": {"left": x, "top": y, "right": x + 1, "bottom": y + 1},
                    "world_bounds": {"north": (32 - y) * ADT_YARDS, "west": (32 - x) * ADT_YARDS,
                                     "south": (31 - y) * ADT_YARDS, "east": (31 - x) * ADT_YARDS},
                    "alpha_min": alpha_min, "alpha_max": alpha_max,
                })
        selected = map_id in SELECTED
        reason = None if selected else (
            "Composed WMO export: no reviewed biome-style treatment or independent floor artwork/transforms. "
            "The existing origin-placed WMO transform is preserved but is outside reviewed automap scope."
            if map_id.startswith("local-wmo-") else
            "Outside the three datasets explicitly reviewed by the existing automap pipeline. "
            "No additional style/coverage review is inferred from catalog presence."
        )
        row = {"id": map_id, "name": entry.name, "bounds": bounds, "source_texture_root": entry.textureRoot,
               "source_extension": entry.extension, "selected": selected,
               "selected_zoom": NATIVE_ZOOM if selected else None,
               "selected_tiles": counts["native_true"] if selected else 0,
               "skipped_reason": reason, "tile_counts": counts,
               "native_explicit_clear_keys": sorted(clear_keys),
               "floor_support": "Outdoor native ADT space; no floor transform" if selected else
                                "No independent floor separation in source catalog"}
        if selected:
            row["engine_map_id"] = ENGINE_MAP_IDS[map_id]
        if map_id in wmo:
            row["preserved_wmo_metadata"] = wmo[map_id]
        map_rows.append(row)
        total_true += counts["true"]
        total_false += counts["false"]
        native_true += counts["native_true"]
        native_false += counts["native_false"]
    if not set(SELECTED).issubset(seen_maps):
        raise ValueError(f"Missing reviewed source datasets: {sorted(set(SELECTED) - seen_maps)}")

    # Read the separate core city catalog for an explicit, authoritative exclusion.
    workspace = Path(__file__).resolve().parents[2]
    city_path = workspace / "DandyMap" / "addons" / "DandyMap" / "CityTerrainData.lua"
    city_exclusions = []
    if city_path.is_file():
        city_raw = city_path.read_bytes()
        city_ns = lua.table()
        lua.execute(city_raw.decode("utf-8-sig"), "biome-source-audit", city_ns)
        for _, city in city_ns.CityTerrain.items():
            city_exclusions.append({"id": city.id, "parent_map_id": city.mapID,
                                    "tile_count": len(list(city.tiles.items())),
                                    "left": city.left, "top": city.top, "span": city.span,
                                    "reason": "Separately composited interior city artwork is outside reviewed automap style coverage."})
        city_catalog = {"path": city_path.relative_to(workspace).as_posix(), "sha256": sha256(city_raw)}
    else:
        raise FileNotFoundError("Separate city catalog is required to audit interior exclusions")

    # Every hashed byte is read again; the complete installed source is also
    # compared by file inventory, sizes, and nanosecond modification timestamps.
    for relative, record in source_hashes.items():
        if sha256((source / relative).read_bytes()) != record["sha256"]:
            raise AssertionError(f"Source changed during audit: {relative}")
    after = snapshot(source)
    if before != after:
        raise AssertionError("Installed source file inventory/stat snapshot changed during audit")
    script_raw = Path(__file__).read_bytes()
    coverage = {
        "schema": 1, "status": "passed", "source_catalog_schema": 1,
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "generator": {"path": "DandyMapData/tools/audit_biome_sources.py", "sha256": sha256(script_raw),
                      "python": sys.version, "pillow": pillow_version},
        "source": str(source), "scope_authority": "DandyMap/tools/AUTOMAP-OUTLINES.md",
        "selected_maps": list(SELECTED), "native_zoom": NATIVE_ZOOM, "source_tile_size": TILE_SIZE,
        "coordinate_contract": {
            "orientation": "Unrotated native ADT image, east/right and south/down",
            "world_to_tile_x": "32 - west / (1600/3)",
            "world_to_tile_y": "32 - north / (1600/3)",
            "adt_world_yards": ADT_YARDS,
            "tile_address": "zoom/x/y; native zoom remains 7 at every display scale",
            "explicit_false": "Known clear/ocean tile; do not use larger terrain fallback",
            "missing_entry": "Unknown tile; normal native/source fallback semantics remain distinct",
            "floors": "No floor field in catalog; do not invent per-floor placement or infer WMO floor relationships",
            "wmo": "Source X runs south and Y west; existing runtime rotates clockwise. Do not bake another rotation.",
        },
        "summary": {"catalog_maps": len(map_rows), "selected_maps": len(SELECTED),
                    "skipped_maps": len(map_rows) - len(SELECTED), "catalog_true_tiles": total_true,
                    "catalog_false_tiles": total_false, "native_true_tiles": native_true,
                    "native_false_tiles": native_false, "selected_native_tiles": len(selected_tiles),
                    "selected_explicit_clear_native_tiles": sum(row["tile_counts"]["native_false"] for row in map_rows if row["selected"]),
                    "all_true_reference_headers_checked": checked_files, "selected_rgba_images_decoded": len(selected_tiles),
                    "wmo_composed_datasets": len(wmo), "wmo_metadata_files": metadata_count,
                    "separate_city_datasets_excluded": len(city_exclusions),
                    "separate_city_tiles_excluded": sum(city["tile_count"] for city in city_exclusions)},
        "header_counts": dict(sorted(header_counts.items())), "maps": map_rows,
        "selected_tiles": selected_tiles, "separate_city_exclusions": city_exclusions,
        "separate_city_catalog": city_catalog,
        "source_immutability": {"passed": True, "all_source_file_stat_snapshots_equal": True,
                                "hashed_sources_rechecked": len(source_hashes),
                                "source_files_in_baseline": len(before),
                                "source_bytes_in_baseline": sum(row["bytes"] for row in before.values())},
        "limits": ["Image-derived terrain treatment is not verified collision or navigation data.",
                   "The 18 composed WMO exports do not provide independent floor artwork or floor transforms.",
                   "Outdoor city surfaces inside selected ADT cells are included; separate Ironforge/Undercity interiors are excluded."],
    }
    write_json(output / "installed-source-baseline.json", {"schema": 1, "source": str(source), "files": before})
    write_json(output / "source-hashes.json", {"schema": 1, "files": dict(sorted(source_hashes.items()))})
    write_json(output / "coverage.json", coverage)
    return coverage["summary"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps({"phase": "auditing_source", "source": str(args.source)}, ensure_ascii=False), flush=True)
    summary = audit(args.source, args.output)
    print(json.dumps({"status": "passed", "output": str(args.output), **summary}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
