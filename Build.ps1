param([string]$ReleaseTag, [string]$GameDir)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
if ($GameDir) { $env:WH3_GAME_DIR = $GameDir }
$env:PYTHONUTF8 = '1'
$run = Join-Path $PSScriptRoot ("build\package-" + [guid]::NewGuid().ToString('N'))
$stage = Join-Path $run 'release'
$reference = Join-Path $run 'reference'
try {
$null = New-Item -ItemType Directory -Path $stage -Force
$tagArgs = @()
if ($ReleaseTag) { $tagArgs = @('--tag', $ReleaseTag) }
$source = python tools/release_info.py @tagArgs --reference-dest $reference
if ($LASTEXITCODE -ne 0) { throw 'Source verification failed' }
$info = $source | ConvertFrom-Json

python -m unittest discover -s tests -t .
if ($LASTEXITCODE -ne 0) { throw 'Tests failed' }
python src/build_ingame.py --reference-dir "$reference" --no-workshop --no-previews
if ($LASTEXITCODE -ne 0) { throw 'In-game pack build failed' }
$bundle = Join-Path $run 'zz_wh3_personal_trainer.pack'
Copy-Item -LiteralPath 'output/ingame/zz_wh3_personal_trainer.pack' -Destination $bundle
$versionJson = python -c "import json,sys;sys.path.insert(0,'src');from game_compat import read_manifest;print(json.dumps(read_manifest(sys.argv[1])))" $bundle
if ($LASTEXITCODE -ne 0) { throw 'Cannot read the generated pack manifest' }
$manifest = $versionJson | ConvertFrom-Json
$trainerVersion = $manifest.trainer_version
$gameVersion = $manifest.game_version
if ($trainerVersion -ne $info.version -or $gameVersion -notmatch '^\d+(\.\d+)+$') { throw 'Pack version mismatch' }
$name = "战锤3内置修改器安装器 v$trainerVersion（游戏 $gameVersion）"
python -m PyInstaller --noconfirm --clean --onefile --windowed --name $name --distpath $stage `
    --workpath "$run\work" --specpath $run `
    --exclude-module PIL --exclude-module numpy --exclude-module lupa `
    --add-data "$PSScriptRoot\src\schema.json;." --add-data "$PSScriptRoot\src\SCHEMA-LICENSE.txt;." `
    --add-data "$reference;reference" --add-data "$PSScriptRoot\docs\使用说明.txt;docs" `
    --add-data "$PSScriptRoot\docs\内置修改器说明.txt;docs" --add-data "$PSScriptRoot\src\ingame\*.lua;ingame" `
    --add-data "$PSScriptRoot\src\ingame\list.twui.xml;ingame" `
    --add-data "$bundle;output/ingame" `
    --hidden-import compression.zstd "$PSScriptRoot\src\ingame_installer.py"
if ($LASTEXITCODE -ne 0) { throw 'Packaging failed' }
$exe = Get-Item -LiteralPath (Join-Path $stage "$name.exe")
$report = Join-Path $run 'smoke.json'
$process = Start-Process -FilePath $exe.FullName -ArgumentList '--smoke', ('"' + $report + '"') -WindowStyle Hidden -PassThru
if (-not $process.WaitForExit(180000)) { $process.Kill(); throw 'Frozen EXE test timed out' }
if ($process.ExitCode -ne 0 -or -not (Test-Path -LiteralPath $report)) { throw 'Frozen EXE test failed' }
$smoke = Get-Content -LiteralPath $report -Raw -Encoding UTF8 | ConvertFrom-Json
if ($smoke.error -or $smoke.version -ne $trainerVersion -or $smoke.bundle -ne 'current' -or
    -not $smoke.recovery_verified -or -not $smoke.cache_verified -or -not $smoke.elite_mods_verified) {
    throw "Frozen EXE test failed: $($smoke.error)"
}
$after = python tools/release_info.py @tagArgs
if ($LASTEXITCODE -ne 0 -or $after -ne $source) { throw 'Build inputs changed during packaging' }
$digest = (Get-FileHash -LiteralPath $exe.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
$utf8 = New-Object System.Text.UTF8Encoding($false)
[IO.File]::WriteAllText((Join-Path $stage 'SHA256SUMS.txt'), "$digest  $($exe.Name)" + [Environment]::NewLine, $utf8)
$info | Add-Member -NotePropertyName game_version -NotePropertyValue $gameVersion
$info | Add-Member -NotePropertyName pack_sha256 -NotePropertyValue ((Get-FileHash -LiteralPath $bundle).Hash.ToLowerInvariant())
$info | Add-Member -NotePropertyName exe_sha256 -NotePropertyValue $digest
[IO.File]::WriteAllText((Join-Path $stage 'build-info.json'), ($info | ConvertTo-Json), $utf8)
$releases = Join-Path $PSScriptRoot 'dist\releases'
$null = New-Item -ItemType Directory -Path $releases -Force
$target = Join-Path $releases "v$trainerVersion-game-$gameVersion"
if (Test-Path -LiteralPath $target) { $target += '-' + [guid]::NewGuid().ToString('N').Substring(0,8) }
# Publish the entire verified set together. Existing builds and user backups stay in place.
if (-not ([IO.Path]::GetFullPath($target)).StartsWith(($releases + '\'), [StringComparison]::OrdinalIgnoreCase)) { throw 'Invalid release path' }
if ((Get-Item -LiteralPath $stage).Parent.FullName -ne $run) { throw 'Invalid build stage' }
[IO.Directory]::Move($stage, $target)
python tools/sync_installer.py $target
if ($LASTEXITCODE -ne 0) { throw "Installer sync failed. Verified release retained at $target" }
Write-Host ("已验证 " + (Join-Path $target $exe.Name))
Write-Host "SHA256 $digest"
} finally {
    if (Test-Path -LiteralPath $run) {
        Remove-Item -LiteralPath $run -Recurse -Force -ErrorAction SilentlyContinue
    }
}
