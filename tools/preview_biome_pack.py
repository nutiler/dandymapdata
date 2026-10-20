"""Assemble review previews from actual staged or archived biome-pack textures.

No styling generator is imported or run. Every preview pixel comes from a
manifest-addressed TGA, or from an explicitly clear tile. If --zip is supplied,
the ZIP entries are the preview input and are compared with staging as both
encoded bytes and decoded RGBA pixels before use.
"""
from __future__ import annotations

import argparse
from functools import lru_cache
import hashlib
import io
import json
import math
from pathlib import Path
import time
import zipfile

from lupa import LuaRuntime
from PIL import Image, ImageDraw


SAMPLES = (
    ("elwynn-roads-bridge", "Elwynn roads and bridges", "local-azeroth", 30, 49),
    ("stormwind-harbor", "Stormwind city and harbor", "local-azeroth", 29, 47),
    ("westfall-coast", "Westfall coastline", "local-azeroth", 28, 51),
    ("duskwood-gray-terrain", "Duskwood gray terrain", "local-azeroth", 33, 50),
    ("stranglethorn-paths", "Stranglethorn paths (material limit)", "local-azeroth", 31, 54),
    ("mountain-snow", "Mountain and snow terrain", "local-azeroth", 33, 40),
    ("kalimdor", "Kalimdor", "local-kalimdor", 36, 31),
    ("zephras-coast", "Zephras Isle coast", "local-2991", 28, 26),
)
SIZE = 512
OCEAN = (1, 29, 41, 255)
DARK = (24, 32, 34, 255)


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def hash_file(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def composite(image: Image.Image, checker=False) -> Image.Image:
    background = Image.new("RGBA", image.size, DARK if not checker else (237, 237, 232, 255))
    if checker:
        draw = ImageDraw.Draw(background)
        for y in range(0, image.height, 32):
            for x in range(0, image.width, 32):
                if (x // 32 + y // 32) % 2:
                    draw.rectangle((x, y, x + 31, y + 31), fill=(209, 213, 213, 255))
    return Image.alpha_composite(background, image)


class PackReader:
    def __init__(self, pack: Path, archive_path: Path | None):
        self.pack = pack.resolve(strict=True)
        self.manifest_raw = (self.pack / "manifest.json").read_bytes()
        self.manifest = json.loads(self.manifest_raw.decode("utf-8-sig"))
        require(self.manifest["native_zoom"] == 7 and self.manifest["tile_size"] == SIZE,
                "Only the native zoom-7, 512-pixel reviewed pack is supported")
        self.maps = {row["id"]: row for row in self.manifest["maps"]}
        self.files = {row["path"]: row for row in self.manifest["files"]}
        self.archive = zipfile.ZipFile(archive_path) if archive_path else None
        self.archive_path = archive_path
        self.records: dict[str, dict] = {}
        if self.archive:
            archived_manifest = self.archive.read(self.manifest["name"] + "/manifest.json")
            require(archived_manifest == self.manifest_raw, "ZIP/staging manifest bytes differ")

    @lru_cache(maxsize=32)
    def read(self, mid: str, x: int, y: int) -> Image.Image:
        row = self.maps[mid]
        key = f"7/{x}/{y}"
        if not row["tiles"].get(key):
            return Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
        relative = f"Tiles/{self.manifest['asset_revision']}/{mid}/{key}.tga"
        expected = self.files[relative]
        staged_raw = (self.pack / relative).read_bytes()
        digest = sha(staged_raw)
        require(digest == expected["sha256"] and len(staged_raw) == expected["bytes"],
                f"Staged preview input differs from manifest: {relative}")
        actual_raw = staged_raw
        archive_equal = pixel_equal = None
        if self.archive:
            actual_raw = self.archive.read(self.manifest["name"] + "/" + relative)
            archive_equal = actual_raw == staged_raw
            require(archive_equal, f"Archived preview input differs from staging bytes: {relative}")
        with Image.open(io.BytesIO(actual_raw)) as image:
            image.load()
            require(image.format == "TGA" and image.mode == "RGBA" and image.size == (SIZE, SIZE),
                    f"Preview input is not native RGBA TGA: {relative}")
            result = image.copy()
        if self.archive:
            with Image.open(io.BytesIO(staged_raw)) as staged:
                staged.load()
                pixel_equal = staged.mode == result.mode and staged.size == result.size and staged.tobytes() == result.tobytes()
                require(pixel_equal, f"Archive/staging decoded RGBA pixels differ: {relative}")
        self.records[relative] = {"sha256": digest, "bytes": len(actual_raw),
                                  "decoded_rgba_sha256": sha(result.tobytes()),
                                  "archive_staging_bytes_equal": archive_equal,
                                  "archive_staging_pixels_equal": pixel_equal}
        return result

    def close(self):
        if self.archive:
            self.archive.close()


class SourceReader:
    def __init__(self, source: Path, expected_catalog_hash: str):
        self.source = source.resolve(strict=True)
        raw = (self.source / "Data.lua").read_bytes()
        require(sha(raw) == expected_catalog_hash, "Original source catalog differs from packaged provenance")
        lua = LuaRuntime(unpack_returned_tuples=True)
        lua.execute(raw.decode("utf-8-sig"))
        catalog = lua.globals().DANDEMapData
        self.tiles = {mid: dict(entries.items()) for mid, entries in catalog.tiles.items()}
        self.records = {"Data.lua": {"sha256": sha(raw), "bytes": len(raw)}}

    @lru_cache(maxsize=32)
    def read(self, mid: str, x: int, y: int) -> Image.Image:
        key = f"7/{x}/{y}"
        if not self.tiles[mid].get(key):
            return Image.new("RGBA", (SIZE, SIZE), OCEAN)
        relative = f"Tiles/{mid}/{key}.tga"
        raw = (self.source / relative).read_bytes()
        self.records[relative] = {"sha256": sha(raw), "bytes": len(raw)}
        with Image.open(io.BytesIO(raw)) as image:
            image.load()
            require(image.mode == "RGBA" and image.size == (SIZE, SIZE), f"Invalid original preview source: {relative}")
            return image.copy()


def sample_origin(reader: SourceReader, mid: str, x: int, y: int) -> tuple[int, int]:
    # These are preview frames only. Native tile positions are never altered.
    candidates = [(x + dx, y + dy) for dx in range(-2, 3) for dy in range(-2, 3)]
    candidates.sort(key=lambda xy: ((xy[0] - x) ** 2 + (xy[1] - y) ** 2, xy))
    for cx, cy in candidates:
        keys = [f"7/{cx + dx}/{cy + dy}" for dx in (0, 1) for dy in (0, 1)]
        if all(key in reader.tiles[mid] for key in keys) and any(reader.tiles[mid][key] for key in keys):
            return cx, cy
    raise ValueError(f"No manifest-covered 2x2 preview near requested frame: {mid}/{x}/{y}")


def assemble(reader, mid, x, y):
    image = Image.new("RGBA", (SIZE * 2, SIZE * 2), (0, 0, 0, 0))
    for dy in (0, 1):
        for dx in (0, 1):
            image.paste(reader.read(mid, x + dx, y + dy), (dx * SIZE, dy * SIZE))
    return image


def make_previews(pack: Path, archive: Path | None, source: Path, output: Path) -> dict:
    pack = pack.resolve(strict=True)
    source = source.resolve(strict=True)
    output = output.resolve()
    require(output != pack and pack not in output.parents and output != source and source not in output.parents,
            "Preview output must be outside source and packaged staging")
    require(not output.exists() or not any(output.iterdir()), "Preserve earlier previews; choose a fresh output directory")
    output.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    reader = PackReader(pack, archive)
    original = SourceReader(source, reader.manifest["provenance"]["source_manifest_sha256"])
    records = []
    contact = Image.new("RGB", (3 * SIZE, 3 * (SIZE + 32)), DARK[:3])
    contact_draw = ImageDraw.Draw(contact)
    try:
        for index, (slug, title, mid, rx, ry) in enumerate(SAMPLES):
            require(mid in reader.maps, f"Requested preview map is not supported: {mid}")
            x, y = sample_origin(original, mid, rx, ry)
            native = assemble(original, mid, x, y)
            packaged = assemble(reader, mid, x, y)
            sheet = Image.new("RGB", (SIZE * 3, SIZE + 36), DARK[:3])
            draw = ImageDraw.Draw(sheet)
            draw.text((10, 6), f"{title}: {mid} 7/{x}/{y}, 2x2 native cells. Original source | Pack on dark | Pack on checkerboard", fill="white")
            for col, image in enumerate((native, composite(packaged), composite(packaged, True))):
                sheet.paste(image.convert("RGB").resize((SIZE, SIZE), Image.Resampling.LANCZOS), (col * SIZE, 30))
            comparison_name = f"{slug}-comparison.png"
            sheet.save(output / comparison_name)
            packaged.save(output / f"{slug}-packaged-rgba.png")
            native.save(output / f"{slug}-source.png")
            composite(packaged).save(output / f"{slug}-packaged-dark.png")
            composite(packaged, True).save(output / f"{slug}-packaged-checker.png")
            cx, cy = (index % 3) * SIZE, (index // 3) * (SIZE + 32)
            contact_draw.text((cx + 8, cy + 7), f"{title}: 7/{x}/{y}", fill="white")
            contact.paste(composite(packaged).convert("RGB").resize((SIZE, SIZE), Image.Resampling.LANCZOS), (cx, cy + 28))
            record = {"name": slug, "map_id": mid, "requested_top_left": f"7/{rx}/{ry}",
                      "actual_top_left": f"7/{x}/{y}", "native_cell_count": 4,
                      "comparison": comparison_name, "packaged_rgba_sha256": sha(packaged.tobytes()),
                      "input": "ZIP entries" if archive else "Staged TGA files",
                      "frame_adjusted_to_manifest_coverage": (x, y) != (rx, ry)}
            records.append(record)
            print(json.dumps({"phase": "packaged_preview", "sample": slug, "top_left": f"7/{x}/{y}"}), flush=True)
        contact.save(output / "packaged-contact-sheet.png")

        overviews = []
        mini = 32
        for mid, row in sorted(reader.maps.items()):
            left, top = math.floor(row["left"]), math.floor(row["top"])
            width = math.ceil(row["right"]) - left
            height = math.ceil(row["bottom"]) - top
            image = Image.new("RGBA", (width * mini, height * mini), (0, 0, 0, 0))
            true_count = false_count = 0
            for key, available in sorted(row["tiles"].items()):
                _, x, y = map(int, key.split("/"))
                if not available:
                    false_count += 1
                    continue
                tile = reader.read(mid, x, y).resize((mini, mini), Image.Resampling.LANCZOS)
                image.paste(tile, ((x - left) * mini, (y - top) * mini))
                true_count += 1
            image.save(output / f"overview-{mid}-rgba.png")
            preview = composite(image).convert("RGB")
            labeled = Image.new("RGB", (preview.width, preview.height + 32), DARK[:3])
            ImageDraw.Draw(labeled).text((8, 8), f"{row['name']} | native zoom 7, original tile bounds | overview only: {mini}px per ADT cell", fill="white")
            labeled.paste(preview, (0, 32))
            overview_name = f"overview-{mid}.png"
            labeled.save(output / overview_name)
            overviews.append({"map_id": mid, "preview": overview_name, "overview_pixels_per_cell": mini,
                              "bounds": {key: row[key] for key in ("left", "top", "right", "bottom")},
                              "true_tiles_read": true_count, "explicit_clear_tiles": false_count,
                              "rgba_width": image.width, "rgba_height": image.height})
            print(json.dumps({"phase": "packaged_overview", "map_id": mid, "textures": true_count}), flush=True)
    finally:
        reader.close()

    for relative, record in reader.records.items():
        require(hash_file(pack / relative) == record["sha256"], f"Staged texture changed during preview assembly: {relative}")
    for relative, record in original.records.items():
        require(hash_file(source / relative) == record["sha256"], f"Original source changed during preview assembly: {relative}")
    coverage_raw = (pack / "coverage.json").read_bytes()
    coverage = json.loads(coverage_raw.decode("utf-8-sig"))
    require(coverage["summary"]["selected_maps"] == 3, "Unexpected reviewed outdoor coverage")
    require(all(not row["selected"] for row in coverage["maps"] if row["id"].startswith("local-wmo-")),
            "Preview must not imply support for an unreviewed WMO floor")
    seam_raw = (pack / "seams.json").read_bytes()
    require(sha(seam_raw) == reader.files["seams.json"]["sha256"],
            "Packaged seam evidence differs from manifest")
    seam_data = json.loads(seam_raw.decode("utf-8-sig"))
    require(seam_data["status"] == "passed" and seam_data["mismatches"] == 0,
            "Packaged full-boundary context validation did not pass")
    seam_archive_equal = None
    if archive:
        with zipfile.ZipFile(archive) as archive_reader:
            seam_archive_equal = archive_reader.read(reader.manifest["name"] + "/seams.json") == seam_raw
        require(seam_archive_equal, "ZIP/staging seam evidence differs")
    report = {"schema": 1, "status": "passed", "pack_name": reader.manifest["name"],
              "version": reader.manifest["version"], "manifest_sha256": sha(reader.manifest_raw),
              "archive": str(archive) if archive else None,
              "archive_sha256": hash_file(archive) if archive else None,
              "preview_inputs": "Actual ZIP texture entries" if archive else "Actual staged texture files",
              "generation": "No styling or source-derived texture generation was run",
              "samples": records, "overviews": overviews,
              "read_pack_texture_count": len(reader.records), "read_pack_textures": dict(sorted(reader.records.items())),
              "source_preview_inputs": dict(sorted(original.records.items())),
              "archive_staging_encoded_bytes_equal": all(row["archive_staging_bytes_equal"] for row in reader.records.values()) if archive else None,
              "archive_staging_decoded_rgba_equal": all(row["archive_staging_pixels_equal"] for row in reader.records.values()) if archive else None,
              "source_and_staging_unchanged": True,
              "supported_interiors": [],
              "interior_reason": "No independent WMO floor or separately composited city interior is included in the reviewed biome pack. Preview labels do not infer floor transforms.",
              "coverage_sha256": sha(coverage_raw),
              "packaged_seam_verification": {key: seam_data[key] for key in
                    ("status", "neighbor_pairs", "exact_rgba_strip_comparisons", "strip_width_native_pixels", "mismatches")},
              "packaged_seam_evidence_sha256": sha(seam_raw),
              "archive_staging_seam_evidence_equal": seam_archive_equal,
              "elapsed_seconds": round(time.monotonic() - started, 3),
              "preview_tool_sha256": hash_file(Path(__file__))}
    report["previews"] = [{"path": path.name, "bytes": path.stat().st_size, "sha256": hash_file(path)}
                          for path in sorted(output.glob("*.png"))]
    (output / "preview-verification.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return {"status": "passed", "output": str(output), "samples": len(records), "overviews": len(overviews),
            "actual_pack_textures_verified": len(reader.records), "archive_pixel_comparison": bool(archive)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pack", type=Path, required=True)
    parser.add_argument("--zip", dest="archive", type=Path)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(make_previews(args.pack, args.archive, args.source, args.output), indent=2), flush=True)


if __name__ == "__main__":
    main()
