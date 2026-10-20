"""Read-only preservation evidence for local automap artwork builds.

The only writes are snapshots and comparison reports in the requested audit
directory. Protected roots are never opened for writing.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path


WORKSPACE = Path(__file__).resolve().parents[2]
GAME = Path("C:/Program Files (x86)/World of Warcraft/_classic_beta_")


def collect_groups() -> dict[str, list[Path]]:
    def files(root: Path) -> list[Path]:
        return sorted(p for p in root.rglob("*") if p.is_file()) if root.exists() else []

    prior = WORKSPACE / "output/texture-packs"
    groups = {
        "previous_texture_builds": [p for p in files(prior) if p.name != "current-automap-15-build.txt"],
        "canonical_dandymap": files(WORKSPACE / "DandyMap/addons/DandyMap"),
        "dandymapdata_catalog": [p for p in files(WORKSPACE / "DandyMapData")
                                  if not ({".git", "tools", "tests"} & set(p.relative_to(WORKSPACE / "DandyMapData").parts))],
        "accepted_texture_releases": files(WORKSPACE / "Tools/DandyMapData/releases/1.2"),
        "suite_release_artifacts": files(WORKSPACE / "Tools/AddonUploader/releases"),
        "suite_upload_receipts": files(WORKSPACE / "Tools/AddonUploader/upload-history"),
    }
    installed = GAME / "Interface/AddOns"
    groups["installed_public_dandy_addons"] = sorted(
        p for root in installed.glob("Dandy*") if root.is_dir() and "Dev" not in root.name
        for p in files(root)
    )
    wtf = GAME / "WTF"
    groups["observed_savedvariables"] = [p for p in files(wtf) if "SavedVariables" in p.parts]
    groups["observed_enable_lists"] = [p for p in files(wtf) if p.name.lower() == "addons.txt"]
    return groups


def digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def snapshot(groups: dict[str, list[Path]]) -> dict:
    result = {"schema": 1, "utc": datetime.now(timezone.utc).isoformat(), "groups": {}, "files": {}}
    for name, paths in groups.items():
        byte_count = 0
        for path in paths:
            before = path.stat()
            sha = digest(path)
            after = path.stat()
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise RuntimeError(f"Protected file changed while being hashed: {path}")
            result["files"][str(path.resolve())] = {
                "group": name, "bytes": before.st_size,
                "mtime_ns": before.st_mtime_ns, "sha256": sha,
            }
            byte_count += before.st_size
        result["groups"][name] = {"file_count": len(paths), "bytes": byte_count}
        print(f"{name}: {len(paths)} files, {byte_count} bytes", flush=True)
    result["file_count"] = len(result["files"])
    result["bytes"] = sum(item["bytes"] for item in result["files"].values())
    return result


def compare(before: dict, after: dict) -> dict:
    old, new = before["files"], after["files"]
    changed = [path for path in sorted(old.keys() & new.keys()) if old[path] != new[path]]
    removed = sorted(old.keys() - new.keys())
    added = sorted(new.keys() - old.keys())
    changed_groups = sorted({(old.get(p) or new[p])["group"] for p in changed + removed + added})
    return {
        "schema": 1, "utc": datetime.now(timezone.utc).isoformat(),
        "pass": not (changed or removed or added),
        "baseline_files": len(old), "rechecked_files": len(new),
        "baseline_bytes": before["bytes"], "rechecked_bytes": after["bytes"],
        "changed": changed, "removed": removed, "added": added,
        "changed_groups": changed_groups, "groups": after["groups"],
        "method": "Every protected file re-read and compared by SHA-256, length, and nanosecond modification time.",
        "scope_note": "SavedVariables may change independently in a running client. Differences are reported and never restored.",
    }


def write(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit-dir", type=Path, required=True)
    parser.add_argument("--recheck", action="store_true")
    args = parser.parse_args()
    audit = args.audit_dir.resolve()
    expected = WORKSPACE / "Tools/DandyMapData/releases/automap-1.5-artwork"
    if not audit.is_relative_to(expected):
        raise ValueError("Audit output must be inside the automap artwork release audit directory")
    audit.mkdir(parents=True, exist_ok=True)
    baseline = audit / "baseline.json"
    if not args.recheck and baseline.exists():
        raise FileExistsError(baseline)
    current = snapshot(collect_groups())
    if args.recheck:
        before = json.loads(baseline.read_text(encoding="utf-8"))
        write(audit / "final.json", current)
        report = compare(before, current)
        write(audit / "comparison.json", report)
        print(json.dumps({k: v for k, v in report.items() if k not in {"groups", "changed", "removed", "added"}}), flush=True)
    else:
        write(baseline, current)
        print(json.dumps({"baseline_files": current["file_count"], "baseline_bytes": current["bytes"]}), flush=True)


if __name__ == "__main__":
    main()
