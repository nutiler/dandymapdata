"""Derive coordinate-preserving resolution samples from immutable 512 RGBA art.

These are preview libraries, not installed addons or a replacement release.
Area averaging uses high-precision premultiplied colors, with no recoloring,
alpha threshold, sharpening or material reclassification.
"""
from __future__ import annotations
import argparse, hashlib, json, time
from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw
from preview_biome_pack import PackReader, SAMPLES, hash_file, sha

HALO=32
SIZES=(64,128)
ZOOMS=(32,64,128,256,512)
DARK=(24,32,34,255)

def require(value,message):
    if not value:raise AssertionError(message)

def dump(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(value,indent=2,sort_keys=True)+'\n',encoding='utf-8')

def area_downsample(image:Image.Image,size:tuple[int,int])->Image.Image:
    a=np.asarray(image.convert('RGBA'),dtype=np.uint64)
    h,w=a.shape[:2];ow,oh=size
    require(ow>0 and oh>0 and w%ow==0 and h%oh==0,'Area reduction requires aligned integer factors')
    fx,fy=w//ow,h//oh
    require(fx==fy,'Unequal axis scales would change world alignment')
    alpha=a[...,3].reshape(oh,fy,ow,fx).sum((1,3),dtype=np.uint64)
    weighted=(a[...,:3]*a[...,3,None]).reshape(oh,fy,ow,fx,3).sum((1,3),dtype=np.uint64)
    out=np.zeros((oh,ow,4),dtype=np.uint8)
    out[...,3]=(alpha+fx*fy//2)//(fx*fy)
    divisor=np.maximum(alpha,1)
    out[...,:3]=(weighted+divisor[...,None]//2)//divisor[...,None]
    out[out[...,3]==0,:3]=0
    return Image.fromarray(out)

def linear_clamp(image:Image.Image,size:tuple[int,int])->Image.Image:
    """Explicit four-tap straight-RGBA bilinear sampler at pixel centers."""
    a=np.asarray(image.convert('RGBA'),dtype=np.float32);h,w=a.shape[:2];ow,oh=size
    xx=np.clip((np.arange(ow,dtype=np.float32)+.5)*w/ow-.5,0,w-1)
    yy=np.clip((np.arange(oh,dtype=np.float32)+.5)*h/oh-.5,0,h-1)
    x0=xx.astype(int);y0=yy.astype(int);x1=np.minimum(x0+1,w-1);y1=np.minimum(y0+1,h-1)
    wx=(xx-x0)[None,:,None];wy=(yy-y0)[:,None,None]
    top=a[y0[:,None],x0[None,:]]*(1-wx)+a[y0[:,None],x1[None,:]]*wx
    bottom=a[y1[:,None],x0[None,:]]*(1-wx)+a[y1[:,None],x1[None,:]]*wx
    out=np.uint8(np.floor(np.clip(top*(1-wy)+bottom*wy,0,255)+.5))
    out[out[...,3]==0,:3]=0
    return Image.fromarray(out)

def render_display(image:Image.Image,pixels:int,method='area-linear')->Image.Image:
    if image.width==pixels and image.height==pixels:return image.copy()
    if method=='area-linear' and image.width>=pixels and image.height>=pixels:
        return area_downsample(image,(pixels,pixels))
    require(method in ('area-linear','linear'),'Unknown display sampling model')
    return linear_clamp(image,(pixels,pixels))

def composite(image,checker=False,opacity=1):
    bg=Image.new('RGBA',image.size,DARK if not checker else (237,237,232,255))
    if checker:
        d=ImageDraw.Draw(bg)
        for y in range(0,image.height,16):
            for x in range(0,image.width,16):
                if (x//16+y//16)%2:d.rectangle((x,y,x+15,y+15),fill=(209,213,213,255))
    if opacity!=1:
        image=image.copy();image.putalpha(image.getchannel('A').point(lambda a:round(a*opacity)))
    return Image.alpha_composite(bg,image).convert('RGB')

def snapshot(root):
    return {p.relative_to(root).as_posix():{'bytes':p.stat().st_size,'mtime_ns':p.stat().st_mtime_ns,'sha256':hash_file(p)} for p in sorted(root.rglob('*')) if p.is_file()}

def padded(reader,mid,x,y):
    out=Image.new('RGBA',(512+2*HALO,512+2*HALO))
    for dy in (-1,0,1):
        for dx in (-1,0,1):
            px,py=HALO+dx*512,HALO+dy*512
            l,t=max(px,0),max(py,0);r,b=min(px+512,out.width),min(py+512,out.height)
            if r>l and b>t:out.paste(reader.read(mid,x+dx,y+dy).crop((l-px,t-py,r-px,b-py)),(l,t))
    return out

def guards(image,offset,size):
    p=offset;n=size
    boxes={'left_inside':(p,p,p+p,p+n),'left_outside':(0,p,p,p+n),
           'right_inside':(p+n-p,p,p+n,p+n),'right_outside':(p+n,p,p+n+p,p+n),
           'top_inside':(p,p,p+n,p+p),'top_outside':(p,0,p+n,p),
           'bottom_inside':(p,p+n-p,p+n,p+n),'bottom_outside':(p,p+n,p+n,p+n+p)}
    return {k:sha(image.crop(box).tobytes()) for k,box in boxes.items()}

class VariantReader:
    def __init__(self,root,manifest,size):self.root=root;self.manifest=manifest;self.maps={m['id']:m for m in manifest['maps']};self.size=size
    def read(self,mid,x,y):
        if not self.maps[mid]['tiles'].get(f'7/{x}/{y}'):return Image.new('RGBA',(self.size,self.size))
        with Image.open(self.root/f'Tiles/{self.manifest["asset_revision"]}/{mid}/7/{x}/{y}.tga') as im:
            im.load();require(im.size==(self.size,self.size) and im.mode=='RGBA','Invalid derived tile');return im.copy()

def assemble(reader,mid,x,y,w,h,zoom=None,method='area-linear'):
    n=zoom or reader.size if isinstance(reader,VariantReader) else zoom or 512
    out=Image.new('RGBA',(w*n,h*n))
    for dy in range(h):
        for dx in range(w):
            im=reader.read(mid,x+dx,y+dy)
            if zoom:im=render_display(im,zoom,method)
            out.paste(im,(dx*n,dy*n))
    return out

def comparison(path,title,images,zoom,checker=False,opacity=1,method='area-linear'):
    w,h=images[0].size;gap=12;header=62
    out=Image.new('RGB',(3*w+4*gap,h+header+gap),DARK[:3]);d=ImageDraw.Draw(out)
    d.text((gap,6),title,fill='white')
    d.text((gap,22),f'{zoom} logical pixels per ADT; UI scale 1; parent alpha {opacity:g}; {method}; host simulation',fill='#b9c2c3')
    for i,(label,im) in enumerate(zip(('512 master','64 texture','128 texture'),images)):
        x=gap+i*(w+gap);d.text((x,43),label,fill='white');out.paste(composite(im,checker,opacity),(x,header))
        for sy in range(zoom,h,zoom):d.line((x-4,header+sy,x-1,header+sy),fill='#63cddd')
        for sx in range(zoom,w,zoom):d.line((x+sx,header-4,x+sx,header-1),fill='#63cddd')
    out.save(path)

def feature_metrics(master,reference,candidate,zoom,w,h):
    a=np.asarray(master);rgba=np.asarray(reference);b=np.asarray(candidate)
    color=np.asarray(composite(reference),dtype=np.float32);other=np.asarray(composite(candidate),dtype=np.float32)
    masks={
      'roads':np.all(a==[204,169,117,220],axis=2)|np.all(a==[126,91,58,205],axis=2),
      'buildings':np.all(a==[242,240,225,160],axis=2),
      'shorelines':np.all(a==[65,159,214,145],axis=2),
    }
    result={'display_rgb_mae':float(np.abs(color-other).mean()),'alpha_mae':float(np.abs(rgba[...,3].astype(float)-b[...,3]).mean())}
    factor=512//zoom
    for name,mask in masks.items():
        visible=mask.reshape(h*zoom,factor,w*zoom,factor).sum((1,3))>0
        result[name]={'reference_feature_display_pixels':int(visible.sum()),'display_rgb_mae':float(np.abs(color-other)[visible].mean()) if visible.any() else None}
    return result

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--pack',type=Path,required=True);p.add_argument('--zip',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--protected-root',type=Path)
    args=p.parse_args();pack=args.pack.resolve(strict=True);archive=args.zip.resolve(strict=True);out=args.output.resolve();protected=(args.protected_root or pack).resolve(strict=True)
    require(not out.exists(),'Use a fresh output directory');require(out!=protected and protected not in out.parents,'Comparison output must be outside the protected original build')
    require(out!=pack and pack not in out.parents,'Comparison output must be outside the original pack')
    started=time.monotonic();baseline=snapshot(protected);zip_before=hash_file(archive);code=Path(__file__).read_bytes()
    out.mkdir(parents=True);dump(out/'original-before.json',{'root':str(protected),'zip_sha256':zip_before,'files':baseline})
    reader=PackReader(pack,archive);manifest=reader.manifest;require(manifest['tile_size']==512 and manifest['native_zoom']==7,'Unexpected master basis')
    all_guards={n:{} for n in SIZES};rows={n:[] for n in SIZES};files={n:[] for n in SIZES};processed=0
    try:
        for mid,row in reader.maps.items():
            for n in SIZES:
                copy={k:row[k] for k in ('id','name','left','top','right','bottom','zoom','tiles')};copy.update(textureRoot=f'Tiles/{manifest["asset_revision"]}/{mid}/',extension='.tga');rows[n].append(copy);all_guards[n][mid]={}
            for key,exists in sorted(row['tiles'].items(),key=lambda t:tuple(map(int,t[0].split('/')))):
                if not exists:continue
                _,x,y=map(int,key.split('/'));context=padded(reader,mid,x,y);original=reader.read(mid,x,y)
                for n in SIZES:
                    factor=512//n;pad=HALO//factor;reduced=area_downsample(context,(n+2*pad,n+2*pad));tile=reduced.crop((pad,pad,pad+n,pad+n))
                    require(tile.tobytes()==area_downsample(original,(n,n)).tobytes(),'Padded/crop footprint changed original native cell')
                    rel=f'Tiles/{manifest["asset_revision"]}/{mid}/{key}.tga';path=out/'variants'/str(n)/rel;path.parent.mkdir(parents=True,exist_ok=True);tile.save(path,format='TGA',compression=None)
                    with Image.open(path) as check:check.load();require(check.mode=='RGBA' and check.size==(n,n) and check.tobytes()==tile.tobytes(),'Derived readback failed')
                    files[n].append({'path':rel,'bytes':path.stat().st_size,'sha256':hash_file(path),'source_sha256':reader.files[rel]['sha256']})
                    all_guards[n][mid][key]=guards(reduced,pad,n)
                processed+=1
                if processed%200==0:print(json.dumps({'phase':'derive','tiles':processed,'seconds':round(time.monotonic()-started)}),flush=True)
        seam_reports={};variants={}
        for n in SIZES:
            clear=sha(bytes(n*(HALO//(512//n))*4));pairs=comparisons=0
            for mid,row in reader.maps.items():
                def guard(k,which):return all_guards[n][mid][k][which] if row['tiles'][k] else clear
                for key in row['tiles']:
                    _,x,y=map(int,key.split('/'))
                    for dx,dy,side,other in ((1,0,'right','left'),(0,1,'bottom','top')):
                        neighbor=f'7/{x+dx}/{y+dy}'
                        if neighbor not in row['tiles']:continue
                        pairs+=1
                        for pos,opp in (('outside','inside'),('inside','outside')):
                            if not row['tiles'][key if pos=='outside' else neighbor]:continue
                            require(guard(key,side+'_'+pos)==guard(neighbor,other+'_'+opp),'Resolution context seam');comparisons+=1
            seam_reports[n]={'neighbor_pairs':pairs,'exact_strip_comparisons':comparisons,'mismatches':0,'guard_width_pixels':HALO//(512//n)}
            variant={'schema':1,'preview_only':True,'texture_size':n,'native_zoom':7,'asset_revision':manifest['asset_revision'],'source_manifest_sha256':sha(reader.manifest_raw),'maps':rows[n],'files':files[n],'reduction':'Integer BOX area average, uint64 alpha-weighted colors, half-up rounding; transparent RGB zero','source_halo':HALO,'seams':seam_reports[n]}
            dump(out/'variants'/str(n)/'preview-manifest.json',variant);variants[n]=VariantReader(out/'variants'/str(n),variant,n)
        dump(out/'context-guards.json',{'hashes':all_guards,'seams':seam_reports})
        gallery=out/'previews';gallery.mkdir();sample_reports=[]
        sample_defs=[(s,t,m,x,y,2,2) for s,t,m,x,y in SAMPLES]+[('seam-eastern','Eastern boundary 33/25 to 33/26','local-azeroth',33,25,1,2),('seam-zephras','Zephras boundary 29/26 to 29/27','local-2991',29,26,1,2)]
        for slug,title,mid,x,y,w,h in sample_defs:
            master=assemble(reader,mid,x,y,w,h);metric_rows=[]
            for zoom in ZOOMS:
                images=[assemble(r,mid,x,y,w,h,zoom) for r in (reader,variants[64],variants[128])]
                comparison(gallery/f'{slug}-zoom-{zoom}.png',title,images,zoom)
                if zoom==128:
                    comparison(gallery/f'{slug}-zoom-128-checker.png',title,images,zoom,True)
                    comparison(gallery/f'{slug}-zoom-128-opacity35.png',title,images,zoom,False,.35)
                    strict=[assemble(r,mid,x,y,w,h,zoom,'linear') for r in (reader,variants[64],variants[128])]
                    comparison(gallery/f'{slug}-zoom-128-strict-linear.png',title,strict,zoom,method='linear (four-tap, no mip model)')
                if zoom in (64,128,256):
                    metric_rows.append({'zoom':zoom,'64':feature_metrics(master,images[0],images[1],zoom,w,h),'128':feature_metrics(master,images[0],images[2],zoom,w,h)})
            sample_reports.append({'name':slug,'map_id':mid,'origin':f'7/{x}/{y}','cells':[w,h],'metrics':metric_rows})
            print(json.dumps({'phase':'preview','sample':slug}),flush=True)
        # Eight default-size regions arranged in four rows, each cell left at
        # its actual 128 logical pixel per ADT display size (no sheet scaling).
        cards=[Image.open(gallery/f'{s[0]}-zoom-128.png').convert('RGB') for s in sample_defs[:8]]
        cw,ch=cards[0].size;sheet=Image.new('RGB',(cw*2,ch*4),DARK[:3])
        for i,card in enumerate(cards):sheet.paste(card,((i%2)*cw,(i//2)*ch))
        sheet.save(out/'default-128-comparison.png')
        # Native-size raw RGBA assets and the current pack are retained separately.
        for n in SIZES:
            for slug,title,mid,x,y,w,h in sample_defs:
                assemble(variants[n],mid,x,y,w,h).save(gallery/f'{slug}-asset-{n}-rgba.png')
        for rel,record in reader.records.items():require(hash_file(pack/rel)==record['sha256'],'Master texture changed')
        after=snapshot(protected);require(baseline==after and hash_file(archive)==zip_before,'Original protected build changed')
        require(Path(__file__).read_bytes()==code,'Comparison code changed during run');(out/'compare_biome_resolutions.py').write_bytes(code)
        report={'schema':1,'status':'passed','master_manifest_sha256':sha(reader.manifest_raw),'master_zip_sha256':zip_before,'original_build_unchanged':True,'original_files_hashed':len(baseline),'derived_from':'Actual approved ZIP entries, verified against staging','source_textures':processed,'source_false_keys':sum(not v for r in reader.maps.values() for v in r['tiles'].values()),'native_zoom':7,'sizes':list(SIZES),'seams':seam_reports,'sampler':'Area minification with explicit bilinear CLAMP enlargement. Strict four-tap no-mip alternatives included. Host simulations, not native GPU parity. UI effective scale assumed1.','display_zooms':list(ZOOMS),'default_display_zoom':128,'output_bytes':{n:sum(f['bytes'] for f in files[n]) for n in SIZES},'samples':sample_reports,'tool_sha256':sha(code),'pillow':Image.__version__,'numpy':np.__version__,'elapsed_seconds':round(time.monotonic()-started)}
        dump(out/'comparison-report.json',report);dump(out/'original-after.json',{'root':str(protected),'zip_sha256':zip_before,'files':after,'all_unchanged':True})
        print(json.dumps({k:v for k,v in report.items() if k not in ('samples',)},indent=2),flush=True)
    finally:reader.close()

if __name__=='__main__':main()
