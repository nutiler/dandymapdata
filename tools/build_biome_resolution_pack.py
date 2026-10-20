"""Package the reviewed 128px biome variant without regenerating its artwork.

All source packs and reviewed variants are read only. This produces a fresh
data-only addon, with a new local version and texture revision, never installs
or publishes, and retains the native zoom-7 coordinate basis.
"""
from __future__ import annotations
import argparse, copy, hashlib, json, re, shutil
from pathlib import Path

NAME='DandyMapAutomapBiomes'
VERSION='1.0.0-local.2'
REVISION='biome-v1-128'
ADDONS=Path(r'C:\Program Files (x86)\World of Warcraft\_classic_beta_\Interface\AddOns')

def require(value,message):
    if not value:raise ValueError(message)

def digest(path):
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()

def read(path):return json.loads(path.read_text(encoding='utf-8-sig'))

def write_json(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(value,indent=2,sort_keys=True)+'\n',encoding='utf-8')

def snapshot(root):
    return {p.relative_to(root).as_posix():{'bytes':p.stat().st_size,'mtime_ns':p.stat().st_mtime_ns,'sha256':digest(p)} for p in sorted(root.rglob('*')) if p.is_file()}

def lua_value(v):
    if type(v) is bool:return 'true' if v else 'false'
    if isinstance(v,str):return json.dumps(v)
    if isinstance(v,(int,float)):return str(v)
    if isinstance(v,list):return '{'+','.join(lua_value(x) for x in v)+'}'
    if isinstance(v,dict):return '{'+','.join('['+lua_value(k)+']='+lua_value(value) for k,value in v.items())+'}'
    raise TypeError(type(v))

def build(master:Path, master_zip:Path, comparison:Path, output:Path):
    master=master.resolve(strict=True);master_zip=master_zip.resolve(strict=True);comparison=comparison.resolve(strict=True);output=output.resolve()
    require(master.name==NAME,'Unexpected original pack identity')
    original_root=master.parent.parent if master.parent.name.startswith('staging') else master
    require(not output.exists(),'Preserve earlier builds; choose a fresh output directory')
    for protected in (original_root,comparison,ADDONS):
        require(output!=protected and not output.is_relative_to(protected),'Output must be outside original builds, variants and installed AddOns')
    old=read(master/'manifest.json');variant_root=comparison/'variants/128';variant=read(variant_root/'preview-manifest.json');selection=read(comparison/'selection.json');study=read(comparison/'comparison-report.json')
    require(old['name']==NAME and old['tile_size']==512 and old['native_zoom']==7,'Unexpected original size/basis')
    require(selection['selected_resolution']==128 and variant['texture_size']==128 and variant['native_zoom']==7,'Use only the reviewed selected 128px variant')
    require(digest(master/'manifest.json')==variant['source_manifest_sha256']==study['master_manifest_sha256'],'Reviewed variant/master provenance differs')
    require(digest(master_zip)==study['master_zip_sha256'],'Original ZIP differs from reviewed reference')
    source_maps={m['id']:m for m in old['maps']};variant_maps={m['id']:m for m in variant['maps']}
    require(set(source_maps)==set(variant_maps),'Variant map coverage differs')
    for mid,m in source_maps.items():
        for key in ('id','name','left','top','right','bottom','zoom','tiles'):
            require(m[key]==variant_maps[mid][key],f'Variant geometry/coverage changed: {mid}.{key}')
    old_files={e['path']:e for e in old['files']};selected={e['path']:e for e in variant['files']}
    expected={f'Tiles/{old["asset_revision"]}/{mid}/{key}.tga' for mid,m in source_maps.items() for key,exists in m['tiles'].items() if exists}
    require(set(selected)==expected,'Selected variant files differ from original true tile references')
    original_before=snapshot(original_root);comparison_before=snapshot(comparison)
    output.mkdir(parents=True);write_json(output/'audit/protected-before.json',{'original_root':str(original_root),'original_files':original_before,'comparison_root':str(comparison),'comparison_files':comparison_before})
    stage=output/'staging'/NAME;stage.mkdir(parents=True)
    maps=[];source_records=[]
    for mid,m in source_maps.items():
        row=copy.deepcopy(m);row['textureRoot']=f'Interface\\AddOns\\{NAME}\\Tiles\\{REVISION}\\{mid}\\';maps.append(row)
        for key,exists in m['tiles'].items():
            if not exists:continue
            require(re.fullmatch(r'7/\d+/\d+',key) is not None,'Unsafe tile address')
            old_rel=f'Tiles/{old["asset_revision"]}/{mid}/{key}.tga';entry=selected[old_rel];src=variant_root/old_rel
            require(src.is_file() and not src.is_symlink() and src.stat().st_size==entry['bytes'] and digest(src)==entry['sha256'],'Selected texture differs: '+old_rel)
            require(entry['source_sha256']==old_files[old_rel]['sha256'],'Native texture lineage differs: '+old_rel)
            rel=f'Tiles/{REVISION}/{mid}/{key}.tga';dest=stage/rel;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(src,dest)
            require(digest(dest)==entry['sha256'],'Copied texture differs: '+rel)
            source_records.append({'path':rel,'selected_variant_path':old_rel,'selected_variant_sha256':entry['sha256'],'master_512_sha256':entry['source_sha256']})
    settings=copy.deepcopy(old['settings']);settings['tile_size']=128;settings['source_tile_size']=512
    settings['resolution_reduction']={'method':'Alpha-weighted integer BOX area average; uint64 colors, half-up rounding, zero RGB at alpha zero','factor':4,'neighbor_halo_source_pixels':32,'performed_during_this_build':False,'assembly':'Byte-exact copy of the reviewed selected variant; no recoloring, alpha adjustment or regeneration'}
    write_json(stage/'settings.json',settings)
    shutil.copyfile(master/'settings.json',stage/'original-settings.json')
    shutil.copyfile(master/'coverage.json',stage/'coverage.json')
    shutil.copyfile(variant_root/'preview-manifest.json',stage/'selected-128-source-manifest.json')
    write_json(stage/'source-hashes.json',{'schema':1,'textures':source_records})
    lineage={'schema':1,'original_name':NAME,'original_version':old['version'],'original_tile_size':512,'original_manifest_sha256':digest(master/'manifest.json'),'original_zip_sha256':digest(master_zip),'selected_variant_manifest_sha256':digest(variant_root/'preview-manifest.json'),'selection_sha256':digest(comparison/'selection.json'),'comparison_report_sha256':digest(comparison/'comparison-report.json'),'reduction_tool_sha256':study['tool_sha256'],'upstream_generator_sha256':old['generator_sha256'],'upstream_module_sha256':old['module_sha256'],'approved_reference':old['provenance']['metadata_finalization']['approved_reference'],'approved_settings':old['provenance']['metadata_finalization']['approved_settings'],'native_zoom':7,'output_tile_size':128,'textures_copied_exactly':len(source_records),'explicit_clear_entries_preserved':sum(not v for m in maps for v in m['tiles'].values()),'runtime_integration':False,'installed':False,'uploaded':False}
    write_json(stage/'lineage.json',lineage)
    write_json(stage/'curseforge-relations.json',{'schemaVersion':1,'addon':NAME,'projects':[]})
    registration={'schema':1,'version':VERSION,'native_zoom':7,'tile_size':128,'source_tile_size':512,'asset_revision':REVISION,'maps':{m['id']:m for m in maps}}
    (stage/'Data.lua').write_text('-- Data only. Artwork size is independent of native world-coordinate zoom.\n'+NAME+'='+lua_value(registration)+'\n',encoding='utf-8')
    toc=(master/f'{NAME}.toc').read_text(encoding='utf-8-sig')
    toc,count=re.subn(r'(?m)^## Version:.*$',f'## Version: {VERSION}',toc);require(count==1,'Original TOC version is ambiguous')
    toc,count=re.subn(r'(?m)^## Notes:.*$','## Notes: Optional 128px biome automap artwork library. Requires separate DandyMap runtime integration.',toc);require(count==1,'Original TOC notes are ambiguous')
    (stage/f'{NAME}.toc').write_text(toc,encoding='utf-8')
    (stage/'README.md').write_text(f'''# DandyMap Biome Automap Textures {VERSION}

Selected 128 by 128 RGBA artwork library for Eastern Kingdoms, Kalimdor and
Zephras Isle. All {len(source_records):,} texture files are copied byte for byte
from the reviewed 128px variant. Colors and transparency are unchanged by
packaging. All {lineage['explicit_clear_entries_preserved']} intentionally empty
cells retain false entries and have no physical texture.

The TOC loads only Data.lua and exposes DandyMapAutomapBiomes. It emits no chat,
declares no SavedVariables, and does not activate a new runtime mode. Integration
belongs to the DandyMap chat. The reviewed CurseForge relation list is empty
because this local artwork library has no active runtime integration.

Native zoom remains 7. Each 128px texture covers the exact same original ADT
cell as its 512px master. Map IDs, bounds, floor scope, tile indexes, orientation
and world coordinates are unchanged. Source tile coordinates are
x=32-west/(1600/3), y=32-north/(1600/3), with east/right and south/down. Never
derive native zoom or world span from the artwork's reduced pixel dimensions.

Read each map from DandyMapAutomapBiomes.maps[datasetID]. A true tiles["7/x/y"]
uses textureRoot .. "7/x/y.tga"; false means intentionally transparent and must
not use ancestor fallback. Unsupported maps retain the consuming renderer's
normal fallback. Coverage.json lists the original reviewed outdoor scope and
64 excluded datasets, including WMO floor and separate city limitations.

Use neutral RGB tint and preserve per-pixel alpha. Keep runtime labels, arrows,
destinations, quest information and provider markers in separate layers.
The source-derived style settings and original palette are recorded in
settings.json and original-settings.json. Lineage and source hashes identify
the exact approved master and selected reduction. No image generation runs here.

Existing material limitations remain: some paths and city details are absent,
snow/gray terrain may be over-cut, and Zephras has ambiguous brown shoreline
features and two reviewed source/material boundary steps. These masks are image
classifications, not verified walkability. At default 128 logical pixels per ADT,
the selected art displays at 1:1. Higher zooms magnify it. Native GPU filtering,
alpha, UI scale, zoom/pan alignment and bridge readability remain live checks
after the separate runtime integration. No installation or publication occurred.

Credits: Blizzard Entertainment and respective original terrain/artwork owners;
wow.export map export tools; DandyMap offline texture preparation. Original
sources, existing variants, clean-v2 and accepted releases remain preserved.
''',encoding='utf-8')
    tools=Path(__file__).resolve().parent
    for src,rel in ((Path(__file__),'assembly/build_biome_resolution_pack.py'),(tools/'package_biome_automap.py','assembly/package_biome_automap.py'),(comparison/'compare_biome_resolutions.py','derivation/compare_biome_resolutions.py'),(tools/'preview_biome_pack.py','derivation/preview_biome_pack.py')):
        dest=stage/rel;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(src,dest)
    require(digest(stage/'derivation/compare_biome_resolutions.py')==study['tool_sha256'],'Archived reduction tool differs')
    files=[{'path':p.relative_to(stage).as_posix(),'bytes':p.stat().st_size,'sha256':digest(p)} for p in sorted(stage.rglob('*')) if p.is_file()]
    manifest={'schema':1,'name':NAME,'version':VERSION,'interface':16001,'native_zoom':7,'tile_size':128,'source_tile_size':512,'asset_revision':REVISION,'maps':maps,'settings':settings,'files':files,'assembly_tool_sha256':digest(Path(__file__)),'provenance':{'lineage':lineage},'integration':'Registration data only; DandyMap runtime integration is deferred'}
    write_json(stage/'manifest.json',manifest)
    original_after=snapshot(original_root);comparison_after=snapshot(comparison)
    require(original_before==original_after and comparison_before==comparison_after,'Protected master or reviewed variant changed')
    result={'status':'passed','version':VERSION,'staging':str(stage),'tile_size':128,'source_tile_size':512,'native_zoom':7,'texture_count':len(source_records),'false_tile_count':lineage['explicit_clear_entries_preserved'],'all_selected_texture_bytes_equal':True,'original_512_build_unchanged':True,'reviewed_comparison_unchanged':True,'original_files_hashed':len(original_before),'comparison_files_hashed':len(comparison_before),'lineage':lineage}
    write_json(output/'audit/assembly.json',result);write_json(output/'audit/protected-after.json',{'original_files':original_after,'comparison_files':comparison_after,'all_unchanged':True})
    return result

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--master-pack',required=True,type=Path);p.add_argument('--master-zip',required=True,type=Path);p.add_argument('--comparison',required=True,type=Path);p.add_argument('--output',required=True,type=Path)
    a=p.parse_args();print(json.dumps(build(a.master_pack,a.master_zip,a.comparison,a.output),indent=2))

if __name__=='__main__':main()
