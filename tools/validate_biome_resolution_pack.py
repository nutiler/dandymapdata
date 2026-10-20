"""Independently validate the selected 128-pixel biome addon against its master.

This reads the immutable 512-pixel master, the reviewed 128-pixel comparison
variant, and the new addon staging. It does not render, recolor, install,
integrate, upload, or modify any input. Native map coordinates remain zoom 7.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import io
import json
import math
from pathlib import Path, PurePosixPath
import re
import struct
import sys
import time

from lupa import LuaRuntime, lua_type
import numpy as np
from PIL import Image


NAME = "DandyMapAutomapBiomes"
VERSION = "1.0.0-local.2"
REVISION = "biome-v1-128"
MAPS = {"local-azeroth", "local-kalimdor", "local-2991"}
TILE_SIZE = 128
SOURCE_SIZE = 512
NATIVE_ZOOM = 7
EXPECTED_TRUE = 1181
EXPECTED_FALSE = 615


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def digest_file(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def snapshot(root: Path) -> dict:
    result = {}
    for path in sorted(root.rglob("*")):
        require(not path.is_symlink(), f"Input contains a symlink: {path}")
        if path.is_file():
            before = path.stat()
            checksum = digest_file(path)
            after = path.stat()
            require((before.st_size, before.st_mtime_ns) == (after.st_size, after.st_mtime_ns),
                    f"Input changed while hashing: {path}")
            result[path.relative_to(root).as_posix()] = {
                "bytes": before.st_size, "mtime_ns": before.st_mtime_ns, "sha256": checksum,
            }
    return result


def safe_relative(value: object) -> str:
    require(isinstance(value, str) and bool(value), "Missing manifest path")
    path = PurePosixPath(value)
    require(not path.is_absolute() and value == path.as_posix()
            and all(part not in (".", "..", "") for part in path.parts)
            and not re.search(r'[\\:\x00-\x1f]', value), f"Unsafe manifest path: {value!r}")
    return value


def validate_settings(master: dict, selected: dict) -> dict:
    require(isinstance(master, dict) and isinstance(selected, dict), "Settings must be objects")
    require(selected.get("tile_size") == TILE_SIZE and selected.get("source_tile_size") == SOURCE_SIZE,
            "Settings must distinguish 128 artwork from 512 source artwork")
    reduced = copy.deepcopy(selected)
    reduction = reduced.pop("resolution_reduction", None)
    require(isinstance(reduction, dict) and bool(reduction), "Missing resolution derivation settings")
    require(reduction.get("factor") == 4 and reduction.get("neighbor_halo_source_pixels") == 32,
            "Selected derivation must retain the reviewed factor-4 reduction and 32-source-pixel neighbor context")
    require(reduced.pop("source_tile_size") == SOURCE_SIZE, "Wrong source resolution")
    reduced["tile_size"] = SOURCE_SIZE
    require(reduced == master, "Approved style settings changed beyond the declared resolution derivation")
    return {"approved_settings_unchanged": True, "normalized_resolution_only": True,
            "upstream_classification_source_halo": master.get("source_halo"),
            "resolution_reduction": reduction,
            "preserved_style_fields": sorted(master)}


def validate_map_contract(master: dict, variant: dict, selected: dict) -> dict:
    master_rows = {row["id"]: row for row in master["maps"]}
    variant_rows = {row["id"]: row for row in variant["maps"]}
    rows = {row["id"]: row for row in selected["maps"]}
    require(len(master_rows) == len(master["maps"]) and len(variant_rows) == len(variant["maps"])
            and len(rows) == len(selected["maps"]), "Duplicate map identities")
    require(set(rows) == set(master_rows) == set(variant_rows), "Map IDs changed from master/selected variant")
    total_true = total_false = roundtrips = pairs = 0
    max_error = 0.0
    result = {}
    yards = 1600 / 3
    offsets = (0, .5 / TILE_SIZE, .5, (TILE_SIZE - .5) / TILE_SIZE, 1)
    for mid, row in sorted(rows.items()):
        for key in ("id", "name", "left", "top", "right", "bottom", "zoom"):
            require(row[key] == master_rows[mid][key] == variant_rows[mid][key],
                    f"Map identity, bounds or native zoom changed: {mid}.{key}")
        require(row["zoom"] == NATIVE_ZOOM, f"Native zoom must remain 7: {mid}")
        require(row["tiles"] == master_rows[mid]["tiles"] == variant_rows[mid]["tiles"],
                f"Tile indexes or explicit false coverage changed: {mid}")
        expected_root = f"Interface\\AddOns\\{NAME}\\Tiles\\{REVISION}\\{mid}\\"
        require(row.get("textureRoot") == expected_root and row.get("extension") == ".tga",
                f"Revisioned selected-128 texture path mismatch: {mid}")
        for field in ("left", "top", "right", "bottom"):
            require(type(row[field]) in (int, float) and math.isfinite(row[field]), f"Invalid map bounds: {mid}")
        require(0 <= row["left"] < row["right"] <= 64 and 0 <= row["top"] < row["bottom"] <= 64,
                f"Invalid native map bounds: {mid}")
        true_count = false_count = map_pairs = 0
        for key, exists in row["tiles"].items():
            require(isinstance(key, str) and re.fullmatch(r"7/(?:0|[1-9][0-9]*)/(?:0|[1-9][0-9]*)", key)
                    and type(exists) is bool, f"Invalid native key/availability: {mid}/{key}")
            _, x, y = map(int, key.split("/"))
            require(row["left"] <= x < row["right"] and row["top"] <= y < row["bottom"],
                    f"Tile lies outside original native bounds: {mid}/{key}")
            true_count += exists
            false_count += not exists
            for dx, dy in ((1, 0), (0, 1)):
                if f"7/{x + dx}/{y + dy}" in row["tiles"]:
                    map_pairs += 1
            for ox in offsets:
                for oy in offsets:
                    tx, ty = x + ox, y + oy
                    north, west = (32 - ty) * yards, (32 - tx) * yards
                    rx, ry = 32 - west / yards, 32 - north / yards
                    error = max(abs(rx - tx), abs(ry - ty))
                    require(error < 1e-10, f"Selected texture texel/world round trip failed: {mid}/{key}")
                    max_error = max(max_error, error)
                    roundtrips += 1
        total_true += true_count
        total_false += false_count
        pairs += map_pairs
        result[mid] = {"true_textures": true_count, "explicit_false_tiles": false_count,
                       "all_keys_equal_to_master_and_variant": True, "neighbor_coordinate_pairs": map_pairs}
    return {"maps": result, "true_textures": total_true, "explicit_false_tiles": total_false,
            "neighbor_coordinate_pairs": pairs, "texel_world_roundtrips": roundtrips,
            "max_tile_unit_roundtrip_error": max_error,
            "coordinate_basis": "Original ADT cells, native zoom 7; east/right, south/down; 1600/3 world yards per cell"}


def validate_tga(raw: bytes, label: str) -> dict:
    require(len(raw) >= 18, f"Truncated TGA header: {label}")
    ident, color_map, kind = raw[:3]
    width, height, bits, descriptor = struct.unpack_from("<HHBB", raw, 12)
    require(color_map == 0 and kind == 2 and bits == 32,
            f"Selected texture must be uncompressed true-color RGBA TGA: {label}")
    require((width, height) == (TILE_SIZE, TILE_SIZE), f"Selected texture dimensions must be 128x128: {label}")
    require(descriptor & 15 == 8 and descriptor & 0xC0 == 0,
            f"Selected TGA must declare eight alpha bits and no interleaving: {label}")
    require(len(raw) >= 18 + ident + width * height * 4, f"Truncated TGA payload: {label}")
    with Image.open(io.BytesIO(raw)) as image:
        image.load()
        require(image.format == "TGA" and image.mode == "RGBA" and image.size == (TILE_SIZE, TILE_SIZE),
                f"Selected decoded texture is not 128 RGBA: {label}")
        rgba = np.asarray(image)
        alpha = rgba[..., 3]
        require(bool(alpha.any()), f"Selected true texture is fully clear: {label}")
        require(not bool(rgba[..., :3][alpha == 0].any()), f"Transparent RGB residue in selected texture: {label}")
        return {"decoded_rgba_sha256": digest(rgba.tobytes()),
                "transparent_pixels": int((alpha == 0).sum()),
                "translucent_pixels": int(((alpha > 0) & (alpha < 255)).sum()),
                "opaque_pixels": int((alpha == 255).sum())}


def validate_registration(pack: Path, manifest: dict) -> dict:
    lua = LuaRuntime(unpack_returned_tuples=True, register_eval=False, register_builtins=False)
    load = lua.eval("""function(source)
        local env={}
        local chunk,err=load(source,'Data.lua','t',env)
        if not chunk then error(err) end
        chunk()
        return env
    end""")
    env = load((pack / "Data.lua").read_text(encoding="utf-8-sig"))
    require(set(env.keys()) == {NAME}, "Data.lua must expose only the separate biome registration global")

    def plain(value):
        kind = lua_type(value)
        if kind == "table":
            return {plain(key): plain(item) for key, item in value.items()}
        require(kind is None and (value is None or type(value) in (str, int, float, bool)),
                "Registration must contain data only, never runtime functions or userdata")
        return value

    data = plain(env[NAME])
    fields = ("schema", "version", "native_zoom", "tile_size", "source_tile_size", "asset_revision")
    require(set(data) == set(fields) | {"maps"}, "Unexpected runtime fields in data-only registration")
    for field in fields:
        require(type(data[field]) is type(manifest[field]) and data[field] == manifest[field],
                f"Lua selected-resolution registration mismatch: {field}")
    expected_maps = {row["id"]: row for row in manifest["maps"]}
    require(set(data["maps"]) == set(expected_maps), "Lua selected-resolution map IDs differ")
    for mid, row in data["maps"].items():
        require(all(type(value) is bool for value in row["tiles"].values()),
                f"Lua tile availability must use boolean values: {mid}")
    require(data["maps"] == expected_maps, "Lua map metadata, paths, tile keys or availability differ from manifest")
    return {"isolated_environment": True, "data_only": True, "registered_global": NAME,
            "tile_size": data["tile_size"], "source_tile_size": data["source_tile_size"],
            "native_zoom": data["native_zoom"]}


def validate_toc(pack: Path, manifest: dict) -> dict:
    text = (pack / f"{NAME}.toc").read_text(encoding="utf-8-sig")
    headers, files = {}, []
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("##"):
            match = re.fullmatch(r"##\s+([^:]+):\s*(.*)", line)
            require(match is not None, f"Malformed selected-pack TOC header: {line}")
            key, value = match.groups()
            require(key not in headers, f"Duplicate selected-pack TOC header: {key}")
            headers[key] = value
        elif line and not line.startswith("#"):
            files.append(line)
    require(headers.get("Interface") == "16001" and headers.get("Version") == manifest["version"],
            "Selected-pack TOC client/version mismatch")
    require(headers.get("Category") == "Dandy Suite" and headers.get("Group") == "DandyMap",
            "Selected-pack TOC must retain Dandy Suite/DandyMap grouping")
    prefix = "|cff78d66bDandy|r|cffffff00Map|r"
    title = headers.get("Title", "")
    require(title.startswith(prefix) and title[len(prefix):].strip() and "|c" not in title[len(prefix):].lower(),
            "Selected-pack TOC does not follow green Dandy/yellow Map branding")
    require(headers.get("IconTexture") == "Interface\\Icons\\INV_Misc_Flower_02", "Missing suite Peacebloom icon")
    require(not any(key.lower().startswith("savedvariables") for key in headers), "Data pack cannot declare SavedVariables")
    require(files == ["Data.lua"], "Data-only pack TOC may load only Data.lua, with no runtime chat helper")
    return {"interface": 16001, "version": headers["Version"], "suite_branding": True,
            "data_only_files": files, "savedvariables": False, "runtime_chat": False}


def validate(master_pack: Path, variant: Path, pack: Path, output: Path) -> dict:
    master_pack, variant, pack = (path.resolve(strict=True) for path in (master_pack, variant, pack))
    output = output.resolve()
    require(not output.exists(), "Preserve prior validation evidence; choose a new report path")
    require(len({master_pack, variant, pack}) == 3, "Master, selected variant and new staging must be separate")
    require(all(output != path and path not in output.parents for path in (master_pack, variant, pack)),
            "Validation report must be outside every immutable input")
    started = time.monotonic()
    print(json.dumps({"phase": "hashing_immutable_master"}), flush=True)
    master_before = snapshot(master_pack)
    variant_before = snapshot(variant)
    pack_before = snapshot(pack)
    master = read_json(master_pack / "manifest.json")
    selected_variant = read_json(variant / "preview-manifest.json")
    manifest = read_json(pack / "manifest.json")
    require(master["name"] == manifest["name"] == NAME and master["native_zoom"] == NATIVE_ZOOM,
            "Master or selected pack identity changed")
    require(master["tile_size"] == SOURCE_SIZE and selected_variant["texture_size"] == TILE_SIZE,
            "Wrong immutable master or selected variant resolution")
    require(selected_variant["native_zoom"] == manifest["native_zoom"] == NATIVE_ZOOM,
            "Resolution was incorrectly used as a native zoom basis")
    require(manifest["schema"] == 1 and manifest["version"] == VERSION
            and manifest["tile_size"] == TILE_SIZE and manifest["source_tile_size"] == SOURCE_SIZE
            and manifest["asset_revision"] == REVISION and manifest["interface"] == 16001,
            "Wrong selected-resolution package version, basis or revision")
    require(selected_variant["source_manifest_sha256"] == master_before["manifest.json"]["sha256"],
            "Selected variant is not derived from this immutable master manifest")
    require({row["id"] for row in manifest["maps"]} == MAPS, "Selected pack coverage must remain the reviewed three maps")
    mapping = validate_map_contract(master, selected_variant, manifest)
    require(mapping["true_textures"] == EXPECTED_TRUE and mapping["explicit_false_tiles"] == EXPECTED_FALSE,
            "Selected pack must preserve all 1181 true and 615 false entries")
    settings = validate_settings(master["settings"], manifest["settings"])
    require(read_json(pack / "settings.json") == manifest["settings"], "Selected settings file differs from manifest")
    require(read_json(pack / "original-settings.json") == master["settings"], "Original settings provenance differs from master")
    require((pack / "coverage.json").read_bytes() == (master_pack / "coverage.json").read_bytes(),
            "Authoritative source coverage report changed during resolution selection")
    registration = validate_registration(pack, manifest)
    toc = validate_toc(pack, manifest)

    declared = {}
    for row in manifest["files"]:
        relative = safe_relative(row["path"])
        require(relative not in declared and relative != "manifest.json", f"Duplicate/self manifest reference: {relative}")
        declared[relative] = row
    require(set(pack_before) == set(declared) | {"manifest.json"}, "New staging file set differs from its manifest")
    for relative, row in declared.items():
        require(pack_before[relative]["sha256"] == row["sha256"] and pack_before[relative]["bytes"] == row["bytes"],
                f"New staging reference/hash mismatch: {relative}")
    variant_files = {row["path"]: row for row in selected_variant["files"]}
    require(len(variant_files) == len(selected_variant["files"]), "Duplicate selected-variant file references")
    master_files = {row["path"]: row for row in master["files"]}
    textures, referenced = [], set()
    for row in manifest["maps"]:
        mid = row["id"]
        for key, exists in sorted(row["tiles"].items()):
            relative = f"Tiles/{REVISION}/{mid}/{key}.tga"
            if not exists:
                require(relative not in pack_before, f"Explicit false selected tile has artwork: {mid}/{key}")
                continue
            referenced.add(relative)
            variant_relative = f"Tiles/{selected_variant['asset_revision']}/{mid}/{key}.tga"
            master_relative = f"Tiles/{master['asset_revision']}/{mid}/{key}.tga"
            require(variant_relative in variant_files and variant_relative in variant_before,
                    f"Selected variant lacks native source cell: {mid}/{key}")
            variant_record = variant_files[variant_relative]
            require(variant_before[variant_relative]["sha256"] == variant_record["sha256"]
                    and variant_before[variant_relative]["bytes"] == variant_record["bytes"],
                    f"Selected variant differs from reviewed preview manifest: {variant_relative}")
            require(variant_record["source_sha256"] == master_files[master_relative]["sha256"]
                    == master_before[master_relative]["sha256"], f"Selected cell lost immutable master lineage: {mid}/{key}")
            raw = (pack / relative).read_bytes()
            selected_raw = (variant / variant_relative).read_bytes()
            require(raw == selected_raw, f"Encoded selected texture bytes changed during packaging: {mid}/{key}")
            check = validate_tga(raw, relative)
            textures.append({"path": relative, "sha256": digest(raw), "bytes": len(raw),
                             "variant_path": variant_relative, "master_path": master_relative, **check})
    require({name for name in pack_before if name.lower().endswith(".tga")} == referenced,
            "Unreferenced or stale textures remain in selected staging")
    print(json.dumps({"phase": "verified_selected_textures", "textures": len(textures)}), flush=True)
    require(snapshot(master_pack) == master_before, "Immutable master changed during selected-pack validation")
    require(snapshot(variant) == variant_before, "Reviewed selected variant changed during validation")
    require(snapshot(pack) == pack_before, "New staging changed during validation")
    report = {"schema": 1, "status": "passed", "name": NAME, "version": VERSION,
              "asset_revision": REVISION, "native_zoom": NATIVE_ZOOM,
              "tile_size": TILE_SIZE, "source_tile_size": SOURCE_SIZE,
              "master_manifest_sha256": master_before["manifest.json"]["sha256"],
              "variant_manifest_sha256": variant_before["preview-manifest.json"]["sha256"],
              "selected_manifest_sha256": pack_before["manifest.json"]["sha256"],
              "settings": settings, "coverage": mapping, "registration": registration, "toc": toc,
              "textures": textures, "encoded_variant_bytes_identical": True,
              "alpha_pixels": {key: sum(row[key] for row in textures) for key in
                               ("transparent_pixels", "translucent_pixels", "opaque_pixels")},
              "full_master_before_after_equal": True, "master_files_hashed_before_and_after": len(master_before),
              "master_hash_snapshot": master_before, "selected_variant_unchanged": True,
              "new_staging_unchanged": True, "installed_or_runtime_changes": False,
              "validator_sha256": digest_file(Path(__file__)), "python": sys.version,
              "elapsed_seconds": round(time.monotonic() - started, 3)}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return {key: report[key] for key in ("status", "version", "tile_size", "source_tile_size",
                                         "encoded_variant_bytes_identical", "full_master_before_after_equal", "elapsed_seconds")}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--master-pack", type=Path, required=True)
    parser.add_argument("--variant", type=Path, required=True)
    parser.add_argument("--pack", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(validate(args.master_pack, args.variant, args.pack, args.output), indent=2), flush=True)


if __name__ == "__main__":
    main()
