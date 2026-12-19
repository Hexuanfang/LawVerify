$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../..')).Path
$env:CARGO_TARGET_DIR = Join-Path $repo '.work/app/tauri-target'
& npm --prefix (Join-Path $repo 'app/law-view') run build
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Push-Location -LiteralPath (Join-Path $repo 'app/src-tauri')
try {
    cargo run --locked
    exit $LASTEXITCODE
} finally { Pop-Location }
