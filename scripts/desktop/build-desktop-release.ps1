param([string]$EvidenceSource, [switch]$Thin)

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../..')).Path
$work = Join-Path $repo '.work/app'
$output = Join-Path $work ('tauri-windows-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff') + '-' + $PID)
$targets = Join-Path $work 'tauri-target'
$env:CARGO_TARGET_DIR = $targets
$app = Join-Path $repo 'app'
if ($Thin -and -not $EvidenceSource) { throw '-Thin requires -EvidenceSource' }

if ($EvidenceSource) {
    $runtime = (Resolve-Path -LiteralPath $EvidenceSource).Path
    if (-not (Test-Path -LiteralPath (Join-Path $runtime 'harness/runtime/python.exe') -PathType Leaf)) {
        throw 'Missing evidence runtime resource: harness/runtime/python.exe'
    }
    foreach ($relative in @('desktop_backend/__main__.py', 'document_review/desktop.py', 'harness/config.example.toml', 'parsing/docling-cpu/runtime/python.exe',
        'parsing/docling-cpu/docling/datamodel/document.py',
        'parsing/docling-cpu/docling/datamodel/base_models.py',
        'parsing/docling-cpu/runtime/Lib/site-packages/pptx/__init__.py',
        'parsing/docling-cpu/runtime/Lib/site-packages/xlsxwriter/__init__.py',
        'parsing/docling-cpu/runtime/Lib/site-packages/odfdo/__init__.py')) {
        if (-not (Test-Path -LiteralPath (Join-Path $app $relative) -PathType Leaf)) {
            throw "Missing evidence runtime resource: $relative"
        }
    }
}

New-Item -ItemType Directory -Path $output | Out-Null

& npm --prefix (Join-Path $app 'law-view') run build
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Push-Location -LiteralPath (Join-Path $repo 'app/src-tauri')
try {
    cargo build --release --locked --features tauri/custom-protocol
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally { Pop-Location }

Copy-Item -LiteralPath (Join-Path $targets 'release/lawverify-desktop.exe') -Destination $output
if ($EvidenceSource) {
    $destination = New-Item -ItemType Directory -Path (Join-Path $output 'local-evidence-cpu')
    & (Join-Path $app 'parsing/docling-cpu/runtime/python.exe') -I -B (Join-Path $PSScriptRoot 'compile-python-release.py') `
        $app $destination.FullName --harness-python (Join-Path $runtime 'harness/runtime/python.exe')
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    Copy-Item -LiteralPath (Join-Path $app 'review-upgrade.json') -Destination $destination.FullName
    New-Item -ItemType Directory -Path (Join-Path $destination.FullName 'parsing/docling-cpu') | Out-Null
    $resources = @('parsing/docling-cpu/LICENSE')
    & (Join-Path $app 'parsing/docling-cpu/runtime/python.exe') -I -B (Join-Path $PSScriptRoot 'stage-python-runtime.py') `
        (Join-Path $app 'parsing/docling-cpu/runtime') (Join-Path $destination.FullName 'parsing/docling-cpu/runtime') `
        --docling-source (Join-Path $app 'parsing/docling-cpu/docling') --precompile-parsing
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    if ($Thin) {
        & (Join-Path $app 'parsing/docling-cpu/runtime/python.exe') -I -B (Join-Path $PSScriptRoot 'stage-model-assets.py') $app (Join-Path $repo 'deploy/models') (Join-Path $destination.FullName 'desktop_backend/model-assets.json')
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    } else {
        $resources += @('retrieval/models')
    }
    foreach ($entry in $resources) {
        $parent = Split-Path -Parent (Join-Path $destination.FullName $entry)
        Copy-Item -LiteralPath (Join-Path $app $entry) -Destination $parent -Recurse
    }
    Copy-Item -LiteralPath (Join-Path $runtime 'harness/runtime') -Destination (Join-Path $destination.FullName 'harness') -Recurse
} else {
    Set-Content -LiteralPath (Join-Path $output 'evidence-local.env') -Value "LAWVERIFY_EVIDENCE_DIR=$app" -Encoding utf8
}
Set-Content -LiteralPath (Join-Path $output 'python-backend.txt') -Value 'local-evidence-cpu/desktop_backend' -Encoding ascii
Write-Output $output
