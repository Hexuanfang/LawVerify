[CmdletBinding()]
param(
    [string]$ConfigPath = (Join-Path $PSScriptRoot '.env.local'),
    [string]$Executable,
    [switch]$Wait
)

$ErrorActionPreference = 'Stop'
$packageConfig = $null
if (-not $Executable) {
    $portable = Join-Path $PSScriptRoot '../../tests/LawVerify-Windows-portable'
    $appBuilds = Join-Path $PSScriptRoot '../../.work/app'
    $candidates = @($portable) + @(Get-ChildItem -LiteralPath $appBuilds -Directory -Filter 'tauri-windows-*' -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending | Select-Object -ExpandProperty FullName)
    $package = $candidates | Where-Object { (Test-Path -LiteralPath (Join-Path $_ 'python-backend.txt') -PathType Leaf) -and
        (Test-Path -LiteralPath (Join-Path $_ 'lawverify-desktop.exe') -PathType Leaf) } | Select-Object -First 1
    if (-not $package) { throw '请先构建使用 Python 后端的桌面版，或通过 -Executable 指定新桌面程序。' }
    $Executable = Join-Path $package 'lawverify-desktop.exe'
    $packageConfig = Join-Path $package 'evidence-local.env'
}
$urlKeys = 'LAWVERIFY_ACCOUNT_URL', 'LAWVERIFY_CLOUD_URL'
$keys = $urlKeys + @(
    'LAWVERIFY_CLOUD_TOKEN',
    'LAWVERIFY_EVIDENCE_DIR',
    'LAWVERIFY_EVIDENCE_POLICY_DIR',
    'LAWVERIFY_EVIDENCE_HARNESS_PYTHON',
    'LOCAL_EVIDENCE_RETRIEVAL_PYTHON',
    'DOCUMENT_REVIEW_MODEL_BASE_URL',
    'LAWVERIFY_MCP_PRIMARY',
    'LAWVERIFY_MCP_PROVIDERS',
    'LAWVERIFY_MCP_CALL_BUDGET'
)
$settings = @{}
if ((-not (Test-Path -LiteralPath $ConfigPath -PathType Leaf)) -and
    ($PSBoundParameters.ContainsKey('ConfigPath') -or (Test-Path -LiteralPath $ConfigPath))) {
    throw '桌面配置文件不存在。请从 deploy/desktop/.env.example 创建 .env.local。'
}
foreach ($file in @($packageConfig, $ConfigPath)) {
    if (-not $file -or -not (Test-Path -LiteralPath $file -PathType Leaf)) { continue }
    $lines = [IO.File]::ReadAllLines((Get-Item -LiteralPath $file).FullName, [Text.Encoding]::UTF8)
    $seen = @{}
    $lineNumber = 0
    foreach ($line in $lines) {
        $lineNumber++
        if ($line -match '^\s*(?:#|$)') { continue }
        if ($line -notmatch '^\s*(?<key>[A-Z][A-Z0-9_]*)\s*=\s*(?<value>.*)$') {
            throw "桌面配置第 $lineNumber 行须使用键=值格式。"
        }
        $key = $Matches.key
        $value = $Matches.value.Trim()
        if ($key -cnotin $keys -or $seen.ContainsKey($key)) {
            throw "桌面配置第 $lineNumber 行的配置项不支持或重复。"
        }
        if ($value.StartsWith('"') -or $value.StartsWith("'")) {
            if ($value.Length -lt 2 -or $value[-1] -cne $value[0]) {
                throw "桌面配置第 $lineNumber 行的引号未配对。"
            }
            $value = $value.Substring(1, $value.Length - 2)
        } elseif ($value.EndsWith('"') -or $value.EndsWith("'")) {
            throw "桌面配置第 $lineNumber 行的引号未配对。"
        }
        $seen[$key] = $true
        $settings[$key] = $value.Trim()
    }
}

foreach ($key in $urlKeys) {
    $address = $settings[$key]
    if (-not $address) { $address = [Environment]::GetEnvironmentVariable($key) }
    if (-not $address) { continue }
    $origin = $null
    if (-not [uri]::TryCreate($address, [UriKind]::Absolute, [ref]$origin) -or
        -not $origin.Host -or $origin.UserInfo -or $origin.AbsolutePath -ne '/' -or $origin.Query -or $origin.Fragment) {
        throw "$key 须填写不含路径或查询参数的网关地址。"
    }
    $ip = $null
    $loopback = [Net.IPAddress]::TryParse($origin.DnsSafeHost, [ref]$ip) -and [Net.IPAddress]::IsLoopback($ip)
    if ($origin.Scheme -ne 'https' -and -not ($origin.Scheme -eq 'http' -and $loopback)) {
        throw "$key 须使用 HTTPS 或回环 HTTP 网关地址。"
    }
}

$appFile = Get-Item -LiteralPath $Executable
if ($appFile.PSIsContainer) { throw '可执行程序路径须指向文件。' }
$start = [Diagnostics.ProcessStartInfo]::new($appFile.FullName)
$start.WorkingDirectory = $appFile.DirectoryName
$start.UseShellExecute = $false
foreach ($key in $keys) {
    if ($settings[$key]) { $start.EnvironmentVariables[$key] = $settings[$key] }
}
$process = [Diagnostics.Process]::Start($start)
try {
    if ($Wait) {
        $process.WaitForExit()
        if ($process.ExitCode -ne 0) { throw "LawVerify 退出，代码 $($process.ExitCode)。" }
    }
} finally {
    $process.Dispose()
}
