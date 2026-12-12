param([string]$RuntimeSource)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$work = Join-Path $repo '.work/app'
$output = Join-Path $work ('tauri-windows-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff') + '-' + $PID)
$targets = Join-Path $work 'tauri-target'
$env:CARGO_TARGET_DIR = $targets

if ($RuntimeSource) {
    $runtime = (Resolve-Path -LiteralPath $RuntimeSource).Path
    foreach ($relative in @('python/python.exe', 'models/docling', 'models/ocr', 'models/e5')) {
        if (-not (Test-Path -LiteralPath (Join-Path $runtime $relative))) {
            throw "Missing desktop runtime resource: $relative"
        }
    }
}

New-Item -ItemType Directory -Path $output | Out-Null
Push-Location -LiteralPath (Join-Path $repo 'server')
try {
    go build -o (Join-Path $output 'lawverify-server.exe') ./cmd/lawverify-server
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally { Pop-Location }

Push-Location -LiteralPath (Join-Path $repo 'app')
try {
    npx.cmd --yes --package '@tauri-apps/cli@2.13.0' tauri build --no-bundle -- --locked
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally { Pop-Location }

Copy-Item -LiteralPath (Join-Path $targets 'release/lawverify-desktop.exe') -Destination $output
$parser = New-Item -ItemType Directory -Path (Join-Path $output 'parser')
$worker = New-Item -ItemType Directory -Path (Join-Path $parser.FullName 'worker')
Get-ChildItem -LiteralPath (Join-Path $repo 'parser/worker') -File | Where-Object { $_.Extension -eq '.py' -or $_.Name -eq 'LICENSE.docling' } | Copy-Item -Destination $worker.FullName
if ($RuntimeSource) {
    $destination = New-Item -ItemType Directory -Path (Join-Path $output 'runtime')
    foreach ($name in @('python', 'models', 'verification')) {
        $resource = Join-Path $runtime $name
        if (Test-Path -LiteralPath $resource -PathType Container) {
            Copy-Item -LiteralPath $resource -Destination $destination.FullName -Recurse
        }
    }
}
Write-Output $output
