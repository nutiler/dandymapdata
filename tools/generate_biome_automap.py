"""Build the separate biome automap library from reviewed native source tiles.

All styling is offline and coordinate preserving. Image masks describe visual
materials, never verified collision, navigation meshes or floor relationships.
"""
from __future__ import annotations
import argparse
import hashlib
import io
import json
from functools import lru_cache
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import time

import numpy as np
from PIL import Image, ImageDraw, ImageFilter
from lupa import LuaRuntime

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from biome_materials import extract_materials, SETTINGS as MATERIAL_SETTINGS
from biome_roads import extract_roads, ROAD_SUPPORT

MAPS = ('local-azeroth', 'local-kalimdor', 'local-2991')
OCEAN = (1, 29, 41, 255)
HALO = 384
SIZE = 512
NAME = 'DandyMapAutomapBiomes'
VERSION = '1.0.0-local.1'
REVISION = 'biome-v1'
SETTINGS = {
    'schema': 1, 'style': 'Approved soft biome automap', 'native_zoom': 7,
    'tile_size': SIZE, 'source_halo': HALO, 'analysis_scale': 4,
    'palette': {'green': [166, 200, 136, 161], 'teal': [141, 201, 201, 155],
                'gold': [242, 206, 130, 172], 'orange': [242, 160, 106, 160],
                'lavender': [167, 186, 231, 160]},
    'water': {'rgb': [65, 159, 214], 'fill_alpha': 32, 'shoreline_alpha': 145,
              'stream_alpha': 80, 'shoreline_width': 2},
    'road': {'edge': [126, 91, 58, 205], 'center': [204, 169, 117, 220]},
    'ivory': [242, 240, 225, 190], 'building': [242, 240, 225, 160],
    'city_wash_measured_from_approved_reference': [214,197,143,188],
    'material_masks': 'Visual source-image classification, not collision or walkability',
    'palette_smoothing_source_pixels': 48,
    'material_generator': MATERIAL_SETTINGS,
    'road_support_source_pixels': ROAD_SUPPORT,
    'source_invariants': ['No resampling of tile coordinates', 'No rotation or warp',
                          'No route invention', 'Native 7/x/y indexing'],
}


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def dump(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False, sort_keys=True) + '\n', encoding='utf-8')


def filt(mask, kind, size):
    radius=size//2
    padded=np.pad(mask.astype(np.uint8),radius,mode='edge')
    summed=np.pad(padded,((1,0),(1,0))).cumsum(0,dtype=np.uint32).cumsum(1,dtype=np.uint32)
    total=summed[size:,size:]-summed[:-size,size:]-summed[size:,:-size]+summed[:-size,:-size]
    if kind is ImageFilter.MinFilter:return total==size*size
    if kind is ImageFilter.MaxFilter:return total>0
    if kind is ImageFilter.MedianFilter:return total>size*size//2
    raise ValueError('Unsupported bounded binary filter')


def blur(array, radius):
    return np.asarray(Image.fromarray(np.uint8(np.clip(array, 0, 255))).filter(ImageFilter.GaussianBlur(radius)), dtype=np.float32)


def edge(mask, width=1):
    return mask & ~filt(mask, ImageFilter.MinFilter, 2 * width + 1)


def style(image: Image.Image) -> Image.Image:
    """Finite-neighborhood styling. The caller supplies the complete neighbor halo."""
    a = np.asarray(image.convert('RGBA'))
    rgb = a[..., :3].astype(np.float32)
    height, width = a.shape[:2]
    r, g, b = rgb.transpose(2, 0, 1)
    exterior = (a[..., 3] == 0) | np.all(np.abs(rgb - np.array(OCEAN[:3])) <= 2, axis=2)
    valid = ~exterior

    masks=extract_materials(image)
    mountain,water,buildings=masks['mountain'],masks['water'],masks['buildings']
    road=extract_roads(image) & valid
    mountain &= ~filt(road,ImageFilter.MaxFilter,5)
    mountain_edge = filt(mountain, ImageFilter.MaxFilter, 3) & ~mountain & valid & ~water

    # Gentle biome colors follow source appearance; no named zone boundaries inferred.
    small = image.resize((width//4,height//4),Image.Resampling.BOX).convert('RGB')
    land_smooth = np.asarray(small.filter(ImageFilter.GaussianBlur(12)), dtype=np.float32)
    lr, lg, lb = land_smooth.transpose(2, 0, 1)
    luminance = land_smooth.mean(2)
    weights = np.stack([
        np.clip((lg-lb-15)/30,0,1)*np.clip((lg-lr+5)/20,0,1),
        np.clip((lb-lg*.5)/35,0,1)*np.clip((lg-lr+15)/30,0,1),
        np.clip((lr-lg+5)/20,0,1)*np.clip((lg-lb-15)/35,0,1)*np.clip((lr*.30-lr+lg)/15,0,1),
        np.clip((lr-lg-lr*.20)/35,0,1),
        np.clip(1-(np.maximum.reduce([lr,lg,lb])-np.minimum.reduce([lr,lg,lb]))/35,0,1)*np.clip(luminance/100,0,1),
    ], axis=2)
    weights[..., 0] += .05
    weights /= np.maximum(weights.sum(2, keepdims=True), .001)
    palette = np.array(list(SETTINGS['palette'].values()), dtype=np.float32)
    ground_small = np.uint8(np.rint(weights @ palette))
    output = np.array(Image.fromarray(ground_small).resize((width, height), Image.Resampling.BILINEAR))
    city_mix=(blur(masks['city']*255,16)/255)[...,None]
    output=np.uint8(np.rint(output*(1-city_mix)+np.array(SETTINGS['city_wash_measured_from_approved_reference'])*city_mix))
    output[~valid | mountain] = 0
    output[mountain_edge] = SETTINGS['ivory']

    water_bank = edge(water, SETTINGS['water']['shoreline_width'])
    broad_water = filt(filt(water, ImageFilter.MinFilter, 13), ImageFilter.MaxFilter, 21)
    bridge_protection = filt(road, ImageFilter.MaxFilter, 5)
    water_bank &= ~bridge_protection
    # Exterior is only the known source background; it receives no artificial bank.
    water_bank &= ~filt(exterior, ImageFilter.MaxFilter, 5)
    output[water, :3] = SETTINGS['water']['rgb']
    output[water, 3] = np.where(water_bank[water], 145, np.where(broad_water[water], 32, 80))
    road_edge = filt(road, ImageFilter.MaxFilter, 3) & valid
    output[road_edge] = SETTINGS['road']['edge']
    output[road] = SETTINGS['road']['center']
    output[buildings] = SETTINGS['building']
    output[exterior] = 0
    output[output[..., 3] == 0, :3] = 0
    return Image.fromarray(output)


class Builder:
    def __init__(self, source: Path):
        self.source = source.resolve()
        self.data_bytes = (source / 'Data.lua').read_bytes()
        lua = LuaRuntime(unpack_returned_tuples=True)
        lua.execute(self.data_bytes.decode('utf-8-sig'))
        catalog = lua.globals().DANDEMapData
        self.maps = {}
        for _, m in catalog.maps.items():
            if m.id not in MAPS:
                continue
            self.maps[m.id] = {k: m[k] for k in ('id', 'name', 'left', 'top', 'right', 'bottom')}
            self.maps[m.id]['tiles'] = {key: bool(value) for key, value in catalog.tiles[m.id].items() if key.startswith('7/')}
        assert set(self.maps) == set(MAPS)
        self.hashes = {'Data.lua': sha(self.data_bytes)}
        self.code_bytes={name:(Path(__file__).parent/name).read_bytes() for name in (Path(__file__).name,'biome_materials.py','biome_roads.py')}

    @lru_cache(maxsize=48)
    def read(self, mid, x, y):
        key = f'7/{x}/{y}'
        if not self.maps[mid]['tiles'].get(key):
            return Image.new('RGBA', (SIZE, SIZE), OCEAN)
        rel = f'Tiles/{mid}/{key}.tga'
        raw = (self.source / rel).read_bytes()
        digest = sha(raw)
        if self.hashes.setdefault(rel, digest) != digest:
            raise ValueError('Source changed: ' + rel)
        with Image.open(io.BytesIO(raw)) as image:
            image.load()
            if image.size != (SIZE, SIZE) or image.mode != 'RGBA':
                raise ValueError('Unexpected source dimensions/alpha: ' + rel)
            return image.copy()

    def neighborhood(self, mid, x, y, w=1, h=1):
        image = Image.new('RGBA', (w*SIZE + 2*HALO, h*SIZE + 2*HALO), OCEAN)
        for dx in range(-1, w+1):
            for dy in range(-1, h+1):
                px, py = HALO + dx*SIZE, HALO + dy*SIZE
                l, t = max(0, px), max(0, py)
                r, b = min(image.width, px+SIZE), min(image.height, py+SIZE)
                if r > l and b > t:
                    image.paste(self.read(mid, x+dx, y+dy).crop((l-px, t-py, r-px, b-py)), (l,t))
        return image

    def render(self, mid, x, y, w=1, h=1, guards=False):
        result = style(self.neighborhood(mid,x,y,w,h))
        cropped=result.crop((HALO, HALO, HALO+w*SIZE, HALO+h*SIZE))
        if not guards:return cropped
        if w!=1 or h!=1:raise ValueError('Guards require one native cell')
        return cropped,self.guards(result,HALO,HALO)

    @staticmethod
    def guards(result,px,py):
        boxes={
            'left_inside':(px,py,px+4,py+SIZE),
            'left_outside':(px-4,py,px,py+SIZE),
            'right_inside':(px+SIZE-4,py,px+SIZE,py+SIZE),
            'right_outside':(px+SIZE,py,px+SIZE+4,py+SIZE),
            'top_inside':(px,py,px+SIZE,py+4),
            'top_outside':(px,py-4,px+SIZE,py),
            'bottom_inside':(px,py+SIZE-4,px+SIZE,py+SIZE),
            'bottom_outside':(px,py+SIZE,px+SIZE,py+SIZE+4),
        }
        return {name:sha(result.crop(box).tobytes()) for name,box in boxes.items()}

    def render_batch(self,mid,x,y,size=2):
        result=style(self.neighborhood(mid,x,y,size,size))
        cells=[]
        for dx in range(size):
            for dy in range(size):
                key=f'7/{x+dx}/{y+dy}'
                if not self.maps[mid]['tiles'].get(key):continue
                px,py=HALO+dx*SIZE,HALO+dy*SIZE
                cells.append((key,result.crop((px,py,px+SIZE,py+SIZE)),self.guards(result,px,py)))
        return cells


def rgba_preview(image, dark=True):
    bg = Image.new('RGBA', image.size, (24,32,34,255) if dark else (237,237,232,255))
    if not dark:
        draw=ImageDraw.Draw(bg)
        for y in range(0,image.height,32):
            for x in range(0,image.width,32):
                if (x//32+y//32)%2:draw.rectangle((x,y,x+31,y+31),fill=(209,213,213,255))
    return Image.alpha_composite(bg,image)


def preview(builder, output):
    output.mkdir(parents=True,exist_ok=True)
    samples=[('elwynn','local-azeroth',30,49),('stormwind','local-azeroth',29,47),
             ('stranglethorn','local-azeroth',31,54),('mountains','local-azeroth',33,50),
             ('kalimdor','local-kalimdor',36,31),('zephras','local-2991',28,26)]
    for label,mid,x,y in samples:
        src=builder.neighborhood(mid,x,y,2,2).crop((HALO,HALO,HALO+1024,HALO+1024))
        result=builder.render(mid,x,y,2,2)
        sheet=Image.new('RGB',(1536,540),(24,32,34));d=ImageDraw.Draw(sheet)
        d.text((10,8),f'{label}: {mid} 7/{x}/{y}, 2x2 native cells. Source | Style on dark | Style on transparency checker',fill='white')
        for i,im in enumerate([src,rgba_preview(result),rgba_preview(result,False)]):
            sheet.paste(im.convert('RGB').resize((512,512),Image.Resampling.LANCZOS),(i*512,28))
        sheet.save(output/(label+'.png'))
        result.save(output/(label+'-rgba.png'))
        print('Preview '+label,flush=True)


def lua_value(value):
    if isinstance(value,bool):return 'true' if value else 'false'
    if isinstance(value,str):return json.dumps(value)
    if isinstance(value,(int,float)):return str(value)
    if isinstance(value,list):return '{'+','.join(lua_value(x) for x in value)+'}'
    if isinstance(value,dict):return '{'+','.join('['+lua_value(k)+']='+lua_value(v) for k,v in value.items())+'}'
    raise TypeError(type(value))


def generate(builder, output, audit, workers=4, batch_size=2):
    if output.exists():raise FileExistsError('Use fresh staging: '+str(output))
    output.mkdir(parents=True)
    maps=[];total=0;started=time.monotonic();all_guards={}
    for mid in MAPS:
        row=dict(builder.maps[mid]);row['tiles']={};row.update(zoom=7,extension='.tga',textureRoot=f'Interface\\AddOns\\{NAME}\\Tiles\\{REVISION}\\{mid}\\')
        entries=sorted(builder.maps[mid]['tiles'].items(),key=lambda t:tuple(map(int,t[0].split('/'))))
        blocks=sorted({(int(key.split('/')[1])//batch_size*batch_size,int(key.split('/')[2])//batch_size*batch_size)
                       for key,exists in entries if exists})
        row['tiles']={key:False for key,_ in entries}
        def emit(block):
            records=[]
            for key,image,guards in builder.render_batch(mid,*block,batch_size):
                available=image.getchannel('A').getbbox() is not None
                if available:
                    path=output/'Tiles'/REVISION/mid/(key+'.tga');path.parent.mkdir(parents=True,exist_ok=True)
                    image.save(path,format='TGA',compression=None)
                    with Image.open(path) as check:
                        check.load()
                        if check.mode!='RGBA' or check.size!=(512,512) or not np.array_equal(check,image):raise AssertionError(str(path))
                records.append((key,available,guards))
            return records
        all_guards[mid]={}
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for records in pool.map(emit,blocks):
                for key,available,guards in records:
                    row['tiles'][key]=available
                    all_guards[mid][key]=guards
                    total+=1
                    if total%20==0:print(json.dumps({'phase':'generate','done':total,'map':mid,'seconds':round(time.monotonic()-started)}),flush=True)
        maps.append(row)
    clear_hash=sha(bytes(512*4*4));comparisons=0;pairs=0
    for mid,src in builder.maps.items():
        def guard(key,which):
            return all_guards[mid][key][which] if src['tiles'][key] else clear_hash
        for key in src['tiles']:
            _,x,y=map(int,key.split('/'))
            for dx,dy,side,other in ((1,0,'right','left'),(0,1,'bottom','top')):
                neighbor=f'7/{x+dx}/{y+dy}'
                if neighbor not in src['tiles']:continue
                pairs+=1
                for position,opposite in (('outside','inside'),('inside','outside')):
                    # A false cell has a known clear interior, but its unrendered
                    # exterior can contain its neighbor. Compare only strips
                    # actually rendered from a source-true cell's padded context.
                    if position=='outside' and not src['tiles'][key]:continue
                    if opposite=='outside' and not src['tiles'][neighbor]:continue
                    comparisons+=1
                    if guard(key,side+'_'+position)!=guard(neighbor,other+'_'+opposite):
                        raise AssertionError(f'Neighbor context mismatch: {mid}/{key} {side} {position}')
    dump(output/'seams.json',{'status':'passed','neighbor_pairs':pairs,'exact_rgba_strip_comparisons':comparisons,'strip_width_native_pixels':4,'mismatches':0,'hashes':all_guards})
    for relative,expected in builder.hashes.items():
        if sha((builder.source/relative).read_bytes())!=expected:raise AssertionError('Source changed: '+relative)
    registration={'schema':1,'version':VERSION,'native_zoom':7,'tile_size':512,'asset_revision':REVISION,'maps':{m['id']:m for m in maps}}
    (output/'Data.lua').write_text('-- Data only. Runtime integration is intentionally separate.\n'+NAME+'='+lua_value(registration)+'\n',encoding='utf-8')
    toc=f'''## Interface: 16001
## Title: |cff78d66bDandy|r|cffffff00Map|r - Biome Automap Textures
## Category: Dandy Suite
## Group: DandyMap
## Notes: Optional biome automap artwork library. Requires separate DandyMap runtime integration.
## IconTexture: Interface\\Icons\\INV_Misc_Flower_02
## Author: Dandelion-Pugs
## Version: {VERSION}
## X-Website: https://discord.gg/pugs

Data.lua
'''
    (output/(NAME+'.toc')).write_text(toc,encoding='utf-8')
    readme='''# DandyMap Biome Automap Textures

Local asset library for the approved soft biome automap style. This is not a replacement for DandyMapData and does not activate a new style by itself. Runtime integration belongs to the DandyMap chat.

Coverage: the reviewed outdoor Eastern Kingdoms, Kalimdor and Zephras Isle native zoom-7 datasets. Each 512x512 uncompressed 32-bit RGBA TGA covers its original ADT cell without rotation or a coordinate change. False tile entries are explicit transparent cells and must not use ancestor fallback.

Preserve per-pixel colors: apply a neutral vertex tint and separate terrain opacity from runtime markers. Native zoom basis is 7 at every display scale. Keep player, quest, label, destination and provider overlays separate.

Masks are visual classifications of native source artwork, not verified walkability or collision data. Unsupported WMO floors, other datasets and separately composited city interiors are listed in coverage.json. Do not substitute guessed floor relationships.

Credits: Blizzard Entertainment, original client terrain and artwork; wow.export, map export tools; DandyMap, offline texture preparation. Original artwork remains owned by its respective rights holders.

No upload, publication or runtime installation was performed. Live checks include native GPU alpha, alignment while panning/zooming, bridge and road readability, texture filtering and per-view opacity after DandyMap integration.
'''
    (output/'README.md').write_text(readme,encoding='utf-8')
    dump(output/'settings.json',SETTINGS)
    dump(output/'source-hashes.json',builder.hashes)
    if audit:
        import shutil
        for name in ['coverage.json','source-hashes.json']:
            shutil.copyfile(audit/name,output/('coverage.json' if name=='coverage.json' else 'authoritative-source-hashes.json'))
    for name,data in builder.code_bytes.items():
        if (Path(__file__).parent/name).read_bytes()!=data:raise AssertionError('Generator code changed during build: '+name)
    generator_bytes=builder.code_bytes[Path(__file__).name]
    (output/'generator.py').write_bytes(generator_bytes)
    module_hashes={}
    for module in ('biome_materials.py','biome_roads.py'):
        data=builder.code_bytes[module]
        (output/module).write_bytes(data);module_hashes[module]=sha(data)
    files=[{'path':p.relative_to(output).as_posix(),'bytes':p.stat().st_size,'sha256':sha(p.read_bytes())} for p in sorted(output.rglob('*')) if p.is_file()]
    manifest={'schema':1,'name':NAME,'version':VERSION,'interface':16001,'native_zoom':7,'tile_size':512,'asset_revision':REVISION,'maps':maps,'settings':SETTINGS,'generator_sha256':sha(generator_bytes),'module_sha256':module_hashes,'files':files,'provenance':{'source_manifest_sha256':sha(builder.data_bytes),'pillow':Image.__version__,'numpy':np.__version__,'maps':list(MAPS),'execution':{'batch_cells_per_axis':batch_size,'workers':workers}},'integration':'Deferred to DandyMap chat; no runtime changes'}
    dump(output/'manifest.json',manifest)
    print(json.dumps({'phase':'generated','source_tiles':total,'output':str(output)}),flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',type=Path,default=Path(r'C:\Program Files (x86)\World of Warcraft\_classic_beta_\Interface\AddOns\DandyMapData'))
    parser.add_argument('--preview',type=Path)
    parser.add_argument('--generate',type=Path)
    parser.add_argument('--audit',type=Path)
    parser.add_argument('--workers',type=int,choices=(1,2,3,4),default=4)
    parser.add_argument('--batch-size',type=int,choices=(1,2,4),default=2)
    args=parser.parse_args()
    if not args.preview and not args.generate:parser.error('Choose --preview and/or --generate')
    builder=Builder(args.source)
    if args.preview:preview(builder,args.preview)
    if args.generate:generate(builder,args.generate,args.audit,args.workers,args.batch_size)


if __name__=='__main__':main()
