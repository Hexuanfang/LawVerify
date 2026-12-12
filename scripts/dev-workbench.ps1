param([switch]$Desktop)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
if ($Desktop) {
    $binary = Join-Path $repo '.work/bin/lawverify-server.exe'
    New-Item -ItemType Directory -Path (Split-Path -Parent $binary) -Force | Out-Null
    Push-Location -LiteralPath (Join-Path $repo 'server')
    try {
        go build -o $binary ./cmd/lawverify-server
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    } finally { Pop-Location }
}

Push-Location -LiteralPath (Join-Path $repo 'app')
try {
    if ($Desktop) { npx.cmd --yes --package '@tauri-apps/cli@2.13.0' tauri dev }
    else { npm.cmd run dev }
    exit $LASTEXITCODE
} finally { Pop-Location }
