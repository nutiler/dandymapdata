"""Read-only before/after evidence for protected texture-pack build inputs.

Records file metadata and selected SHA-256 hashes, never file contents. Only the
explicit output JSON is written. No addon, settings, source art or release file
is installed, replaced, removed or otherwise modified by this tool.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time


WORKSPACE = Path(__file__).resolve().parents[2]
CLIENT = Path(r"C:\Program Files (x86)\World of Warcraft\_classic_beta_")


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def record(path: Path, with_hash: bool = False) -> dict:
    before = path.stat()
    result = {"bytes": before.st_size, "mtime_ns": before.st_mtime_ns}
    if with_hash:
        result["sha256"] = digest(path)
        after = path.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            result["changed_during_hash"] = True
    return result


def walk(root: Path):
    if not root.is_dir():
        return
    for path in sorted(root.rglob("*")):
        if path.is_file():
            yield path


def add(files: dict, path: Path, with_hash: bool = False) -> None:
    files[path.as_posix()] = record(path, with_hash)


def snapshot() -> dict:
    started = time.monotonic()
    addons = CLIENT / "Interface/AddOns"
    wtf = CLIENT / "WTF"
    releases = [WORKSPACE / "Tools/DandyMapData/releases", WORKSPACE / "Tools/AddonUploader/releases"]
    groups = {name: {} for name in ("installed_addons", "saved_variables_and_enable_lists",
                                   "automap_clean_v2", "preserved_release_artifacts", "existing_texture_variants")}
    missing_roots = []
    for root in (addons, wtf, *releases, WORKSPACE / "output/imagegen"):
        if not root.is_dir():
            missing_roots.append(root.as_posix())
    for path in walk(addons):
        add(groups["installed_addons"], path)
    for path in walk(wtf):
        is_saved = any(part.lower() == "savedvariables" for part in path.parts)
        if ((is_saved and path.suffix.lower() in (".lua", ".bak"))
                or path.name.lower() == "addons.txt"):
            add(groups["saved_variables_and_enable_lists"], path, True)
    for root in (WORKSPACE / "DandyMap/addons/DandyMap", addons / "DandyMap", addons / "DandyMapDev"):
        manifest = root / "AutomapOutlineData.lua"
        if manifest.is_file():
            add(groups["automap_clean_v2"], manifest, True)
        contour = root / "Media/AutomapOutlines/clean-v2"
        if not contour.is_dir():
            missing_roots.append(contour.as_posix())
        for path in walk(contour):
            add(groups["automap_clean_v2"], path, True)
    for root in releases:
        for path in walk(root):
            # Large ZIPs retain exact size/mtime evidence. Their accepted checksums
            # and receipts are separately hashed without rereading GiB archives.
            with_hash = path.suffix.lower() == ".json" or "sha256" in path.name.lower() or "checksum" in path.name.lower()
            add(groups["preserved_release_artifacts"], path, with_hash)
    for path in walk(WORKSPACE / "output/imagegen"):
        add(groups["existing_texture_variants"], path)
    return {"schema": 1, "captured_utc": datetime.now(timezone.utc).isoformat(),
            "workspace": WORKSPACE.as_posix(), "client": CLIENT.as_posix(),
            "scope": {"installed_addons": "All installed AddOns file sizes and modification times",
                      "saved_variables_and_enable_lists": "SavedVariables Lua/backups and AddOns.txt sizes, times and SHA-256",
                      "automap_clean_v2": "Canonical/public/Dev clean-v2 textures and registration manifest SHA-256",
                      "preserved_release_artifacts": "All release file sizes/times plus JSON/checksum SHA-256",
                      "existing_texture_variants": "Existing output/imagegen variants file sizes and times"},
            "missing_roots": missing_roots, "groups": groups,
            "file_counts": {name: len(files) for name, files in groups.items()},
            "hashed_file_counts": {name: sum("sha256" in record for record in files.values()) for name, files in groups.items()},
            "elapsed_seconds": round(time.monotonic() - started, 3)}


def compare(before: dict, after: dict) -> dict:
    result = {}
    for name in sorted(set(before["groups"]) | set(after["groups"])):
        old = before["groups"].get(name, {})
        new = after["groups"].get(name, {})
        added = sorted(set(new) - set(old))
        removed = sorted(set(old) - set(new))
        changed = {path: {"before": old[path], "after": new[path]}
                   for path in sorted(set(old) & set(new)) if old[path] != new[path]}
        result[name] = {"unchanged": not added and not removed and not changed,
                        "before_count": len(old), "after_count": len(new),
                        "added": added, "removed": removed, "changed": changed}
    return {"all_observed_files_unchanged": all(group["unchanged"] for group in result.values()),
            "groups": result,
            "interpretation": "Changes are observed external state differences; this read-only audit does not infer which process caused them."}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--compare", type=Path, help="Earlier snapshot to compare without modifying it")
    args = parser.parse_args()
    output = args.output.resolve()
    if output.exists():
        raise FileExistsError("Preserve earlier snapshots; choose a fresh output path")
    data = snapshot()
    if args.compare:
        data["baseline"] = args.compare.resolve().as_posix()
        data["comparison"] = compare(json.loads(args.compare.read_text(encoding="utf-8-sig")), data)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(data, indent=2) + "\n")
    print(json.dumps({"output": str(output), "file_counts": data["file_counts"],
                      "hashed_file_counts": data["hashed_file_counts"],
                      "missing_roots": data["missing_roots"],
                      "unchanged": data.get("comparison", {}).get("all_observed_files_unchanged"),
                      "elapsed_seconds": data["elapsed_seconds"]}, indent=2))


if __name__ == "__main__":
    main()
