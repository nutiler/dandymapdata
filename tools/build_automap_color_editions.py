"""Assemble player-only alternative 128 and HD512 automap release assets.

Texture payloads are copied exactly from approved, immutable packs. Generators,
source imagery, previews and audits stay beside the release assets, never in
player addons. This tool never installs, integrates or publishes an addon.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
from pathlib import Path
import re
import shutil

import package_biome_automap as packager

NAME = "DandyMapAutomapBiomes"
VERSION = "1.0.0-local.3"
SIZES = {"128": 128, "HD512": 512}
ADDONS = Path(r"C:\Program Files (x86)\World of Warcraft\_forever_\Interface\AddOns")


def require(value, message):
    if not value:
        raise ValueError(message)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def snapshot(root):
    result = {}
    for path in sorted(root.rglob("*")):
        require(not path.is_symlink(), "Symlink is not an immutable input: " + str(path))
        if path.is_file():
            stat = path.stat()
            result[path.relative_to(root).as_posix()] = {
                "bytes": stat.st_size, "mtime_ns": stat.st_mtime_ns, "sha256": digest(path)}
    return result


def lua(value):
    if isinstance(value, dict):
        return "{" + ",".join("[" + lua(k) + "]=" + lua(v) for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "{" + ",".join(lua(v) for v in value) + "}"
    if type(value) is bool:
        return "true" if value else "false"
    return json.dumps(value, ensure_ascii=False)


def compare_contract(master, selected):
    require(master["name"] == selected["name"] == NAME, "Addon identities differ")
    require(master["tile_size"] == 512 and selected["tile_size"] == 128,
            "Use approved 512 master and approved 128 edition")
    require(master["native_zoom"] == selected["native_zoom"] == 7, "Native zoom must remain 7")
    masters = {row["id"]: row for row in master["maps"]}
    reviewed = {row["id"]: row for row in selected["maps"]}
    require(set(masters) == set(reviewed), "Map coverage differs")
    for mid, row in masters.items():
        for key in ("id", "name", "left", "top", "right", "bottom", "zoom", "tiles"):
            require(row[key] == reviewed[mid][key], f"Reviewed map geometry/coverage differs: {mid}.{key}")


def file_record(stage, path):
    return {"path": path.relative_to(stage).as_posix(), "bytes": path.stat().st_size,
            "sha256": digest(path)}


def payload_inventory(stage):
    return [file_record(stage, path) for path in sorted(stage.rglob("*")) if path.is_file()]


def checksum_inventory(inventory):
    # The inventory excludes itself and manifest.json. The manifest then hashes
    # this inventory, and the external release checksum hashes the whole ZIP.
    rows = sorted((entry["path"], entry["sha256"]) for entry in inventory
                  if entry["path"] not in {"CHECKSUMS.sha256", "manifest.json"})
    return "".join(f"{sha}  {name}\n" for name, sha in rows)


def validate_player_metadata(stage, manifest):
    inventory = payload_inventory(stage)
    require((stage / "CHECKSUMS.sha256").read_text(encoding="utf-8") == checksum_inventory(inventory),
            "Player checksum inventory differs")
    data = read(stage / "runtime-manifest.json")
    for key in ("schema", "version", "native_zoom", "tile_size", "source_tile_size", "asset_revision", "edition"):
        require(data[key] == manifest[key], "Runtime manifest field differs: " + key)
    require(data["maps"] == {m["id"]: m for m in manifest["maps"]}, "Runtime JSON map contract differs")
    edition = read(stage / "edition.json")
    require(edition["name"] == NAME and edition["version"] == VERSION
            and edition["tile_size"] == manifest["tile_size"] and edition["edition"] == manifest["edition"]
            and edition["alternative_addon_identity"] == NAME and edition["install_one_edition_only"] is True,
            "Alternative edition metadata differs")
    allowed = {f"{NAME}.toc", "Data.lua", "runtime-manifest.json", "manifest.json", "edition.json",
               "settings.json", "coverage.json", "README.md", "CHECKSUMS.sha256", "curseforge-relations.json"}
    for entry in inventory:
        rel = entry["path"]
        require(rel in allowed or (rel.startswith("Tiles/") and rel.endswith(".tga")),
                "Non-player build artifact in addon: " + rel)


def build_edition(source, master_manifest, edition, destination, assets):
    size = SIZES[edition]
    source_manifest = (source / "manifest.json").read_bytes()
    original = json.loads(source_manifest)
    provenance = {"source_manifest_sha256": hashlib.sha256(source_manifest).hexdigest(),
                  "master_manifest_sha256": hashlib.sha256(master_manifest).hexdigest()}
    require(original["tile_size"] == size, "Source resolution differs")
    require(not destination.exists(), "Preserve previous editions; use a fresh destination")
    stage = destination / "staging" / NAME
    stage.mkdir(parents=True)
    revision = "biome-v1-r3-" + str(size)
    maps = copy.deepcopy(original["maps"])
    files = {e["path"]: e for e in original["files"]}
    copied = []
    for row in maps:
        mid = row["id"]
        row["textureRoot"] = f"Interface\\AddOns\\{NAME}\\Tiles\\{revision}\\{mid}\\"
        for key, exists in row["tiles"].items():
            require(re.fullmatch(r"7/\d+/\d+", key), "Unsafe tile key")
            if not exists:
                continue
            old_rel = f"Tiles/{original['asset_revision']}/{mid}/{key}.tga"
            src = source / old_rel
            require(old_rel in files and src.is_file() and not src.is_symlink(), "Missing approved tile: " + old_rel)
            require(digest(src) == files[old_rel]["sha256"] and src.stat().st_size == files[old_rel]["bytes"],
                    "Approved tile hash or length differs: " + old_rel)
            new_rel = f"Tiles/{revision}/{mid}/{key}.tga"
            target = stage / new_rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, target)
            copied_hash = digest(target)
            require(copied_hash == files[old_rel]["sha256"], "Copied texture differs")
            copied.append({"path": new_rel, "source_path": old_rel, "sha256": copied_hash})
    data = {"schema": 1, "version": VERSION, "native_zoom": 7, "tile_size": size,
            "source_tile_size": 512, "asset_revision": revision, "edition": edition,
            "maps": {m["id"]: m for m in maps}}
    (stage / "Data.lua").write_text("-- Data only. Native map addressing stays at zoom 7.\n" + NAME + "=" + lua(data) + "\n", encoding="utf-8")
    write_json(stage / "runtime-manifest.json", data)
    settings = copy.deepcopy(original["settings"])
    write_json(stage / "settings.json", settings)
    # The authoritative source audit remains outside the player ZIP. Only the
    # coverage facts needed to explain supported and unavailable artwork ship.
    coverage = read(source / "coverage.json")
    write_json(stage / "coverage.json", {
        "schema": 1, "name": NAME, "version": VERSION, "native_zoom": 7,
        "supported": [{"id": m["id"], "name": m["name"],
                       "bounds": {key: m[key] for key in ("left", "top", "right", "bottom")},
                       "artwork_tiles": sum(m["tiles"].values()),
                       "explicit_empty_tiles": sum(not value for value in m["tiles"].values())}
                      for m in maps],
        "unsupported": [{"id": m["id"], "name": m["name"],
                         "reason": m.get("skipped_reason"),
                         "floor_support": m.get("floor_support")}
                        for m in coverage.get("maps", []) if not m.get("selected")],
        "floor_support": "Reviewed outdoor datasets only. Independent WMO floors and separate Ironforge/Undercity interiors are not supported.",
        "coverage_semantics": {"false": "Intentionally empty; do not use ancestor fallback",
                               "missing": "Unsupported coverage; distinct from an explicit empty tile"}})
    write_json(stage / "edition.json", {
        "schema": 1, "name": NAME, "version": VERSION, "edition": edition,
        "tile_size": size, "source_tile_size": 512, "native_zoom": 7,
        "quality": "HD" if size == 512 else "Standard",
        "alternative_addon_identity": NAME, "install_one_edition_only": True,
        **provenance,
        "artwork_preserved_byte_for_byte": True,
        "integration": "Optional-style loader supplied separately by DandyMap 1.5"})
    write_json(stage / "curseforge-relations.json", {"schemaVersion": 1, "addon": NAME, "projects": []})
    toc = f"""## Interface: 16001
## Title: |cff78d66bDandy|r|cffffff00Map|r - Biome Automap Textures ({edition})
## Category: Dandy Suite
## Group: DandyMap
## Notes: Optional {size}x{size} colored automap artwork. Install one quality edition only.
## IconTexture: Interface\\Icons\\INV_Misc_Flower_02
## Author: Dandelion-Pugs
## Version: {VERSION}
## X-Texture-Resolution: {size}
## X-Texture-Edition: {edition}
## X-Native-Zoom: 7
## X-Website: https://discord.gg/pugs

Data.lua
"""
    (stage / f"{NAME}.toc").write_text(toc, encoding="utf-8")
    (stage / "README.md").write_text(f"""# DandyMap Biome Automap Textures

Version {VERSION}. Edition {edition}: {size}x{size} RGBA artwork per native ADT tile.

Install one quality edition only. The 128 and HD512 downloads are alternatives
with the same folder and data interface, DandyMapAutomapBiomes. Do not merge
editions or rename the addon folder. To change quality, remove only an older
DandyMapAutomapBiomes folder first, then extract this ZIP so its TOC is at:
Interface/AddOns/DandyMapAutomapBiomes/DandyMapAutomapBiomes.toc
Enable the optional artwork addon and restart the client to discover it.
This download does not replace DandyMapData or ordinary-map textures.
The optional-style loader is supplied separately by DandyMap 1.5. Artwork alone
does not add a style selector to earlier DandyMap releases.

This is a data-only addon. Its TOC loads only Data.lua. It has no runtime chat,
SavedVariables, labels, arrows, player markers or quest information.

Coverage: Eastern Kingdoms (local-azeroth), Kalimdor (local-kalimdor) and
Zephras Isle (local-2991), with 1,181 artwork tiles and 615 explicit empty tiles.
Coverage.json records all 64 excluded source datasets and their reasons.
Independent WMO floors and separate Ironforge/Undercity interiors are excluded.
These are source-derived visual maps, not collision or verified walkability data.
Known inherited source/material limits include missing paths or city details,
over-cut snow/gray terrain, and ambiguous Zephras brown shoreline bands and
two reviewed source/material boundary steps. This edition preserves that artwork.

Runtime integration contract: read DandyMapAutomapBiomes.maps[datasetID].
Native zoom stays 7 at every artwork size. Keep each map's exact bounds,
orientation (east/right, south/down) and tile addresses. One ADT spans 1600/3
world yards. Tile X = 32 - world west / (1600/3); tile Y = 32 - world north / (1600/3).
A true tiles["7/x/y"] refers to textureRoot .. "7/x/y.tga".
False means intentionally empty and suppresses ancestor fallback. A missing entry
means unsupported coverage and remains distinct. Use neutral RGB tint, retain
per-pixel alpha and keep all marker/label layers separate. Artwork size never
changes world tile size or native zoom. Runtime-manifest.json mirrors Data.lua.

The approved colors, transparency and encoded textures are unchanged in this
edition. Settings.json records the approved settings and declared resolution.
CHECKSUMS.sha256 covers every payload except itself and manifest.json;
manifest.json inventories the checksum file and all payloads. The release's
external SHA-256 file verifies the complete ZIP, including the manifest.

Native GPU texture filtering, alpha appearance, UI scale, zoom/pan alignment,
bridge readability and optional-loader selection remain live-client checks.
No installation or publication was performed by the local packaging build.

Credits: Blizzard Entertainment and respective original terrain/artwork owners;
wow.export map export tools; DandyMap offline texture preparation.
""", encoding="utf-8")
    inventory = payload_inventory(stage)
    checksums = stage / "CHECKSUMS.sha256"
    checksums.write_text(checksum_inventory(inventory), encoding="utf-8")
    inventory.append(file_record(stage, checksums))
    inventory.sort(key=lambda entry: stage / entry["path"])
    manifest = {"schema": 1, "name": NAME, "version": VERSION, "interface": 16001,
                "native_zoom": 7, "tile_size": size, "source_tile_size": 512,
                "edition": edition, "asset_revision": revision, "maps": maps,
                "settings": settings, "files": inventory,
                "provenance": {**provenance, "encoded_texture_bytes_preserved": True},
                "integration": "Data only; optional-style loader supplied separately by DandyMap 1.5"}
    write_json(stage / "manifest.json", manifest)
    validate_player_metadata(stage, manifest)
    report = packager.package(stage, destination / "package-audit")
    # Each quality has a clear asset label while retaining the same addon folder.
    asset = assets / f"{NAME}-{VERSION}-{edition}.zip"
    require(not asset.exists(), "Preserve previous release assets")
    Path(report["zip"]).rename(asset)
    report["zip"] = str(asset)
    report["edition"] = edition
    report["staging"] = str(stage)
    report["encoded_texture_bytes_equal_to_approved_source"] = True
    report["checksums_inventory_verified"] = True
    report["player_payload_only"] = True
    report["geometry_equal_to_master"] = True
    report["runtime_json_equal_to_lua_contract"] = True
    write_json(destination / "audit/validation.json", report)
    write_json(destination / "audit/texture-lineage.json", {"source": str(source), "textures": copied})
    (assets / f"{NAME}-{VERSION}-{edition}.manifest.json").write_bytes((stage / "manifest.json").read_bytes())
    (assets / f"{asset.name}.sha256").write_text(f"{report['sha256']}  {asset.name}\n", encoding="utf-8")
    return report


def build(master, reviewed, output):
    master = master.resolve(strict=True)
    reviewed = reviewed.resolve(strict=True)
    output = output.resolve()
    for source in (master, reviewed):
        require(source.name == NAME, "Unexpected source addon identity")
        require(not output.is_relative_to(source.parent.parent), "Output cannot modify a source build")
    require(not output.is_relative_to(ADDONS), "Never install from this builder")
    colored = output / "colored"
    require(not colored.exists(), "Preserve previous colored builds")
    assets = output / "release-assets"
    assets.mkdir(parents=True, exist_ok=True)
    old = read(master / "manifest.json")
    selected = read(reviewed / "manifest.json")
    compare_contract(old, selected)
    roots = (master.parent.parent, reviewed.parent.parent)
    before = {str(root): snapshot(root) for root in roots}
    write_json(colored / "audit/protected-before.json", before)
    reports = {}
    for edition, source in (("128", reviewed), ("HD512", master)):
        reports[edition] = build_edition(source, (master / "manifest.json").read_bytes(), edition, colored / edition, assets)
    after = {str(root): snapshot(root) for root in roots}
    require(before == after, "An immutable source build changed")
    write_json(colored / "audit/protected-after.json", {"unchanged": True, "roots": after})
    result = {"status": "passed", "version": VERSION, "editions": reports,
              "protected_sources_unchanged": True,
              "protected_files": {root: len(files) for root, files in before.items()},
              "assembly_tool_sha256": digest(Path(__file__)),
              "packager_sha256": digest(Path(packager.__file__)),
              "installed": False, "uploaded": False, "published": False, "runtime_integration": False}
    write_json(colored / "audit/summary.json", result)
    for tool in (Path(__file__), Path(packager.__file__)):
        target = colored / "tooling" / tool.name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(tool, target)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--master", type=Path, required=True)
    parser.add_argument("--reviewed-128", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(build(args.master, args.reviewed_128, args.output), indent=2))


if __name__ == "__main__":
    main()
