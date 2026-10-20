"""Build core-ready Outline Lite from approved native-cell artwork, read only.

Only approved road, building and water line pixels survive. Exterior coast
edges use the authoritative source background. This does not estimate collision,
invent paths, close gaps, join endpoints, infer zones, or change world geometry.
"""
from __future__ import annotations
import argparse
from functools import lru_cache
import hashlib
import io
import json
from pathlib import Path
import sys
import time
import zipfile

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

SIZE = 512
OUTPUT_SIZE = 64
HALO = 32
VERSION = '1.0.0-local.3'
REVISION = 'lite-v1'
OCEAN = (1, 29, 41, 255)


def require(v, message):
    if not v:
        raise ValueError(message)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def dump(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, sort_keys=True)+'\n', encoding='utf-8')


def dilate(mask):
    return np.asarray(Image.fromarray(np.uint8(mask)*255).filter(ImageFilter.MaxFilter(3))) > 0


def reduce_feature(mask, strength):
    """Keep every source-supported feature with aligned 8x8 coverage sampling."""
    h, w = mask.shape
    require(h % 8 == 0 and w % 8 == 0, 'Native sampling grid must be aligned')
    coverage = mask.reshape(h//8, 8, w//8, 8).mean((1, 3))
    return np.sqrt(coverage)*strength


def outline(master, native, known, settings):
    a = np.asarray(master.convert('RGBA'))
    src = np.asarray(native.convert('RGBA'))
    roads = np.all(a == settings['road']['edge'], axis=2) | np.all(a == settings['road']['center'], axis=2)
    buildings = np.all(a == settings['building'], axis=2)
    water_color = np.all(a[..., :3] == settings['water']['rgb'], axis=2)
    banks = water_color & ((a[..., 3] == settings['water']['shoreline_alpha']) | (a[..., 3] == settings['water']['stream_alpha']))
    exterior = (src[..., 3] == 0) | np.all(np.abs(src[..., :3].astype(np.int16)-OCEAN[:3]) <= 2, axis=2)
    # A missing dataset cell is unknown coverage. It must not become a coast.
    valid = ~exterior & known
    coast = valid & dilate(exterior & known) & (a[..., 3] > 0)
    # Do not put water-edge ink across a road or bridge from the approved art.
    banks = (banks | coast) & ~roads
    masks = {'roads': roads, 'shorelines_and_streams': banks, 'building_footprints': buildings}
    channels = [reduce_feature(roads, 238), reduce_feature(banks, 204), reduce_feature(buildings, 204)]
    alpha = np.uint8(np.floor(np.maximum.reduce(channels)/17+.5)*17)
    out = np.zeros((*alpha.shape, 4), dtype=np.uint8)
    out[alpha > 0, :3] = 255
    out[..., 3] = alpha
    return Image.fromarray(out), {k: int(v.sum()) for k, v in masks.items()}


class Reader:
    def __init__(self, master: Path, source: Path):
        self.master = master.resolve(strict=True)
        self.source = source.resolve(strict=True)
        self.manifest = read(self.master/'manifest.json')
        require(self.manifest['native_zoom'] == 7 and self.manifest['tile_size'] == 512, 'Approved 512 master required')
        self.maps = {m['id']: m for m in self.manifest['maps']}
        self.files = {f['path']: f for f in self.manifest['files']}
        self.source_hashes = read(self.master/'source-hashes.json')
        self.loaded = {}
        self.verify('Data.lua', (self.source/'Data.lua').read_bytes(), self.source_hashes['Data.lua'], 'source')

    def verify(self, rel, raw, expected, kind):
        expected_sha = expected if isinstance(expected, str) else expected['sha256']
        require(sha(raw) == expected_sha, 'Source provenance differs: '+rel)
        self.loaded[kind+':'+rel] = {'path': str((self.source if kind=='source' else self.master)/rel), 'sha256': sha(raw), 'bytes': len(raw)}

    @lru_cache(maxsize=80)
    def cell(self, mid, x, y):
        key = f'7/{x}/{y}'
        known = key in self.maps[mid]['tiles']
        exists = self.maps[mid]['tiles'].get(key, False)
        blank = Image.new('RGBA', (SIZE, SIZE), (0, 0, 0, 0))
        sea = Image.new('RGBA', (SIZE, SIZE), OCEAN)
        art = blank
        if exists:
            rel = f'Tiles/{self.manifest["asset_revision"]}/{mid}/{key}.tga'
            raw = (self.master/rel).read_bytes()
            self.verify(rel, raw, self.files[rel], 'master')
            with Image.open(io.BytesIO(raw)) as im:
                require(im.mode == 'RGBA' and im.size == (SIZE,SIZE), 'Invalid master dimensions or alpha')
                art = im.copy()
        original = f'Tiles/{mid}/{key}.tga'
        # Seven native nonempty cells were intentionally cleared by the approved
        # master. Retain their real source context rather than treating them as
        # artificial ocean next to neighboring land.
        if original not in self.source_hashes:
            require(not exists, 'Approved source hash is missing')
            return art, sea, known
        source_raw = (self.source/original).read_bytes()
        self.verify(original, source_raw, self.source_hashes[original], 'source')
        with Image.open(io.BytesIO(source_raw)) as src:
            require(src.mode == 'RGBA' and src.size == (SIZE,SIZE), 'Invalid source dimensions or alpha')
            return art, src.copy(), known

    def frame(self, mid, x, y, w=1, h=1):
        dims = (SIZE*w+2*HALO, SIZE*h+2*HALO)
        master = Image.new('RGBA', dims, (0, 0, 0, 0))
        native = Image.new('RGBA', dims, OCEAN)
        known = Image.new('L', dims, 0)
        for dy in range(-1, h+1):
            for dx in range(-1, w+1):
                px, py = HALO+dx*SIZE, HALO+dy*SIZE
                l, t, r, b = max(0, px), max(0, py), min(dims[0], px+SIZE), min(dims[1], py+SIZE)
                if r <= l or b <= t:
                    continue
                art, src, covered = self.cell(mid, x+dx, y+dy)
                crop = (l-px, t-py, r-px, b-py)
                master.paste(art.crop(crop), (l, t)); native.paste(src.crop(crop), (l, t))
                if covered:
                    known.paste(255, (l, t, r, b))
        return master, native, np.asarray(known) > 0

    def render(self, mid, x, y, w=1, h=1):
        return outline(*self.frame(mid, x, y, w, h), self.manifest['settings'])


def guards(im):
    px = HALO//8; n = OUTPUT_SIZE
    boxes = {'left_inside': (px, px, px+1, px+n), 'left_outside': (px-1, px, px, px+n),
             'right_inside': (px+n-1, px, px+n, px+n), 'right_outside': (px+n, px, px+n+1, px+n),
             'top_inside': (px, px, px+n, px+1), 'top_outside': (px, px-1, px+n, px),
             'bottom_inside': (px, px+n-1, px+n, px+n), 'bottom_outside': (px, px+n, px+n, px+n+1)}
    return {k: sha(im.crop(box).tobytes()) for k, box in boxes.items()}


def lua_value(value):
    if isinstance(value, bool): return 'true' if value else 'false'
    if isinstance(value, str): return json.dumps(value)
    if isinstance(value, (int, float)): return str(value)
    if isinstance(value, dict): return '{'+','.join('['+lua_value(k)+']='+lua_value(v) for k,v in value.items())+'}'
    raise TypeError(type(value))


def package(core, destination):
    require(not destination.exists(), 'Do not replace an existing ZIP')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(destination, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for path in sorted(core.rglob('*')):
            if path.is_file():
                info = zipfile.ZipInfo(path.relative_to(core).as_posix(), (2026, 10, 17, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o100644 << 16
                z.writestr(info, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    with zipfile.ZipFile(destination) as z:
        require(z.testzip() is None, 'ZIP CRC check failed')
        expected = {p.relative_to(core).as_posix(): p for p in core.rglob('*') if p.is_file()}
        require(set(z.namelist()) == set(expected), 'ZIP reference inventory differs')
        for rel, path in expected.items():
            require(z.read(rel) == path.read_bytes(), 'ZIP bytes differ: '+rel)
    return {'zip': str(destination), 'zip_bytes': destination.stat().st_size,
            'zip_sha256': sha(destination.read_bytes()), 'extracted_bytes': sum(p.stat().st_size for p in expected.values()),
            'file_count': len(expected), 'budget_bytes': 1048576, 'within_download_target': destination.stat().st_size <= 1048576}


def build(master, source, root, preview_only=False):
    started = time.monotonic()
    output = root/'lite'
    require(not output.exists(), 'Use a fresh Lite build directory')
    output.mkdir(parents=True)
    reader = Reader(master, source)
    dump(output/'settings.json', {'version': VERSION, 'asset_revision': REVISION, 'native_zoom': 7, 'source_tile_size': SIZE,
        'tile_size': OUTPUT_SIZE, 'halo_native_pixels': HALO, 'alpha_quantum': 17,
        'road_alpha_max': 238, 'shore_and_building_alpha_max': 204,
        'reduction': 'Aligned 8x8 source feature coverage, square-root response, nearest 17 alpha quantization; white tintable RGB',
        'features': 'Approved road edge/center, water bank/stream and building pixels; native known-exterior coast boundaries',
        'removed': 'Biome fills, mountain fill/contours and terrain texture noise',
        'geometry': 'No route invention, endpoint joining, gap closure, rotation or map reprojection; visual features only'})
    preview(reader, output/'previews')
    if preview_only:
        return {'status': 'preview', 'output': str(output)}
    core = output/'core-ready'; core.mkdir()
    records = []; all_guards = {}; alpha_pixels = 0; blank_true = 0; raw_feature_counts = {}
    runtime_maps = {}
    for mid, m in reader.maps.items():
        row = {k: m[k] for k in ('id', 'name', 'left', 'top', 'right', 'bottom', 'zoom', 'tiles')}
        row['textureRoot'] = f'Interface\\AddOns\\DandyMap\\Media\\AutomapOutlines\\{REVISION}\\{mid}\\'
        row['tile_size'] = OUTPUT_SIZE; row['source_tile_size'] = SIZE; row['asset_revision'] = REVISION
        runtime_maps[mid] = row
        keys = [k for k,v in m['tiles'].items() if v]
        keys.sort(key=lambda k: (int(k.split('/')[2]), int(k.split('/')[1])))
        for at, key in enumerate(keys):
            _, x, y = map(int, key.split('/'))
            image, feature_counts = reader.render(mid, x, y)
            all_guards[mid+'/'+key] = guards(image)
            im = image.crop((4, 4, 68, 68))
            arr = np.asarray(im)
            alpha_pixels += int((arr[...,3] > 0).sum())
            blank_true += int(not np.any(arr[...,3]))
            rel = f'Media/AutomapOutlines/{REVISION}/{mid}/{key}.tga'
            path = core/rel; path.parent.mkdir(parents=True, exist_ok=True)
            im.save(path, format='TGA', compression=None)
            with Image.open(path) as check:
                require(check.mode == 'RGBA' and check.size == (64,64) and check.tobytes() == im.tobytes(), 'TGA roundtrip differs')
            raw = path.read_bytes()
            records.append({'path': rel, 'bytes': len(raw), 'sha256': sha(raw), 'map_id': mid, 'tile': key})
            raw_feature_counts[mid+'/'+key] = feature_counts
            if (at+1)%100 == 0:
                print(f'{mid}: {at+1}/{len(keys)} Lite tiles', flush=True)
    runtime = '-- Outline Lite '+VERSION+'. Offline visual linework, not collision or walkability.\nlocal _,ns=...\nns.AutomapOutlines='+lua_value(runtime_maps)+'\n'
    (core/'AutomapOutlineData.lua').write_text(runtime, encoding='utf-8')
    seam_pairs = 0; compared_guards = 0
    clear_strip = sha(bytes(OUTPUT_SIZE*4))
    for mid, m in reader.maps.items():
        for key in m['tiles']:
            _, x, y = map(int, key.split('/'))
            a = all_guards.get(mid+'/'+key)
            for ox, oy, pairs in ((1,0,(('right_outside','left_inside'),('right_inside','left_outside'))), (0,1,(('bottom_outside','top_inside'),('bottom_inside','top_outside')))):
                neighbor = f'7/{x+ox}/{y+oy}'
                if neighbor not in m['tiles']: continue
                seam_pairs += 1
                b = all_guards.get(mid+'/'+neighbor)
                if a and b:
                    for ga,gb in pairs:
                        require(a[ga] == b[gb], f'Neighbor context mismatch: {mid}/{key} {neighbor}')
                        compared_guards += 1
                elif a:
                    require(a[pairs[0][0]] == clear_strip, f'Ink leaks into explicit empty tile: {mid}/{neighbor}')
                    compared_guards += 1
                elif b:
                    require(b[pairs[1][1]] == clear_strip, f'Ink leaks into explicit empty tile: {mid}/{key}')
                    compared_guards += 1
    # Do not assume adjacent edge pixels should be identical: they are adjacent
    # world samples. Shared outside/inside guards test the same world pixels.
    for record in reader.loaded.values():
        require(sha(Path(record['path']).read_bytes()) == record['sha256'], 'Input changed during generation')
    archive = root/'release-assets'/f'DandyMap-OutlineLite-64px-{VERSION}.zip'
    result = package(core, archive)
    manifest = {'schema': 1, 'name': 'DandyMapOutlineLite', 'version': VERSION, 'asset_revision': REVISION,
        'tile_size':64, 'source_tile_size':512, 'native_zoom':7, 'maps':list(runtime_maps.values()),
        'files':records+[{'path':'AutomapOutlineData.lua','bytes':(core/'AutomapOutlineData.lua').stat().st_size,'sha256':sha((core/'AutomapOutlineData.lua').read_bytes())}],
        'master_manifest_sha256':sha((master/'manifest.json').read_bytes()),
        'coverage_manifest_sha256':sha((master/'coverage.json').read_bytes()), 'generator_sha256':sha(Path(__file__).read_bytes())}
    dump(output/'manifest.json', manifest)
    result.update({'status':'passed','texture_count':len(records),'explicit_empty_tiles':sum(not v for m in reader.maps.values() for v in m['tiles'].values()),
        'true_tiles_with_no_selected_features':blank_true,'nonzero_alpha_pixels':alpha_pixels,
        'neighbor_coordinate_pairs':seam_pairs,'same_world_guard_comparisons':compared_guards,
        'source_inputs_verified':len(reader.loaded),'elapsed_seconds':round(time.monotonic()-started,3)})
    dump(output/'generation.json',result); dump(output/'source-hashes.json',reader.loaded); dump(output/'seam-guards.json',all_guards)
    dump(output/'feature-counts.json',raw_feature_counts)
    return result


def preview(reader, output):
    from preview_biome_pack import SAMPLES
    output.mkdir(parents=True)
    # Two native cells occupy256 logical pixels at normal automap zoom128 and
    #512 at enlarged zoom256. No UI scale/native GPU parity is assumed.
    sheets = {128: Image.new('RGB',(1072,608),(24,32,34)), 256: Image.new('RGB',(1584,1680),(24,32,34))}
    for i,(slug,title,mid,x,y) in enumerate(SAMPLES):
        im,_ = reader.render(mid,x,y,2,2)
        art=im.crop((4,4,132,132)); art.save(output/(slug+'-rgba.png'))
        for zoom,sheet in sheets.items():
            side=zoom*2; columns=4 if zoom==128 else 3
            xx=8+(i%columns)*(side+8); yy=24+(i//columns)*(side+36)
            bg=Image.new('RGBA',(side,side),(24,32,34,255))
            shown=art.resize((side,side),Image.Resampling.BILINEAR)
            sheet.paste(Image.alpha_composite(bg,shown).convert('RGB'),(xx,yy))
            d=ImageDraw.Draw(sheet); d.text((xx,yy+side+2),title,fill='white')
    for zoom,sheet in sheets.items():
        ImageDraw.Draw(sheet).text((8,6),f'Outline Lite64, display {zoom}px per native cell, host bilinear preview',fill='white')
        sheet.save(output/f'lite-display-{zoom}.png')


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--master',type=Path,required=True); parser.add_argument('--source',type=Path,required=True)
    parser.add_argument('--root',type=Path,required=True); parser.add_argument('--preview-only',action='store_true')
    args=parser.parse_args()
    print(json.dumps(build(args.master.resolve(),args.source.resolve(),args.root.resolve(),args.preview_only),indent=2),flush=True)
