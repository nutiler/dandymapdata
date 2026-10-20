# Local biome automap library

This separate data-only asset library follows the approved October 17, 2026
reference from the map-style chat. It does not replace Local Textures, modify
clean-v2 outlines, install an addon, or add a selectable runtime style.

The new offline generator reads the installed `DandyMapData` catalog and native
textures. The original exports are not required for this read-only derivation.
It retains native 512 by 512 RGBA resolution, zoom 7, dataset IDs, ADT addresses,
bounds, orientation and world-coordinate basis. Only the three outdoor datasets
reviewed by `DandyMap/tools/AUTOMAP-OUTLINES.md` are selected. The source audit
lists every other dataset and floor limitation explicitly.

## Style and source interpretation

Measured soft biome colors and land alpha come from the approved reference.
Mountains are transparent with pale boundaries. Water is RGB 65,159,214 with
alpha 32 for wide interiors, 145 for shores and 80 for narrow streams. Source
paths use stronger brown/tan lines; compact colored roofs supply hollow ivory
footprints. Markers, labels, player arrows and quest data remain runtime layers.

The material classifiers use native image colors, local texture and bounded
neighborhood evidence. They are visual estimates, not authoritative collision,
walkability, exact building geometry or game zone boundaries. Gray paving,
shore material, shadows and rock can be visually ambiguous. Do not describe
these classifications as navigation data. No endpoints or new paths are drawn.

A 384-source-pixel halo is assembled from authoritative neighboring tiles before
classification and cropping. Globally aligned two-by-two batches share that
context without changing the original cell crops. Explicit source false entries remain transparent
without ancestor fallback. New entirely clear images also become false entries.
Textures use the existing Forever-compatible uncompressed type-2, 32-bit RGBA
TGA format. Clear pixels have zero RGB as well as zero alpha.

## Rebuild and validate

Use the bundled Python with `Runtime/Python/python-packages`, Pillow, NumPy and
lupa. SciPy, a model API, and image generation services are not required.
Choose a fresh unique build directory for every run. From the workspace root:

```powershell
python DandyMapData/tools/audit_biome_sources.py --source SOURCE_PACK --output BUILD/audit
python DandyMapData/tools/generate_biome_automap.py --source SOURCE_PACK --audit BUILD/audit --preview BUILD/previews --generate BUILD/staging/DandyMapAutomapBiomes
python DandyMapData/tools/finalize_biome_metadata.py --pack BUILD/staging/DandyMapAutomapBiomes --approved-reference APPROVED_PNG --approved-settings APPROVED_SETTINGS_JSON
python DandyMapData/tools/validate_biome_geometry.py --source SOURCE_PACK --pack BUILD/staging/DandyMapAutomapBiomes --output BUILD/geometry.json
python DandyMapData/tools/package_biome_automap.py --pack BUILD/staging/DandyMapAutomapBiomes --output BUILD/release
python DandyMapData/tools/preview_biome_pack.py --source SOURCE_PACK --pack BUILD/staging/DandyMapAutomapBiomes --zip BUILD/release/DandyMapAutomapBiomes-1.0.0-local.1.zip --output BUILD/packaged-previews
```

The generator refuses existing staging, verifies every decoded output against
its generated pixels, hashes source images and code, and checks them again after
generation. The geometry validator compares twelve cells against uninterrupted
neighborhood rendering and audits every manifest coordinate and adjacency.
The packager preserves staged metadata exactly and verifies every archive file
by SHA-256 and CRC. Previews are assembled from the actual staged/archive TGAs.
The separate metadata finalizer records the approved reference hashes and the
reviewed empty CurseForge relations list before packaging. It verifies the
existing manifest first and cannot change texture pixels. The approved reference
is a style example, not a georeferenced image or a source for tile placement.

Run all `tests/test_biome_*.py` files, the existing
`DandyMap/tests/test_automap_outlines.py`, and the current Map suite. A sandbox
with a restricted default Temp directory can use a fresh workspace-local
TMP/TEMP directory without changing the tests. Keep audit evidence outside
staging. Preserve prior builds and accepted releases.

## DandyMap integration handoff

The TOC loads only `Data.lua`, exposing `DandyMapAutomapBiomes`. It does not write
SavedVariables or register with an invented runtime API. The matching JSON
manifest contains each map's bounds, native zoom, revisioned texture root and
true/false tile keys. Integration belongs to the DandyMap chat.

The consumer must retain neutral vertex colors, per-pixel alpha and the native
zoom-7 coordinate basis, including when displayed at another scale. It must
keep runtime markers independent, honor explicit clear cells, and retain its
normal fallback on unsupported datasets. Do not overwrite `DANDEMapData` or
`ns.AutomapOutlines`. Native GPU filtering, alpha appearance, zoom/pan alignment,
and ambiguous material classifications still need live acceptance after the
separate runtime work.

Known material limits include missing faint gray cemetery, Stranglethorn and
Westfall paths, incomplete city paving, simplified docks and image-derived roof
footprints. Some Zephras rocky shoreline can resemble brown road material, and
one thin native export boundary fragment remains visible there. Broad gray
terrain can yield coarse cutouts. The snow sample removes nearly all snowy
terrain and retains scattered brown fragments. Mechanical validation does not
approve exact playable-terrain fidelity in these areas. Broad color washes follow the source
appearance, rather than authoritative named-zone polygons. Source addresses and
world transforms remain exact; material interpretations are visual estimates.
