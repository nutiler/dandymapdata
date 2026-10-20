"""Read-only independent validation of a core-ready Outline Lite artwork bundle.

The namespace manifest uses DandyMap's existing bundled-outline interface. Native
tile geometry is compared with the immutable approved master, not inferred from
image contents. This artwork is never collision or walkability data.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
from pathlib import Path, PurePosixPath
import re
import struct
import time
import zipfile

from lupa import LuaRuntime, lua_type
import numpy as np
from PIL import Image


NATIVE_ZOOM = 7
TILE_SIZE = 64
SOURCE_SIZE = 512
EXPECTED_TRUE = 1181
EXPECTED_FALSE = 615
EXPECTED_MAPS = {"local-azeroth", "local-kalimdor", "local-2991"}
TARGET_BYTES = 1024 * 1024
MANIFEST_NAME = "AutomapOutlineData.lua"


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def safe_path(value: object) -> str:
    require(isinstance(value, str) and bool(value), "Missing payload path")
    path = PurePosixPath(value)
    require(not path.is_absolute() and value == path.as_posix()
            and all(part not in ("", ".", "..") for part in path.parts)
            and re.search(r"[\\:\x00-\x1f]", value) is None,
            f"Unsafe payload path: {value!r}")
    return value


def map_rows(value: dict) -> dict:
    rows = value.get("maps")
    require(isinstance(rows, list), "JSON manifest maps must be a list")
    result = {row["id"]: row for row in rows}
    require(len(result) == len(rows) and set(result) == EXPECTED_MAPS,
            "Missing, duplicate or unsupported map identities")
    return result


def validate_coordinates(master: dict, manifest: dict) -> dict:
    old, rows = map_rows(master), map_rows(manifest)
    require(master["native_zoom"] == manifest["native_zoom"] == NATIVE_ZOOM,
            "Native zoom must remain 7")
    require(master["tile_size"] == SOURCE_SIZE and manifest["tile_size"] == TILE_SIZE,
            "Lite output must be 64px from the approved 512px master")
    require(manifest["source_tile_size"] == SOURCE_SIZE, "Wrong source tile basis")
    revision = manifest["asset_revision"]
    require(re.fullmatch(r"[a-zA-Z0-9._-]+", revision) is not None, "Unsafe asset revision")
    total_true = total_false = pairs = roundtrips = 0
    report = {}
    for mid, row in sorted(rows.items()):
        previous = old[mid]
        for key in ("id", "name", "left", "top", "right", "bottom", "zoom"):
            require(row[key] == previous[key], f"Map geometry or identity changed: {mid}.{key}")
        require(row["zoom"] == NATIVE_ZOOM, f"Non-native map zoom: {mid}")
        require(row["tiles"] == previous["tiles"], f"Tile coverage or explicit empty entries changed: {mid}")
        prefix = f"Interface\\AddOns\\DandyMap\\Media\\AutomapOutlines\\{revision}\\{mid}\\"
        require(row["textureRoot"] == prefix, f"Wrong core-ready texture root: {mid}")
        require(row.get("extension", ".tga") == ".tga", f"Wrong texture extension: {mid}")
        for field in ("left", "top", "right", "bottom"):
            require(type(row[field]) in (int, float) and math.isfinite(row[field]), f"Nonfinite bounds: {mid}")
        require(0 <= row["left"] < row["right"] <= 64
                and 0 <= row["top"] < row["bottom"] <= 64, f"Invalid map bounds: {mid}")
        true_count = false_count = map_pairs = 0
        for key, available in row["tiles"].items():
            require(re.fullmatch(r"7/(?:0|[1-9][0-9]*)/(?:0|[1-9][0-9]*)", key) is not None
                    and type(available) is bool, f"Invalid native tile address or boolean: {mid}/{key}")
            _, x, y = map(int, key.split("/"))
            require(row["left"] <= x < row["right"] and row["top"] <= y < row["bottom"],
                    f"Tile outside original bounds: {mid}/{key}")
            true_count += available
            false_count += not available
            map_pairs += sum(f"7/{x + dx}/{y + dy}" in row["tiles"] for dx, dy in ((1, 0), (0, 1)))
            for ox in (0, .5 / TILE_SIZE, .5, 1 - .5 / TILE_SIZE, 1):
                for oy in (0, .5 / TILE_SIZE, .5, 1 - .5 / TILE_SIZE, 1):
                    tx, ty = x + ox, y + oy
                    north, west = (32 - ty) * (1600 / 3), (32 - tx) * (1600 / 3)
                    require(abs(32 - west / (1600 / 3) - tx) < 1e-10
                            and abs(32 - north / (1600 / 3) - ty) < 1e-10,
                            f"World/texel coordinate round trip failed: {mid}/{key}")
                    roundtrips += 1
        total_true += true_count
        total_false += false_count
        pairs += map_pairs
        report[mid] = {"textures": true_count, "explicit_empty": false_count,
                       "native_neighbor_pairs": map_pairs, "coordinates_equal_master": True}
    require((total_true, total_false) == (EXPECTED_TRUE, EXPECTED_FALSE), "Approved coverage count changed")
    return {"maps": report, "textures": total_true, "explicit_empty": total_false,
            "native_neighbor_pairs": pairs, "world_texel_roundtrips": roundtrips,
            "empty_distinct_from_missing": True}


def to_python(value):
    if lua_type(value) == "table":
        return {key: to_python(item) for key, item in value.items()}
    return value


def validate_lua(raw: bytes, manifest: dict) -> dict:
    text = raw.decode("utf-8-sig")
    require(f"Outline Lite {manifest['version']}." in text.splitlines()[0],
            "Lua manifest must identify its version")
    require(re.search(r"local\s+_,\s*ns\s*=\s*\.\.\.", text) is not None,
            "Bundled outline manifest must use the addon namespace")
    require(re.search(r"ns\.AutomapOutlines\s*=\s*\{", text) is not None,
            "Missing bundled outline registration")
    stripped = re.sub(r"--[^\n]*", "", text)
    require(re.search(r"\b(?:function|require|dofile|loadfile|CreateFrame|SavedVariables)\b", stripped) is None,
            "Runtime behavior must not be embedded in the artwork registration")
    lua = LuaRuntime(unpack_returned_tuples=True, max_memory=8 * 1024 * 1024)
    runner = lua.eval("function(code) local e={}; local ns={}; "
                      "local f,err=load(code,'outline-lite','t',e); if not f then error(err) end; "
                      "f('DandyMap',ns); return e,ns end")
    environment, namespace = runner(text)
    require(not list(environment.items()), "Artwork registration wrote globals")
    ns = to_python(namespace)
    require(set(ns) == {"AutomapOutlines"}, "Artwork registration wrote unexpected namespace keys")
    expected = map_rows(manifest)
    actual = ns["AutomapOutlines"]
    require(set(actual) == set(expected), "Lua map coverage differs from JSON")
    for mid, row in expected.items():
        for key in ("zoom", "textureRoot", "tiles"):
            require(actual[mid][key] == row[key], f"Lua runtime registration differs: {mid}.{key}")
        for key in ("id", "name", "left", "top", "right", "bottom"):
            if key in actual[mid]:
                require(actual[mid][key] == row[key], f"Additive Lua metadata differs: {mid}.{key}")
        for key, value in (("tile_size", TILE_SIZE), ("source_tile_size", SOURCE_SIZE),
                           ("asset_revision", manifest["asset_revision"])):
            require(actual[mid].get(key) == row.get(key) == value,
                    f"Lua artwork resolution or revision differs: {mid}.{key}")
    return {"namespace_only": True, "core_bundled_interface": "ns.AutomapOutlines", "maps": len(expected)}


def validate_texture(raw: bytes, relative: str) -> tuple[dict, np.ndarray]:
    require(len(raw) >= 18, f"Truncated TGA: {relative}")
    fields = struct.unpack("<BBBHHBHHHHBB", raw[:18])
    _, cmap, kind, _, _, _, xorigin, yorigin, width, height, depth, descriptor = fields
    require(cmap == 0 and kind == 2, f"Require verified uncompressed true-color TGA: {relative}")
    require((width, height, depth, descriptor & 15) == (TILE_SIZE, TILE_SIZE, 32, 8),
            f"Wrong dimension, depth or alpha channel: {relative}")
    require(xorigin == yorigin == 0 and not (descriptor & 0x10), f"Unexpected TGA tile orientation: {relative}")
    with Image.open(io.BytesIO(raw)) as image:
        image.load()
        require(image.mode == "RGBA" and image.size == (TILE_SIZE, TILE_SIZE), f"Wrong decoded TGA: {relative}")
        rgba = np.asarray(image)
    visible = rgba[..., 3] > 0
    require(np.all(rgba[visible, :3] == 255), f"Colored fills or terrain remain in Lite outlines: {relative}")
    require(np.all(rgba[~visible, :3] == 0), f"Invalid RGB remnants in transparent pixels: {relative}")
    return {"transparent_pixels": int((~visible).sum()), "line_pixels": int(visible.sum()),
            "fully_clear_retained_tile": not bool(visible.any()),
            "graded_pixels": int(((rgba[..., 3] > 0) & (rgba[..., 3] < 255)).sum())}, rgba


def validate_zip(archive: Path, payload: dict[str, bytes]) -> dict:
    with zipfile.ZipFile(archive) as package:
        names = package.namelist()
        require(len(names) == len(set(names)), "Duplicate ZIP entries")
        require(set(names) == set(payload), "ZIP payload differs from core-ready file inventory")
        require(package.testzip() is None, "ZIP CRC validation failed")
        for name in names:
            safe_path(name)
            info = package.getinfo(name)
            require(not info.is_dir() and info.file_size == len(payload[name]), f"ZIP member dimension mismatch: {name}")
            require(package.read(name) == payload[name], f"ZIP member bytes differ: {name}")
    size = archive.stat().st_size
    return {"files": len(payload), "extracted_bytes": sum(map(len, payload.values())),
            "zip_bytes": size, "zip_sha256": sha(archive.read_bytes()), "zip_matches_staging": True,
            "download_target_bytes": TARGET_BYTES, "download_target_met": size <= TARGET_BYTES,
            "download_over_target_bytes": max(0, size - TARGET_BYTES)}


def validate_guards(guards: dict, rows: dict, decoded: dict[str, np.ndarray]) -> dict:
    """Bind crop guards to packaged texels, then compare the same world samples.

    Adjacent edge pixels differ in world position. A tile's padded outside strip
    must equal its neighbor's actual inside strip instead. Known false entries
    have clear interiors; missing entries are unknown and are not compared.
    """
    expected = {mid + "/" + key for mid, row in rows.items() for key, exists in row["tiles"].items() if exists}
    require(set(guards) == expected == set(decoded), "Seam guards do not cover every actual texture")
    sides = {"left_inside": lambda a: a[:, :1], "right_inside": lambda a: a[:, -1:],
             "top_inside": lambda a: a[:1, :], "bottom_inside": lambda a: a[-1:, :]}
    for address, rgba in decoded.items():
        require(set(guards[address]) == {side + "_" + position for side in ("left", "right", "top", "bottom")
                                        for position in ("inside", "outside")}, f"Incomplete padded guards: {address}")
        for name, cut in sides.items():
            require(guards[address][name] == sha(cut(rgba).tobytes()), f"Seam guard differs from packaged texels: {address}/{name}")
    clear = sha(bytes(TILE_SIZE * 4))
    coordinate_pairs = comparisons = 0
    for mid, row in rows.items():
        for key, exists in row["tiles"].items():
            _, x, y = map(int, key.split("/"))
            for dx, dy, side, opposite in ((1, 0, "right", "left"), (0, 1, "bottom", "top")):
                neighbor = f"7/{x + dx}/{y + dy}"
                if neighbor not in row["tiles"]:
                    continue
                coordinate_pairs += 1
                a, b = guards.get(mid + "/" + key), guards.get(mid + "/" + neighbor)
                if a:
                    expected_inside = b[opposite + "_inside"] if b else clear
                    require(a[side + "_outside"] == expected_inside,
                            f"Padded same-world seam mismatch: {mid}/{key} {side} outside")
                    comparisons += 1
                if b:
                    expected_inside = a[side + "_inside"] if a else clear
                    require(b[opposite + "_outside"] == expected_inside,
                            f"Padded same-world seam mismatch: {mid}/{neighbor} {opposite} outside")
                    comparisons += 1
    return {"status": "passed", "native_neighbor_pairs": coordinate_pairs,
            "same_world_rgba_strip_comparisons": comparisons, "mismatches": 0,
            "guard_inside_strips_bound_to_packaged_textures": len(decoded) * 4,
            "explicit_empty_interiors_compared_as_clear": True,
            "adjacent_border_pixels_are_distinct_coordinates": True}


def validate(master: Path, stage: Path, manifest_path: Path, archive: Path, seam_audit: Path | None = None) -> dict:
    started = time.monotonic()
    old = read_json(master / "manifest.json")
    manifest = read_json(manifest_path)
    coordinates = validate_coordinates(old, manifest)
    rows = map_rows(manifest)
    expected_refs = {f"Media/AutomapOutlines/{manifest['asset_revision']}/{mid}/{key}.tga"
                     for mid, row in rows.items() for key, exists in row["tiles"].items() if exists}
    payload = {path.relative_to(stage).as_posix(): path.read_bytes()
               for path in sorted(stage.rglob("*")) if path.is_file()}
    require(set(payload) == expected_refs | {MANIFEST_NAME}, "Core-ready contains missing or extraneous player-facing files")
    require(not any(path.is_symlink() for path in stage.rglob("*")), "Core-ready cannot contain symlinks")
    inventory = manifest["files"]
    require(isinstance(inventory, list), "Sidecar files must be a list")
    file_rows = {safe_path(row["path"]): row for row in inventory}
    require(len(file_rows) == len(inventory) and set(file_rows) == set(payload), "Sidecar file inventory differs from payload")
    alpha = {"transparent_pixels": 0, "line_pixels": 0, "fully_clear_retained_tiles": 0, "graded_pixels": 0}
    decoded = {}
    for name, raw in payload.items():
        require(file_rows[name]["bytes"] == len(raw) and file_rows[name]["sha256"] == sha(raw), f"File hash or bytes mismatch: {name}")
        if name in expected_refs:
            result, rgba = validate_texture(raw, name)
            address = name.split("/", 3)[-1][:-4]
            decoded[address] = rgba
            for key in ("transparent_pixels", "line_pixels", "graded_pixels"):
                alpha[key] += result[key]
            alpha["fully_clear_retained_tiles"] += result["fully_clear_retained_tile"]
    require(alpha["transparent_pixels"] > 0 and alpha["graded_pixels"] > 0, "Transparent graded artwork was lost")
    require(alpha["line_pixels"] < EXPECTED_TRUE * TILE_SIZE * TILE_SIZE * .5, "Artwork is broadly filled instead of outlines")
    lua = validate_lua(payload[MANIFEST_NAME], manifest)
    packaged = validate_zip(archive, payload)
    seams = {"native_neighbor_pairs": coordinates["native_neighbor_pairs"],
             "adjacent_border_pixels_are_distinct_coordinates": True,
             "note": "No equality is expected between adjacent edge texels; padded-context validation is required."}
    if seam_audit:
        guard = read_json(seam_audit)
        seams = validate_guards(guard, rows, decoded)
        require(seams["native_neighbor_pairs"] == coordinates["native_neighbor_pairs"], "Seam coordinate coverage differs")
        seams.update({"padded_context_report": str(seam_audit.resolve()),
                      "report_sha256": sha(seam_audit.read_bytes())})
    return {"schema": 1, "status": "passed", "version": manifest["version"],
            "stage": str(stage.resolve()), "archive": str(archive.resolve()),
            "manifest_sha256": sha(manifest_path.read_bytes()), "master_manifest_sha256": sha((master / "manifest.json").read_bytes()),
            "tile_size": TILE_SIZE, "source_tile_size": SOURCE_SIZE, "native_zoom": NATIVE_ZOOM,
            "coordinates": coordinates, "alpha": alpha, "runtime_registration": lua,
            "package": packaged, "seams": seams,
            "installed": False, "uploaded": False, "elapsed_seconds": round(time.monotonic() - started, 3)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--master", type=Path, required=True)
    parser.add_argument("--stage", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--seam-audit", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    require(not args.output.exists(), "Use a fresh audit output path")
    report = validate(args.master, args.stage, args.manifest, args.archive, args.seam_audit)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": report["status"], **report["package"]}, sort_keys=True))


if __name__ == "__main__":
    main()
