[CmdletBinding()]
param(
    [string]$ConfigPath = (Join-Path $PSScriptRoot '.env.local'),
    [string]$Executable = (Join-Path $PSScriptRoot '../../tests/LawVerify-Windows-portable/lawverify-desktop.exe'),
    [switch]$Wait
)

$ErrorActionPreference = 'Stop'
$urlKeys = 'LAWVERIFY_ACCOUNT_URL', 'LAWVERIFY_CLOUD_URL'
$keys = $urlKeys + @(
    'LAWVERIFY_CLOUD_TOKEN',
    'LAWVERIFY_GO_SERVER',
    'LAWVERIFY_PARSER_DIR',
    'LAWVERIFY_PARSER_PYTHON',
    'LAWVERIFY_DOCLING_MODEL_DIR',
    'LAWVERIFY_OCR_MODEL_DIR',
    'LAWVERIFY_E5_MODEL_DIR',
    'LAWVERIFY_MCP_PRIMARY',
    'LAWVERIFY_MCP_CALL_BUDGET'
)
$settings = @{}
$lines = @()
if (Test-Path -LiteralPath $ConfigPath -PathType Leaf) {
    $configFile = Get-Item -LiteralPath $ConfigPath
    $lines = [IO.File]::ReadAllLines($configFile.FullName, [Text.Encoding]::UTF8)
} elseif ($PSBoundParameters.ContainsKey('ConfigPath') -or (Test-Path -LiteralPath $ConfigPath)) {
    throw '桌面配置文件不存在。请从 deploy/desktop/.env.example 创建 .env.local。'
}
$lineNumber = 0
foreach ($line in $lines) {
    $lineNumber++
    if ($line -match '^\s*(?:#|$)') { continue }
    if ($line -notmatch '^\s*(?<key>[A-Z][A-Z0-9_]*)\s*=\s*(?<value>.*)$') {
        throw "桌面配置第 $lineNumber 行须使用键=值格式。"
    }
    $key = $Matches.key
    $value = $Matches.value.Trim()
    if ($key -cnotin $keys -or $settings.ContainsKey($key)) {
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
    $settings[$key] = $value.Trim()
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
