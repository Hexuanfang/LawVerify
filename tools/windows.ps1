param([Parameter(Mandatory)][ValidateSet('online','offline')][string]$Mode)
$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or -not $env:RUNNER_TEMP) {
  throw 'This test requires its own disposable GitHub-hosted VM'
}
New-Item -ItemType Directory -Force evidence | Out-Null
$guid = '{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}'
$clientPaths = @(
  "HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\$guid",
  "HKLM:\SOFTWARE\Microsoft\EdgeUpdate\Clients\$guid",
  "HKCU:\SOFTWARE\Microsoft\EdgeUpdate\Clients\$guid"
)
$runtimeRoots = @(
  (Join-Path ${env:ProgramFiles(x86)} 'Microsoft\EdgeWebView\Application'),
  (Join-Path $env:LOCALAPPDATA 'Microsoft\EdgeWebView\Application'),
  (Join-Path $env:windir 'System32\Microsoft-Edge-WebView')
)
function Read-Runtime {
  $versions = @(
    foreach ($key in $clientPaths) {
      $value = (Get-ItemProperty -LiteralPath $key -Name pv -ErrorAction SilentlyContinue).pv
      if ($value -and $value -ne '0.0.0.0') { $value }
    }
  )
  $binaries = @(
    foreach ($directory in $runtimeRoots) {
      if (Test-Path -LiteralPath $directory) {
        Get-ChildItem -LiteralPath $directory -File -Recurse -Filter msedgewebview2.exe |
          Select-Object -ExpandProperty FullName
      }
    }
  )
  return @{ versions = $versions; binaries = $binaries; present = ($versions.Count + $binaries.Count -gt 0) }
}
function Run-Process($Path, $ProcessArguments, [int]$TimeoutMs) {
  $params = @{ FilePath = $Path; PassThru = $true }
  if ($ProcessArguments) { $params.ArgumentList = $ProcessArguments }
  $process = Start-Process @params
  if (-not $process.WaitForExit($TimeoutMs)) {
    Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
    throw "Timeout from $Path"
  }
  return $process.ExitCode
}
function Can-Connect {
  $PSNativeCommandUseErrorActionPreference = $false
  & curl.exe -s --head --noproxy '*' --connect-timeout 3 --max-time 6 https://github.com/ | Out-Null
  return ($LASTEXITCODE -eq 0)
}

$summary = [ordered]@{ mode = $Mode; system = (Get-CimInstance Win32_OperatingSystem).Caption; build = [Environment]::OSVersion.Version.ToString(); installerSource = 'Tauri NSIS' }
$rule = "LawVerifyProbeOutbound-$([Guid]::NewGuid())"
$firewallProfiles = @()
$testRules = @()
$disabledOutboundRules = @()
try {
  $summary.initial = Read-Runtime
  if ($env:LAWVERIFY_QUARANTINE_TEST -eq '1') {
    $summary.preparation = 'Move the add-on runtime and its exact registrations out of discovery paths in the disposable VM'
    Copy-Item out/windows-sizes.json evidence/windows-sizes.json
    Get-Process -Name msedgewebview2 -ErrorAction SilentlyContinue | Stop-Process -Force
    $tag = [Guid]::NewGuid().ToString('N')
    foreach ($directory in $runtimeRoots[0..1]) {
      if (Test-Path -LiteralPath $directory) {
        Rename-Item -LiteralPath $directory -NewName "Application-LawVerifyProbe-$tag"
      }
    }
    foreach ($client in $clientPaths) {
      foreach ($section in @('Clients', 'ClientState', 'ClientStateMedium')) {
        $path = $client.Replace('\Clients\', ('\' + $section + '\'))
        if (Test-Path -LiteralPath $path) {
          Rename-Item -LiteralPath $path -NewName "$guid-LawVerifyProbe-$tag"
        }
      }
    }
  } elseif ($summary.initial.present) {
    $setup = Get-ChildItem -LiteralPath $runtimeRoots[0] -Recurse -Filter setup.exe -ErrorAction SilentlyContinue |
      Where-Object { $_.Directory.Name -eq 'Installer' -and $_.Directory.Parent.Name -match '^\d+(\.\d+){3}$' } |
      Sort-Object LastWriteTime -Descending | Select-Object -First 1
    # Only use the vendor's signed uninstaller, inside the disposable VM.
    if ($setup) {
      $signature = Get-AuthenticodeSignature -LiteralPath $setup.FullName
      if ($signature.Status -eq 'Valid' -and $signature.SignerCertificate.Subject -match 'Microsoft Corporation') {
        $summary.vendorUninstallCode = Run-Process $setup.FullName '--uninstall --msedgewebview --system-level --force-uninstall --silent' 120000
      }
    }
  }
  $summary.before = Read-Runtime
  $summary.absenceConfirmed = -not $summary.before.present
  $summary.networkBefore = Can-Connect
  if (-not $summary.networkBefore) { throw 'Cannot verify baseline external network connection' }
  if ($Mode -eq 'offline') {
    $firewallProfiles = @(Get-NetFirewallProfile | Select-Object Name, Enabled, DefaultOutboundAction)
    if ($env:LAWVERIFY_KEEP_RUNNER_ONLINE -eq '1') {
      $summary.offlineIsolation = 'Firewall default outbound deny, only runner executables and system DNS allowed'
      $runnerPrograms = @(Get-Process -Name 'Runner.Listener','Runner.Worker' -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty Path -Unique)
      if (-not $runnerPrograms.Count) { throw 'Cannot identify the dedicated GitHub runner processes' }
      $disabledOutboundRules = @(Get-NetFirewallRule -PolicyStore PersistentStore -Direction Outbound -Enabled True -Action Allow |
        Select-Object -ExpandProperty Name)
      foreach ($program in $runnerPrograms) {
        $name = "$rule-$([Guid]::NewGuid())"
        $testRules += $name
        New-NetFirewallRule -Name $name -DisplayName $name -Direction Outbound -Action Allow -Program $program -Profile Any | Out-Null
      }
      foreach ($protocol in @('UDP','TCP')) {
        $name = "$rule-DNS-$protocol"
        $testRules += $name
        New-NetFirewallRule -Name $name -DisplayName $name -Direction Outbound -Action Allow -Program "$env:windir\System32\svchost.exe" -Protocol $protocol -RemotePort 53 -Profile Any | Out-Null
      }
      if ($disabledOutboundRules.Count) { Disable-NetFirewallRule -Name $disabledOutboundRules }
      Set-NetFirewallProfile -Profile Domain,Private,Public -Enabled True -DefaultOutboundAction Block
    } else {
      Set-NetFirewallProfile -Profile Domain,Private,Public -Enabled True
      New-NetFirewallRule -DisplayName $rule -Direction Outbound -Action Block -Profile Any | Out-Null
    }
  }
  $summary.networkDuring = Can-Connect
  if ($summary.networkDuring -ne ($Mode -eq 'online')) { throw 'Network condition did not verify' }
  $summary.immediatelyBefore = Read-Runtime
  $summary.absenceConfirmed = -not $summary.immediatelyBefore.present
  if ($env:LAWVERIFY_QUARANTINE_TEST -eq '1' -and -not $summary.absenceConfirmed) { throw 'Runtime remains present at time of install' }
  $installer = (Resolve-Path "out/windows-$Mode.exe").Path
  $destination = Join-Path $env:RUNNER_TEMP "lawverify-test-$Mode"
  $summary.packageSha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath $installer).Hash.ToLowerInvariant()
  $elapsed = [Diagnostics.Stopwatch]::StartNew()
  $summary.installExitCode = Run-Process $installer "/S /D=$destination" 180000
  $summary.installMs = $elapsed.ElapsedMilliseconds
  $summary.after = Read-Runtime
  if ($summary.installExitCode -ne 0) { throw 'Installer returned a nonzero exit code' }
  $exe = Join-Path $destination 'lawverify-runtime-probe.exe'
  $summary.installedAppSha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath $exe).Hash.ToLowerInvariant()
  $env:LAWVERIFY_WEBVIEW_PROBE_RESULT = Join-Path (Resolve-Path evidence).Path "windows-$Mode-rendered.txt"
  $summary.appExitCode = Run-Process $exe $null 60000
  $summary.rendered = (Test-Path $env:LAWVERIFY_WEBVIEW_PROBE_RESULT) -and $summary.appExitCode -eq 0
  if ($summary.rendered) { $summary.userAgent = Get-Content -Raw $env:LAWVERIFY_WEBVIEW_PROBE_RESULT }
  $summary.networkAfterLaunch = Can-Connect
  $summary.repairConfirmed = $summary.absenceConfirmed -and $summary.after.present -and $summary.rendered -and ($summary.networkAfterLaunch -eq ($Mode -eq 'online'))
} catch {
  $summary.error = $_.Exception.Message
} finally {
  if ($Mode -eq 'offline' -and $firewallProfiles.Count) {
    Get-NetFirewallRule -DisplayName $rule -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    foreach ($profile in $firewallProfiles) {
      Set-NetFirewallProfile -Profile $profile.Name -Enabled $profile.Enabled -DefaultOutboundAction $profile.DefaultOutboundAction
    }
    if ($disabledOutboundRules.Count) { Enable-NetFirewallRule -Name $disabledOutboundRules }
    if ($testRules.Count) { Remove-NetFirewallRule -Name $testRules }
  }
  $summary | ConvertTo-Json -Depth 7 | Tee-Object -FilePath "evidence/windows-$Mode.json"
}
if ($summary.error) { exit 1 }
