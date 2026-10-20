"""Finalize local biome-pack metadata without changing generated texture bytes.

Run once after generation and before packaging. Existing staging must validate
first. This adds an explicit empty reviewed relation list, records the locked
reference/settings hashes, and reindexes the manifest. It never installs or
publishes and does not edit the frozen renderer or material classifiers.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from PIL import Image

from package_biome_automap import NAME, digest_file, require, validate_pack


RELATIONS = {"schemaVersion": 1, "addon": NAME, "projects": []}
INSTALLED_ADDONS = Path(r"C:\Program Files (x86)\World of Warcraft\_classic_beta_\Interface\AddOns")


def json_bytes(value: dict) -> bytes:
    return (json.dumps(value, indent=2, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")


def reference_record(path: Path, kind: str) -> dict:
    require(path.is_file() and not path.is_symlink(), f"Missing/linked approved {kind}: {path}")
    raw = path.read_bytes()
    result = {"file": path.name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
    if kind == "image":
        with Image.open(path) as image:
            image.load()
            require(image.mode == "RGBA", "Approved reference must retain RGBA transparency")
            result.update(width=image.width, height=image.height, mode=image.mode)
    else:
        require(isinstance(json.loads(raw.decode("utf-8-sig")), dict), "Approved settings must be a JSON object")
    return result


def finalize(pack: Path, approved_reference: Path, approved_settings: Path) -> dict:
    require(not pack.is_symlink(), "Staging cannot be linked")
    pack = pack.resolve(strict=True)
    require(pack.name == NAME and not pack.is_relative_to(INSTALLED_ADDONS),
            "Finalize only the separate local staging pack, never installed AddOns")
    validated = validate_pack(pack)
    manifest = validated["manifest"]
    require("-local." in manifest["version"], "Metadata finalization is restricted to the local biome build")
    require("metadata_finalization" not in manifest.get("provenance", {}),
            "Already finalized; preserve prior staging and use a fresh build")
    metadata_names = ("curseforge-relations.json", "metadata-finalization.json", "finalize_biome_metadata.py")
    require(not any((pack / name).exists() for name in metadata_names),
            "Refusing repeated or conflicting finalization metadata")
    image_record = reference_record(approved_reference, "image")
    settings_record = reference_record(approved_settings, "settings")
    frozen_textures = {name: record["sha256"] for name, record in
                       ((entry["path"], entry) for entry in manifest["files"])
                       if name.lower().endswith(".tga")}
    inventory_sha = hashlib.sha256(json_bytes(frozen_textures)).hexdigest()
    tool_bytes = Path(__file__).read_bytes()
    tool_sha = hashlib.sha256(tool_bytes).hexdigest()
    metadata = {"schema": 1, "tool": "finalize_biome_metadata.py", "tool_sha256": tool_sha,
                "previous_manifest_sha256": validated["source_hashes"]["manifest.json"],
                "approved_reference": image_record, "approved_settings": settings_record,
                "texture_inventory_sha256": inventory_sha,
                "texture_count": len(frozen_textures), "texture_bytes_unchanged": True,
                "relation_review": "Empty projects: data-only local artwork library; runtime integration is deferred. No project IDs or future runtime relations are inferred.",
                "runtime_integration": False, "installed": False, "uploaded": False}
    # Every new file has a predetermined staging-local name and was proven absent.
    (pack / "curseforge-relations.json").write_bytes(json_bytes(RELATIONS))
    (pack / "metadata-finalization.json").write_bytes(json_bytes(metadata))
    (pack / "finalize_biome_metadata.py").write_bytes(tool_bytes)
    manifest.setdefault("provenance", {})["metadata_finalization"] = metadata
    manifest["files"] = [{"path": path.relative_to(pack).as_posix(), "bytes": path.stat().st_size,
                          "sha256": digest_file(path)} for path in sorted(pack.rglob("*"))
                         if path.is_file() and path.relative_to(pack).as_posix() != "manifest.json"]
    actual_textures = {entry["path"]: entry["sha256"] for entry in manifest["files"]
                       if entry["path"].lower().endswith(".tga")}
    require(actual_textures == frozen_textures, "Generated texture inventory/bytes changed during metadata finalization")
    require(Path(__file__).read_bytes() == tool_bytes, "Finalizer source changed while running")
    (pack / "manifest.json").write_bytes(json_bytes(manifest))
    checked = validate_pack(pack)
    for name, expected in validated["source_hashes"].items():
        if name != "manifest.json":
            require(checked["source_hashes"].get(name) == expected,
                    f"Previously validated staging bytes changed: {name}")
    return {"status": "passed", "name": NAME, "version": manifest["version"],
            "approved_reference": image_record, "approved_settings": settings_record,
            "finalizer_sha256": tool_sha, "texture_inventory_sha256": inventory_sha,
            "texture_count": len(frozen_textures), "texture_bytes_unchanged": True,
            "previous_manifest_sha256": metadata["previous_manifest_sha256"],
            "final_manifest_sha256": checked["source_hashes"]["manifest.json"],
            "files_added": list(metadata_names), "reviewed_relations": RELATIONS,
            "runtime_integration": False, "installed": False, "uploaded": False}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pack", required=True, type=Path)
    parser.add_argument("--approved-reference", required=True, type=Path)
    parser.add_argument("--approved-settings", required=True, type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if args.report:
        report = args.report.resolve()
        pack = args.pack.resolve()
        require(not report.exists() and report != pack and not report.is_relative_to(pack),
                "Use a fresh finalization report path outside staging")
    result = finalize(args.pack, args.approved_reference, args.approved_settings)
    if args.report:
        report.parent.mkdir(parents=True, exist_ok=True)
        with report.open("xb") as stream:
            stream.write(json_bytes(result))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
