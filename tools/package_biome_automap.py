"""Validate and package a separate, data-only DandyMap automap biome pack.

Reads staging without changing it. No installation, upload, runtime integration,
README replacement, or writes to the existing Local Textures pack are performed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path, PurePosixPath
import re
import struct
import zipfile

from lupa import LuaRuntime
import numpy as np
from PIL import Image


NAME = "DandyMapAutomapBiomes"
INTERFACE = 16001
NATIVE_ZOOM = 7
TILE_SIZE = 512
SUPPORTED_TILE_SIZES = (128, 512)
BLOCK = 1024 * 1024
FIXED_TIME = (2026, 10, 17, 0, 0, 0)
GITHUB_LIMIT = 2 * 1024**3


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def digest_file(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def safe_relative(value: object) -> str:
    require(isinstance(value, str) and bool(value), "Empty or non-string file path")
    path = PurePosixPath(value)
    require(not path.is_absolute() and path.as_posix() == value,
            f"File path is not canonical relative POSIX: {value!r}")
    require(not any(part in ("", ".", "..") or part.endswith((" ", "."))
                    or re.search(r'[<>:"\\|?*\x00-\x1f]', part)
                    for part in path.parts), f"Unsafe file path: {value!r}")
    return value


def integer(value: object, minimum: int = 0) -> bool:
    return type(value) is int and value >= minimum


def read_manifest(pack: Path) -> tuple[dict, bytes]:
    raw = (pack / "manifest.json").read_bytes()
    manifest = json.loads(raw.decode("utf-8-sig"))
    require(isinstance(manifest, dict), "Manifest must be an object")
    require(manifest.get("schema") == 1 and manifest.get("name") == NAME,
            "Unexpected manifest identity or schema")
    require(isinstance(manifest.get("version"), str) and
            re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9][A-Za-z0-9.-]*)?", manifest["version"]) is not None,
            "Unexpected biome-pack version")
    require(manifest.get("interface") == INTERFACE and manifest.get("native_zoom") == NATIVE_ZOOM
            and manifest.get("tile_size") in SUPPORTED_TILE_SIZES, "Unexpected client, native zoom or tile size")
    require(manifest.get("source_tile_size", TILE_SIZE) == TILE_SIZE,
            "Unexpected original native source tile size")
    require(isinstance(manifest.get("asset_revision"), str) and
            re.fullmatch(r"[a-z][a-z0-9-]*", manifest["asset_revision"]) is not None,
            "Missing or unsafe asset revision")
    require(isinstance(manifest.get("maps"), list) and bool(manifest["maps"]), "Empty map manifest")
    require(isinstance(manifest.get("files"), list), "Missing file manifest")
    return manifest, raw


def validate_toc(pack: Path, manifest: dict) -> None:
    text = (pack / f"{NAME}.toc").read_text(encoding="utf-8-sig")
    headers: dict[str, str] = {}
    files = []
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("##"):
            match = re.fullmatch(r"##\s+([^:]+):\s*(.*)", line)
            require(match is not None, f"Malformed TOC header: {line}")
            key, value = match.groups()
            require(key not in headers, f"Duplicate TOC header: {key}")
            headers[key] = value
        elif line and not line.startswith("#"):
            files.append(line)
    require(headers.get("Interface") == str(INTERFACE), "TOC Interface mismatch")
    require(headers.get("Version") == manifest["version"], "TOC version mismatch")
    require(headers.get("Category") == "Dandy Suite" and headers.get("Group") == "DandyMap",
            "TOC suite category/group mismatch")
    prefix = "|cff78d66bDandy|r|cffffff00Map|r"
    title = headers.get("Title", "")
    require(title.startswith(prefix) and bool(title[len(prefix):].strip())
            and "|c" not in title[len(prefix):].lower(), "TOC title violates suite branding")
    require(headers.get("IconTexture") == "Interface\\Icons\\INV_Misc_Flower_02", "TOC Peacebloom icon mismatch")
    require(not any(key.lower().startswith("savedvariables") for key in headers), "Data-only pack cannot declare saved variables")
    require(files == ["Data.lua"], "Data-only TOC must load only Data.lua")


def validate_registration(pack: Path, manifest: dict) -> None:
    # Only an empty environment is available to the registration chunk. In
    # particular, filesystem, process and module-loading Lua libraries are absent.
    lua = LuaRuntime(unpack_returned_tuples=True, register_eval=False, register_builtins=False)
    load_registration = lua.eval("""function(source)
        local env={}
        local chunk,err=load(source,'Data.lua','t',env)
        if not chunk then error(err) end
        chunk()
        return env
    end""")
    env = load_registration((pack / "Data.lua").read_text(encoding="utf-8-sig"))
    require(set(env.keys()) == {NAME}, "Data.lua must expose only the distinct biome registration global")
    data = env[NAME]
    for key in ("schema", "version", "native_zoom", "tile_size", "asset_revision"):
        require(data[key] == manifest[key], f"Lua registration mismatch: {key}")
    if "source_tile_size" in manifest:
        require(data.source_tile_size == manifest["source_tile_size"], "Lua registration mismatch: source_tile_size")
    require(data.maps is not None and set(data.maps.keys()) == {row["id"] for row in manifest["maps"]},
            "Lua map coverage mismatch")
    for row in manifest["maps"]:
        registered = data.maps[row["id"]]
        for key in ("id", "name", "left", "top", "right", "bottom", "textureRoot", "extension"):
            require(registered[key] == row[key], f"Lua registration mismatch: {row['id']} {key}")
        require(registered.zoom == NATIVE_ZOOM, f"Lua native zoom mismatch: {row['id']}")
        require(registered.tiles is not None and dict(registered.tiles.items()) == row["tiles"],
                f"Lua tile coverage mismatch: {row['id']}")


def validate_texture(path: Path, tile_size: int = TILE_SIZE) -> dict:
    require(tile_size in SUPPORTED_TILE_SIZES, "Unsupported texture validation size")
    with path.open("rb") as stream:
        header = stream.read(18)
    require(len(header) == 18, f"Truncated TGA header: {path}")
    ident, cmap, kind = header[:3]
    width, height, bits, descriptor = struct.unpack_from("<HHBB", header, 12)
    require(cmap == 0 and kind == 2 and bits == 32, f"Expected uncompressed true-color RGBA TGA: {path}")
    require((width, height) == (tile_size, tile_size), f"Texture dimension mismatch: {path}")
    require(descriptor & 15 == 8 and descriptor & 0xC0 == 0, f"TGA must declare eight alpha bits and no interleaving: {path}")
    require(path.stat().st_size >= 18 + ident + width * height * 4, f"Truncated TGA pixels: {path}")
    with Image.open(path) as image:
        image.load()
        require(image.format == "TGA" and image.mode == "RGBA" and image.size == (width, height),
                f"Decoded texture is not native RGBA: {path}")
        rgba = np.asarray(image)
        alpha = rgba[..., 3]
        require(bool(np.any(alpha)), f"Fully clear texture must be a false manifest entry: {path}")
        require(not bool(np.any(rgba[..., :3][alpha == 0])), f"Invalid RGB in transparent exterior pixels: {path}")
        return {"transparent_pixels": int((alpha == 0).sum()),
                "translucent_pixels": int(((alpha > 0) & (alpha < 255)).sum()),
                "opaque_pixels": int((alpha == 255).sum()),
                "decoded_rgba_sha256": hashlib.sha256(rgba.tobytes()).hexdigest()}


def validate_optional_metadata(pack: Path, manifest: dict, declared: dict) -> None:
    if "settings" in manifest:
        require("settings.json" in declared and json.loads((pack / "settings.json").read_text(encoding="utf-8-sig")) == manifest["settings"],
                "Manifest settings differ from the packaged settings file")
    relation_name = "curseforge-relations.json"
    if relation_name in declared:
        relations = json.loads((pack / relation_name).read_text(encoding="utf-8-sig"))
        require(relations == {"schemaVersion": 1, "addon": NAME, "projects": []},
                "Local data-only relation review must be the explicit empty project list")
    metadata = manifest.get("provenance", {}).get("metadata_finalization")
    if metadata is None:
        return
    require(isinstance(metadata, dict) and metadata.get("schema") == 1,
            "Invalid metadata finalization record")
    require({relation_name, "metadata-finalization.json", "finalize_biome_metadata.py"} <= set(declared),
            "Finalized metadata files are missing")
    require(json.loads((pack / "metadata-finalization.json").read_text(encoding="utf-8-sig")) == metadata,
            "Finalization record differs from manifest provenance")
    for key in ("previous_manifest_sha256", "tool_sha256", "texture_inventory_sha256"):
        require(isinstance(metadata.get(key), str) and re.fullmatch(r"[0-9a-f]{64}", metadata[key]) is not None,
                f"Invalid finalization hash: {key}")
    require(metadata["tool_sha256"] == declared["finalize_biome_metadata.py"]["sha256"],
            "Finalizer source hash differs from provenance")
    for key in ("approved_reference", "approved_settings"):
        record = metadata.get(key)
        require(isinstance(record, dict) and integer(record.get("bytes"), 1)
                and isinstance(record.get("sha256"), str)
                and re.fullmatch(r"[0-9a-f]{64}", record["sha256"]) is not None,
                f"Invalid locked-reference metadata: {key}")
        safe_relative(record.get("file"))
    image_record = metadata["approved_reference"]
    require(image_record.get("mode") == "RGBA" and integer(image_record.get("width"), 1)
            and integer(image_record.get("height"), 1), "Invalid approved reference dimensions/alpha")
    textures = {name: entry["sha256"] for name, entry in declared.items() if name.lower().endswith(".tga")}
    inventory_bytes = (json.dumps(textures, indent=2, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    require(metadata.get("texture_count") == len(textures) and metadata.get("texture_bytes_unchanged") is True
            and metadata["texture_inventory_sha256"] == hashlib.sha256(inventory_bytes).hexdigest(),
            "Frozen texture inventory differs from finalization provenance")
    require(all(metadata.get(key) is False for key in ("runtime_integration", "installed", "uploaded")),
            "Unexpected runtime/publication claim in local finalization metadata")


def validate_pack(pack: Path) -> dict:
    require(not pack.is_symlink(), "Staging cannot be a symlink")
    pack = pack.resolve(strict=True)
    require(pack.is_dir() and not pack.is_symlink(), "Staging must be a real directory")
    manifest, manifest_raw = read_manifest(pack)
    declared: dict[str, dict] = {}
    casefolded = set()
    for entry in manifest["files"]:
        require(isinstance(entry, dict), "Invalid file entry")
        name = safe_relative(entry.get("path"))
        require(name != "manifest.json" and name.casefold() not in casefolded,
                f"Duplicate/self-listed manifest file: {name}")
        require(integer(entry.get("bytes")) and isinstance(entry.get("sha256"), str)
                and re.fullmatch(r"[0-9a-f]{64}", entry["sha256"]) is not None,
                f"Invalid bytes/SHA-256 metadata: {name}")
        casefolded.add(name.casefold())
        declared[name] = entry
    actual = {}
    for path in pack.rglob("*"):
        require(not path.is_symlink(), f"Symlink is not package data: {path}")
        if path.is_file():
            actual[path.relative_to(pack).as_posix()] = path
    require(set(actual) == set(declared) | {"manifest.json"},
            f"Package file set mismatch: missing={sorted(set(declared)-set(actual))[:10]}, "
            f"unlisted={sorted(set(actual)-set(declared)-{'manifest.json'})[:10]}")
    require({f"{NAME}.toc", "Data.lua", "README.md"} <= set(declared), "Missing package metadata")
    for name, entry in declared.items():
        path = actual[name]
        require(path.stat().st_size == entry["bytes"] and digest_file(path) == entry["sha256"],
                f"Staged file size/hash mismatch: {name}")
        if name.lower().endswith(".json"):
            json.loads(path.read_text(encoding="utf-8-sig"))
    referenced = set()
    seen_maps = set()
    false_count = 0
    for row in manifest["maps"]:
        require(isinstance(row, dict), "Invalid map entry")
        mid = row.get("id")
        require(isinstance(mid, str) and re.fullmatch(r"local-[a-z0-9-]+", mid) is not None
                and mid not in seen_maps, f"Unsafe/duplicate map ID: {mid}")
        seen_maps.add(mid)
        require(isinstance(row.get("name"), str) and bool(row["name"]), f"Missing map name: {mid}")
        bounds = [row.get(key) for key in ("left", "top", "right", "bottom")]
        require(all(type(v) in (int, float) and math.isfinite(v) for v in bounds), f"Nonfinite map bounds: {mid}")
        left, top, right, bottom = bounds
        require(0 <= left < right <= 64 and 0 <= top < bottom <= 64, f"Invalid native ADT bounds: {mid}")
        expected_root = f"Interface\\AddOns\\{NAME}\\Tiles\\{manifest['asset_revision']}\\{mid}\\"
        require(row.get("textureRoot") == expected_root and row.get("extension") == ".tga", f"Texture path identity mismatch: {mid}")
        require(isinstance(row.get("tiles"), dict) and bool(row["tiles"]), f"Missing tile coverage: {mid}")
        for key, exists in row["tiles"].items():
            require(isinstance(key, str) and re.fullmatch(r"7/(?:0|[1-9][0-9]*)/(?:0|[1-9][0-9]*)", key) is not None
                    and type(exists) is bool, f"Invalid native tile key/value: {mid} {key}")
            _, x, y = map(int, key.split("/"))
            require(left <= x < right and top <= y < bottom, f"Tile coordinates outside native bounds: {mid} {key}")
            relative = f"Tiles/{manifest['asset_revision']}/{mid}/{key}.tga"
            if exists:
                require(relative in declared, f"Missing true tile reference: {relative}")
                referenced.add(relative)
            else:
                require(relative not in actual, f"False tile has physical texture: {relative}")
                false_count += 1
    tga_files = {name for name in declared if name.lower().endswith(".tga")}
    require(tga_files == referenced, f"Unreferenced/misnamed textures: {sorted(tga_files ^ referenced)[:10]}")
    validate_optional_metadata(pack, manifest, declared)
    validate_toc(pack, manifest)
    validate_registration(pack, manifest)
    textures = {name: validate_texture(actual[name], manifest["tile_size"]) for name in sorted(referenced)}
    return {"manifest": manifest, "manifest_bytes": manifest_raw, "files": actual,
            "textures": textures, "false_tiles": false_count,
            "installed_bytes": sum(path.stat().st_size for path in actual.values()),
            "source_hashes": {name: digest_file(path) for name, path in sorted(actual.items())}}


def verify_archive(zip_path: Path, validated: dict) -> None:
    """Read every member through CRC validation and compare validated staging hashes."""
    expected_names = {f"{NAME}/{name}" for name in validated["files"]}
    with zipfile.ZipFile(zip_path) as archive:
        require(len(archive.namelist()) == len(expected_names) and set(archive.namelist()) == expected_names,
                "ZIP file set mismatch")
        for name, path in sorted(validated["files"].items()):
            digest = hashlib.sha256()
            size = 0
            # Reading each member to EOF also validates the stored ZIP CRC.
            with archive.open(f"{NAME}/{name}") as stream:
                while chunk := stream.read(BLOCK):
                    digest.update(chunk)
                    size += len(chunk)
            require(digest.hexdigest() == validated["source_hashes"][name] and size == path.stat().st_size,
                    f"Archived file differs from validated staging: {name}")


def package(pack: Path, output: Path) -> dict:
    require(not pack.is_symlink() and not output.is_symlink(), "Staging/output cannot be symlinks")
    pack = pack.resolve(strict=True)
    output = output.resolve()
    require(output != pack and pack not in output.parents, "Package output must be outside staging")
    require(not output.exists() or (output.is_dir() and not any(output.iterdir())),
            "Preserve previous builds; choose a fresh empty release directory")
    validated = validate_pack(pack)
    manifest = validated["manifest"]
    output.mkdir(parents=True, exist_ok=True)
    zip_path = output / f"{NAME}-{manifest['version']}.zip"
    with zipfile.ZipFile(zip_path, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as archive:
        for name, path in sorted(validated["files"].items()):
            info = zipfile.ZipInfo(f"{NAME}/{name}", FIXED_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            info._compresslevel = 6
            with path.open("rb") as source, archive.open(info, "w", force_zip64=True) as destination:
                while chunk := source.read(BLOCK):
                    destination.write(chunk)
    require(zip_path.stat().st_size < GITHUB_LIMIT, "ZIP exceeds the established 2 GiB asset limit")
    verify_archive(zip_path, validated)
    for name, path in sorted(validated["files"].items()):
        require(digest_file(path) == validated["source_hashes"][name], f"Staging changed during packaging: {name}")
    checksum = digest_file(zip_path)
    report = {"validation": "passed", "name": NAME, "version": manifest["version"],
              "interface": INTERFACE, "asset_revision": manifest["asset_revision"],
              "native_zoom": NATIVE_ZOOM, "tile_size": manifest["tile_size"],
              "source_tile_size": manifest.get("source_tile_size", TILE_SIZE),
              "zip": str(zip_path), "sha256": checksum, "compressed_bytes": zip_path.stat().st_size,
              "installed_bytes": validated["installed_bytes"], "file_count": len(validated["files"]),
              "map_count": len(manifest["maps"]), "texture_count": len(validated["textures"]),
              "false_tile_count": validated["false_tiles"],
              "alpha_pixels": {key: sum(tile[key] for tile in validated["textures"].values())
                               for key in ("transparent_pixels", "translucent_pixels", "opaque_pixels")},
              "manifest_sha256": validated["source_hashes"]["manifest.json"],
              "packager_sha256": digest_file(Path(__file__)),
              "staging_unchanged": True, "archive_members_sha256_and_crc_verified": True,
              "runtime_integration": False, "installed": False, "uploaded": False}
    (output / "manifest.json").write_bytes(validated["manifest_bytes"])
    (output / "SHA256SUMS.txt").write_text(f"{checksum}  {zip_path.name}\n", encoding="utf-8", newline="\n")
    (output / "validation.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pack", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(package(args.pack, args.output), indent=2))


if __name__ == "__main__":
    main()
