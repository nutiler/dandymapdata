param(
    [Parameter(Mandatory=$true)][string]$OutputDirectory,
    [Parameter(Mandatory=$true)][string]$ApprovedReference,
    [Parameter(Mandatory=$true)][string]$ApprovedSettings,
    [string]$Source='C:/Program Files (x86)/World of Warcraft/_classic_beta_/Interface/AddOns/DandyMapData',
    [string]$Python
)
$ErrorActionPreference='Stop'
$biomeWorkspace=Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
$biomeOutput=[System.IO.Path]::GetFullPath($OutputDirectory)
$biomeSource=(Resolve-Path -LiteralPath $Source).Path
$biomeApprovedReference=(Resolve-Path -LiteralPath $ApprovedReference).Path
$biomeApprovedSettings=(Resolve-Path -LiteralPath $ApprovedSettings).Path
$biomeAddonsRoot=Split-Path $biomeSource -Parent
if($biomeOutput.StartsWith($biomeAddonsRoot+[System.IO.Path]::DirectorySeparatorChar,[System.StringComparison]::OrdinalIgnoreCase)){throw 'Build output must not be inside installed AddOns.'}
if($biomeOutput.StartsWith($biomeSource+[System.IO.Path]::DirectorySeparatorChar,[System.StringComparison]::OrdinalIgnoreCase) -or $biomeOutput -eq $biomeSource){throw 'Output must be outside the read-only source pack.'}
if(Test-Path -LiteralPath $biomeOutput){throw 'Preserve existing builds. Supply a new output directory.'}
New-Item -ItemType Directory -Path $biomeOutput | Out-Null
$biomeTemporary=Join-Path $biomeOutput 'test-temp'
New-Item -ItemType Directory -Path $biomeTemporary | Out-Null
$biomePreviousTmp=$env:TMP
$biomePreviousTemp=$env:TEMP
$env:TMP=$biomeTemporary
$env:TEMP=$biomeTemporary
$env:PYTHONDONTWRITEBYTECODE='1'
$env:PYTHONUTF8='1'
$env:PYTHONPATH=Join-Path $biomeWorkspace 'Runtime/Python/python-packages'
if(-not $Python){$Python=Join-Path $env:USERPROFILE '.cache/codex-runtimes/codex-primary-runtime/dependencies/python/python.exe'}
$biomeAudit=Join-Path $biomeOutput 'audit'
New-Item -ItemType Directory -Path $biomeAudit | Out-Null
function Invoke-BiomeStep([string]$Name,[string[]]$Arguments){
    & $Python @Arguments 2>&1 | Tee-Object -FilePath (Join-Path $biomeOutput ($Name+'.log'))
    if($LASTEXITCODE -ne 0){throw ('Failed: '+$Name)}
}
Push-Location $biomeWorkspace
try {
    Invoke-BiomeStep 'source-audit' @('DandyMapData/tools/audit_biome_sources.py','--source',$biomeSource,'--output',(Join-Path $biomeAudit 'source'))
    Invoke-BiomeStep 'protected-before' @('DandyMapData/tools/snapshot_biome_protected.py','--output',(Join-Path $biomeAudit 'protected-before.json'))
    Invoke-BiomeStep 'material-tests' @('DandyMapData/tests/test_biome_generator.py')
    Invoke-BiomeStep 'geometry-tests' @('DandyMapData/tests/test_biome_geometry.py')
    Invoke-BiomeStep 'packaging-tests' @('DandyMapData/tests/test_biome_packaging.py')
    Invoke-BiomeStep 'metadata-tests' @('DandyMapData/tests/test_biome_metadata.py')
    Invoke-BiomeStep 'preview-tests' @('DandyMapData/tests/test_biome_previews.py')
    Invoke-BiomeStep 'outline-tests' @('DandyMap/tests/test_automap_outlines.py')
    Invoke-BiomeStep 'map-suite' @('DandyMap/tools/test.py')
    $biomeStaging=Join-Path $biomeOutput 'staging/DandyMapAutomapBiomes'
    Invoke-BiomeStep 'generation' @('DandyMapData/tools/generate_biome_automap.py','--source',$biomeSource,'--audit',(Join-Path $biomeAudit 'source'),'--generate',$biomeStaging)
    Invoke-BiomeStep 'metadata' @('DandyMapData/tools/finalize_biome_metadata.py','--pack',$biomeStaging,'--approved-reference',$biomeApprovedReference,'--approved-settings',$biomeApprovedSettings,'--report',(Join-Path $biomeAudit 'metadata-finalization.json'))
    Invoke-BiomeStep 'geometry' @('DandyMapData/tools/validate_biome_geometry.py','--source',$biomeSource,'--pack',$biomeStaging,'--output',(Join-Path $biomeOutput 'geometry.json'))
    $biomeRelease=Join-Path $biomeOutput 'release'
    Invoke-BiomeStep 'packaging' @('DandyMapData/tools/package_biome_automap.py','--pack',$biomeStaging,'--output',$biomeRelease)
    $biomeArchives=@(Get-ChildItem -LiteralPath $biomeRelease -Filter '*.zip' -File)
    if($biomeArchives.Count -ne 1){throw 'Expected exactly one new texture archive.'}
    Invoke-BiomeStep 'previews' @('DandyMapData/tools/preview_biome_pack.py','--source',$biomeSource,'--pack',$biomeStaging,'--zip',$biomeArchives[0].FullName,'--output',(Join-Path $biomeOutput 'packaged-previews'))
    Invoke-BiomeStep 'protected-after' @('DandyMapData/tools/snapshot_biome_protected.py','--output',(Join-Path $biomeAudit 'protected-after.json'),'--compare',(Join-Path $biomeAudit 'protected-before.json'))
} finally { Pop-Location; $env:TMP=$biomePreviousTmp; $env:TEMP=$biomePreviousTemp }
