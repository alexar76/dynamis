# DYNAMIS provider agent: install for this Windows user, no administrator rights.
#   Download and inspect the script: https://dynamis.modelmarket.dev/share#windows
# 1. Finds the GPU and its memory.
# 2. Offers to install Ollama with a 16K default context (winget, or the signed installer from ollama.com).
# 3. Offers models that fit this GPU and downloads the ones you pick.
# 4. Downloads the agent and verifies the signed SHA-256 manifest.
# 5. Shows the public identity for relay approval and starts the agent at logon through a
#    scheduled task of this user. The agent opens no port to the network: it keeps one outbound HTTPS connection.
# 6. Offers to open the panel: the agent's web panel on 127.0.0.1 (this computer only, with its token).
# Unattended: set DYNAMIS_YES=1 to take every default; DYNAMIS_MODELS='qwen2.5:7b,nomic-embed-text' to choose models;

# Running this installer again updates the existing agent. Use -FullInstall to rerun engine setup.
# Stop or remove the startup task without deleting the provider identity: see the provider guide.
#
# Isolated provider (administrator PowerShell): -Isolated (or DYNAMIS_ISOLATED=1 with irm | iex) installs one Windows
# service, "DynamisProvider", under its virtual account NT SERVICE\DynamisProvider: a write-restricted service SID,
# minimal privileges, one firewall rule for that service blocking private networks, its own Ollama (pinned release,
# checksum and Authenticode signer checked) on 127.0.0.1:11435 and its own folder C:\ProgramData\Dynamis. Your own
# Ollama, LM Studio, WSL and Docker are not touched. -Wsl instead uses a WSL2 distro of its own (opt-in).
# -UninstallIsolated removes it all and keeps only the provider key (-Purge removes that too).
# See dynamis/docs/isolated-provider.md.
#   & ([scriptblock]::Create((irm https://dynamis.modelmarket.dev/install.ps1))) -Isolated
[CmdletBinding(DefaultParameterSetName = 'Update')]
param(
  [Parameter(ParameterSetName = 'Update')][switch]$UpdateOnly,
  [Parameter(ParameterSetName = 'Full')][switch]$FullInstall,
  [Parameter(ParameterSetName = 'Isolated')][switch]$Isolated,
  [Parameter(ParameterSetName = 'Isolated')][switch]$Wsl,
  [Parameter(ParameterSetName = 'Isolated')][switch]$BlockLanForAllWsl,
  [Parameter(ParameterSetName = 'Isolated')][switch]$RelaxedSandbox,
  [Parameter(ParameterSetName = 'UninstallIsolated')][switch]$UninstallIsolated,
  [Parameter(ParameterSetName = 'UninstallIsolated')][switch]$Purge,
  [string]$WarmModel = ''
)

$ErrorActionPreference = 'Stop'
# Invoke-Expression can bind parameters in the caller's scope, including an empty WarmModel.
if ($WarmModel -and ($WarmModel.Length -gt 128 -or
    $WarmModel -notmatch '\A[a-zA-Z0-9][a-zA-Z0-9._/-]*(?::[a-zA-Z0-9._-]+)?\z')) {
  throw 'DYNAMIS: -WarmModel must be an installed Ollama model name or off.'
}
# Windows PowerShell 5.1 redraws its progress bar per chunk and downloads many times slower with it on.
$ProgressPreference = 'SilentlyContinue'
$Base = if ($env:DYNAMIS_BASE) { $env:DYNAMIS_BASE } else { 'https://dynamis.modelmarket.dev' }
$origin = $null
if (-not [Uri]::TryCreate($Base, [UriKind]::Absolute, [ref]$origin) -or
    $origin.Scheme -ne 'https' -or $origin.UserInfo -or $origin.Query -or
    $origin.Fragment -or $origin.AbsolutePath -ne '/') { throw 'DYNAMIS: use an HTTPS relay origin' }
$Base = $origin.GetLeftPart([UriPartial]::Authority)
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$Unattended = ($env:DYNAMIS_YES -eq '1') -or -not [Environment]::UserInteractive

function Ask([string]$question, [string]$default) {
  if ($Unattended) { return $default }
  $answer = Read-Host "$question [$default]"
  if ([string]::IsNullOrWhiteSpace($answer)) { return $default }
  return $answer.Trim()
}

# The release key: SHA256SUMS.sig is checked against it before any download from the manifest is trusted.
$ReleaseKeyXml = '<RSAKeyValue><Modulus>2FYcIqhzysi3gNYWhdsK8zAbRbnWULOxCOIuT84EwwcKZzxGBWsgpCg8VJ8kg8sw/BH71RkFhtnVr4Y0rWn37Qk250OzLd01XElddPwtsEhU4w42QBtnu2dafUMYH4WuV67yIk8CMKAlp2ApuVc3MWyLA74V28UZN5K2iNb6KH3ReDYnYfbzbgnjXVBxvkjfatuWXNimd4+SkaY/WPuJ+mSzGqL1qU7FRnbfHusHQkZgsyz0MkWHcpq5X1HU5JTLZpdnXTmz7TJMqhB5dGGie+YMI+TH4LwrQl+rBXnuOgMAajuZyEOLodHYQfEkwzFHJKBuVlncH3Wy0Lu/VB09WE3qrCyJMhF0S3D1X7c7WSJHYwlJmAJmxI0KGw1nZvCZ3jPU2zC+ukmgnjLwdF7rkQ9SUWAFTaNk/MR0cMisBrpUxLfJoP4WLJKZhmS7mVxuc8NF5sAclLL5MYNbEUKrESNZbMYtmz1e6xdcqOYg9h0itoGyjCwBwtXxCwQfazZL</Modulus><Exponent>AQAB</Exponent></RSAKeyValue>'
$name = 'dynamis-agent-windows-amd64.exe'
$dir = Join-Path $env:LOCALAPPDATA 'Dynamis'
New-Item -ItemType Directory -Force -Path $dir | Out-Null
$exe = Join-Path $dir 'dynamis-agent.exe'

function Test-WarmModelChange {
  if (-not $WarmModel) { return $false }
  $dataDir = if ($env:DYNAMIS_HOME) { $env:DYNAMIS_HOME } else { Join-Path $env:USERPROFILE '.dynamis' }
  $path = Join-Path $dataDir 'config.json'
  $current = if (Test-Path -LiteralPath $path -PathType Leaf) {
    (Get-Content -LiteralPath $path -Raw | ConvertFrom-Json).ollamaWarmModel
  } else { '' }
  $requested = if ($WarmModel -ceq 'off') { '' } else { $WarmModel }
  return ([string]$current -cne $requested)
}

function Set-AgentWarmModel {
  $process = Start-Process $exe -ArgumentList @('-set', '-warm-model', $WarmModel) -Wait -PassThru
  if ($process.ExitCode -ne 0) { throw 'DYNAMIS: could not configure Ollama preload' }
}

function Install-Agent([switch]$RestartExisting) {
  $task = Get-ScheduledTask -TaskName 'Dynamis Agent' -ErrorAction SilentlyContinue
  if ($RestartExisting -and (-not $task -or -not (Test-Path -LiteralPath $exe -PathType Leaf))) {
    throw 'DYNAMIS: no existing installation. Run the installer without -UpdateOnly.'
  }
  $tmp = Join-Path $env:TEMP ('dynamis-' + [guid]::NewGuid().ToString('N'))
  New-Item -ItemType Directory -Path $tmp | Out-Null
  try {
    $manifest = Join-Path $tmp 'SHA256SUMS'
    $signature = Join-Path $tmp 'SHA256SUMS.sig'
    Invoke-WebRequest "$Base/download/SHA256SUMS" -OutFile $manifest -UseBasicParsing
    Invoke-WebRequest "$Base/download/SHA256SUMS.sig" -OutFile $signature -UseBasicParsing
    $csp = New-Object System.Security.Cryptography.CspParameters -ArgumentList 24
    $rsa = New-Object System.Security.Cryptography.RSACryptoServiceProvider -ArgumentList $csp
    try {
      $rsa.FromXmlString($ReleaseKeyXml)
      if (-not $rsa.VerifyData([IO.File]::ReadAllBytes($manifest), 'SHA256', [IO.File]::ReadAllBytes($signature))) {
        throw 'DYNAMIS: invalid release signature'
      }
    } finally { $rsa.Dispose() }
    $sums = [IO.File]::ReadAllText($manifest)
    $want = ($sums -split "`n" | Where-Object { $_ -match "\s$([regex]::Escape($name))\s*$" } | ForEach-Object { ($_ -split '\s+')[0] }) | Select-Object -First 1
    if ($want -notmatch '^[0-9a-f]{64}$') { throw 'DYNAMIS: no agent checksum in the signed manifest' }
    $warmChange = Test-WarmModelChange
    if ($RestartExisting -and (Get-FileHash -LiteralPath $exe -Algorithm SHA256).Hash -eq $want) {
      $wasRunning = $task.State -in @('Running', 'Queued')
      if ($warmChange) {
        if ($wasRunning) { Stop-ScheduledTask -InputObject $task }
        try { Set-AgentWarmModel } catch {
          if ($wasRunning) { Start-ScheduledTask -InputObject $task -ErrorAction SilentlyContinue }
          throw
        }
      }
      if ($task.State -eq 'Ready' -or ($warmChange -and $wasRunning)) {
        Start-ScheduledTask -InputObject $task
      }
      Write-Host 'DYNAMIS: the installed agent is already up to date.'
      return
    }

    Write-Host 'DYNAMIS: downloading the agent'
    $download = Join-Path $tmp $name
    Invoke-WebRequest "$Base/download/$name" -OutFile $download -UseBasicParsing
    if ((Get-FileHash -LiteralPath $download -Algorithm SHA256).Hash -ne $want) {
      throw 'DYNAMIS: checksum mismatch, not installing'
    }
    # Copy the verified file to the destination volume before stopping the current agent.
    $candidate = Join-Path $dir ('.agent-' + [guid]::NewGuid().ToString('N') + '.exe')
    $backup = $candidate + '.previous'
    try {
      Copy-Item -LiteralPath $download $candidate
      if ($task -and $task.State -in @('Running', 'Queued')) {
        Stop-ScheduledTask -InputObject $task
      }
      Get-Process dynamis-agent -ErrorAction SilentlyContinue |
        Where-Object { $_.Path -eq $exe } |
        Stop-Process -Force
      if (Test-Path -LiteralPath $exe) {
        [IO.File]::Replace($candidate, $exe, $backup)
      } else {
        [IO.File]::Move($candidate, $exe)
      }
      if ($warmChange) { Set-AgentWarmModel }
      if ($RestartExisting -and $task.State -ne 'Disabled') {
        Start-ScheduledTask -InputObject $task
      }
      Remove-Item -LiteralPath $backup -Force -ErrorAction SilentlyContinue
    } catch {
      if (Test-Path -LiteralPath $backup) {
        [IO.File]::Replace($backup, $exe, $candidate + '.failed')
        Remove-Item -LiteralPath ($candidate + '.failed') -Force -ErrorAction SilentlyContinue
      }
      if ($task -and $task.State -eq 'Running') {
        Start-ScheduledTask -InputObject $task -ErrorAction SilentlyContinue
      }
      throw
    } finally {
      Remove-Item -LiteralPath $candidate -Force -ErrorAction SilentlyContinue
    }
  } finally {
    Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
  }
  if ($RestartExisting) {
    Write-Host 'DYNAMIS: agent updated. Existing models and provider settings are preserved.'
  }
}

# --- Isolated provider: a WSL2 distro of its own. The default install below is untouched.
$IsoDistro = 'dynamis'
$IsoTask = 'Dynamis Isolated Provider'
$IsoRule = 'DYNAMIS-WSL-NoLAN'
# Ubuntu 24.04 WSL image of 2024-04-23. The SHA256SUMS that names it carries a good signature from Ubuntu's image key
# D2EB44626FDDC30B513D5BB71A5D6C4C7DB87C81 (checked 2026-12-12); packages are updated inside after import.
$IsoRootfsUrl = 'https://cloud-images.ubuntu.com/wsl/releases/24.04/20240423/ubuntu-noble-wsl-amd64-24.04lts.rootfs.tar.gz'
$IsoRootfsSha256 = '2A790896740B14D637DBDC583CCE1BA081AC53B9E9CDB46DC09A2F73ABBD9934'
# The WSL VM's creator id for Hyper-V firewall rules (Windows 11 22H2 and later).
$WslVmCreator = '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}'
if ($env:DYNAMIS_ISOLATED -eq '1') { $Isolated = $true }

function Invoke-Wsl([string[]]$arguments, [string]$stdin = $null) {
  if ($null -ne $stdin) {
    # PowerShell sends lines with CRLF: the distro side strips the CR. Windows PowerShell 5.1 would send ASCII.
    $OutputEncoding = New-Object System.Text.UTF8Encoding -ArgumentList $false
    $stdin | & wsl.exe @arguments
  } else {
    & wsl.exe @arguments
  }
  if ($LASTEXITCODE -ne 0) { throw "DYNAMIS: wsl.exe $($arguments -join ' ') failed ($LASTEXITCODE)" }
}

function Test-IsoDistro {
  # Windows PowerShell 5.1 turns a native program's stderr into errors that 'Stop' would throw on.
  $ErrorActionPreference = 'Continue'
  # wsl.exe -l -q prints UTF-16: drop the NULs before comparing.
  $names = (& wsl.exe -l -q 2>$null) -replace "`0", '' | ForEach-Object { $_.Trim() }
  return [bool]($names -contains $IsoDistro)
}

function Get-SignedInstaller([string]$tmp) {
  $manifest = Join-Path $tmp 'SHA256SUMS'
  $signature = Join-Path $tmp 'SHA256SUMS.sig'
  Invoke-WebRequest "$Base/download/SHA256SUMS" -OutFile $manifest -UseBasicParsing
  Invoke-WebRequest "$Base/download/SHA256SUMS.sig" -OutFile $signature -UseBasicParsing
  $csp = New-Object System.Security.Cryptography.CspParameters -ArgumentList 24
  $rsa = New-Object System.Security.Cryptography.RSACryptoServiceProvider -ArgumentList $csp
  try {
    $rsa.FromXmlString($ReleaseKeyXml)
    if (-not $rsa.VerifyData([IO.File]::ReadAllBytes($manifest), 'SHA256', [IO.File]::ReadAllBytes($signature))) {
      throw 'DYNAMIS: invalid release signature'
    }
  } finally { $rsa.Dispose() }
  $want = ([IO.File]::ReadAllText($manifest) -split "`n" | Where-Object { $_ -match '\sinstall\.sh\s*$' } |
    ForEach-Object { ($_ -split '\s+')[0] }) | Select-Object -First 1
  if ($want -notmatch '^[0-9a-f]{64}$') { throw 'DYNAMIS: no install.sh checksum in the signed manifest' }
  $script = Join-Path $tmp 'install.sh'
  Invoke-WebRequest "$Base/install.sh" -OutFile $script -UseBasicParsing
  if ((Get-FileHash -LiteralPath $script -Algorithm SHA256).Hash -ne $want) {
    throw 'DYNAMIS: install.sh does not match the signed manifest'
  }
  return [IO.File]::ReadAllText($script)
}

# -- The Windows service (default isolated path) --
$SvcName = 'DynamisProvider'
$SvcRoot = Join-Path $env:ProgramData 'Dynamis'
$SvcRule = 'DYNAMIS-Isolated-NoLAN'
# Ollama's Windows release used by the isolated service: version, the archive's published SHA-256, and its signer.
$SvcOllamaUrl = 'https://github.com/ollama/ollama/releases/download/v0.40.22/ollama-windows-amd64.zip'
$SvcOllamaSha256 = '8C07D3B7CDC20D8D5A5E129B44F2001E1BD55A06623C448DDCFA91673103F0A8'
# Read from ollama.exe in that archive on 2026-12-12: EV code signing, Ollama Inc., Toronto, Ontario, CA.
$SvcOllamaSigner = '(^|, )CN=Ollama Inc\.(,|$)'
$SvcOllamaSerial = 'SERIALNUMBER=2713355'
$SvcOllamaIssuer = 'CN=DigiCert G5 CS ECC SHA384 2021 CA1'
$PrivateRanges = @('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '169.254.0.0/16', '100.64.0.0/10', 'fc00::/7', 'fe80::/10')

function Test-Admin {
  return ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Invoke-Sc([string[]]$arguments) {
  $out = & sc.exe @arguments 2>&1
  if ($LASTEXITCODE -ne 0) { throw "DYNAMIS: sc.exe $($arguments -join ' ') failed: $out" }
}

function Get-ServiceSid([string]$name) {
  # NT SERVICE\<name> is S-1-5-80- and the SHA-1 of the upper-case name in UTF-16LE, read as five little-endian
  # 32-bit numbers. Computed, not looked up: it needs no account name (names are translated on non-English Windows)
  # and no existing service.
  $sha = [Security.Cryptography.SHA1]::Create()
  try { $hash = $sha.ComputeHash([Text.Encoding]::Unicode.GetBytes($name.ToUpperInvariant())) } finally { $sha.Dispose() }
  $parts = foreach ($i in 0..4) { [BitConverter]::ToUInt32($hash, 4 * $i) }
  return 'S-1-5-80-' + ($parts -join '-')
}

function Set-SvcFolderAcl([string]$path, [string]$serviceRights, [string]$serviceSid) {
  # Inheritance off: only SYSTEM, Administrators and the service's own account; nobody else, not even other users.
  # Well-known SIDs, never names: the English group name does not resolve on a Russian or German Windows (12-13).
  $acl = New-Object System.Security.AccessControl.DirectorySecurity
  $acl.SetAccessRuleProtection($true, $false)
  $inherit = [System.Security.AccessControl.InheritanceFlags]'ContainerInherit, ObjectInherit'
  foreach ($sid in @(@('S-1-5-18', 'FullControl'), @('S-1-5-32-544', 'FullControl'), @($serviceSid, $serviceRights))) {
    $who = New-Object System.Security.Principal.SecurityIdentifier -ArgumentList $sid[0]
    $acl.AddAccessRule((New-Object System.Security.AccessControl.FileSystemAccessRule -ArgumentList $who, $sid[1], $inherit, 'None', 'Allow'))
  }
  Set-Acl -LiteralPath $path -AclObject $acl
}

function Get-SignedAgent([string]$tmp, [string]$destination) {
  $manifest = Join-Path $tmp 'SHA256SUMS'
  $signature = Join-Path $tmp 'SHA256SUMS.sig'
  Invoke-WebRequest "$Base/download/SHA256SUMS" -OutFile $manifest -UseBasicParsing
  Invoke-WebRequest "$Base/download/SHA256SUMS.sig" -OutFile $signature -UseBasicParsing
  $csp = New-Object System.Security.Cryptography.CspParameters -ArgumentList 24
  $rsa = New-Object System.Security.Cryptography.RSACryptoServiceProvider -ArgumentList $csp
  try {
    $rsa.FromXmlString($ReleaseKeyXml)
    if (-not $rsa.VerifyData([IO.File]::ReadAllBytes($manifest), 'SHA256', [IO.File]::ReadAllBytes($signature))) {
      throw 'DYNAMIS: invalid release signature'
    }
  } finally { $rsa.Dispose() }
  $want = ([IO.File]::ReadAllText($manifest) -split "`n" | Where-Object { $_ -match "\s$([regex]::Escape($name))\s*$" } |
    ForEach-Object { ($_ -split '\s+')[0] }) | Select-Object -First 1
  if ($want -notmatch '^[0-9a-f]{64}$') { throw 'DYNAMIS: no agent checksum in the signed manifest' }
  $download = Join-Path $tmp $name
  Invoke-WebRequest "$Base/download/$name" -OutFile $download -UseBasicParsing
  if ((Get-FileHash -LiteralPath $download -Algorithm SHA256).Hash -ne $want) { throw 'DYNAMIS: agent checksum mismatch' }
  Copy-Item -LiteralPath $download $destination -Force
}

function Invoke-IsolatedServiceUninstall {
  if (-not (Test-Admin)) { throw 'DYNAMIS: run -UninstallIsolated in a PowerShell opened as administrator' }
  if (Get-Service -Name $SvcName -ErrorAction SilentlyContinue) {
    Stop-Service -Name $SvcName -Force -ErrorAction SilentlyContinue
    Invoke-Sc @('delete', $SvcName)
  }
  Get-NetFirewallRule -Name $SvcRule -ErrorAction SilentlyContinue | Remove-NetFirewallRule
  if (Test-Path -LiteralPath $SvcRoot) {
    $key = Join-Path $SvcRoot 'agent\key'
    $kept = $null
    if (-not $Purge -and (Test-Path -LiteralPath $key)) { $kept = [IO.File]::ReadAllBytes($key) }
    Remove-Item -LiteralPath $SvcRoot -Recurse -Force
    if ($kept) {
      New-Item -ItemType Directory -Force -Path (Join-Path $SvcRoot 'agent') | Out-Null
      # Closed again before the key goes back: ProgramData lets every user of this computer read by default.
      Set-SvcFolderAcl (Join-Path $SvcRoot 'agent') 'Modify' (Get-ServiceSid $SvcName)
      Set-SvcFolderAcl $SvcRoot 'ReadAndExecute' (Get-ServiceSid $SvcName)
      [IO.File]::WriteAllBytes($key, $kept)
      Write-Host "DYNAMIS: the isolated service is removed. Only the provider key is kept, in $key; -Purge removes it."
    } else {
      Write-Host 'DYNAMIS: the isolated service and everything it had are removed.'
    }
  }
}

function Invoke-IsolatedServiceInstall {
  if (-not (Test-Admin)) {
    Write-Host 'DYNAMIS: the isolated provider installs a Windows service. In a PowerShell opened as administrator run:'
    Write-Host "  & ([scriptblock]::Create((irm $Base/install.ps1))) -Isolated"
    return
  }
  foreach ($port in 11435, 7842) {
    $busy = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
    if ($busy -and -not (Get-Service -Name $SvcName -ErrorAction SilentlyContinue)) {
      throw "DYNAMIS: port $port is taken by another program; the isolated provider needs it free"
    }
  }
  $wallet = if ($env:DYNAMIS_WALLET) { $env:DYNAMIS_WALLET } else { Ask 'Payout wallet on Base (0x..., empty: set later)' '' }
  if ($wallet -and $wallet -notmatch '^0x[0-9a-fA-F]{40}$') { throw 'DYNAMIS: the payout wallet must be 0x and 40 hexadecimal digits' }
  $placements = if ($env:DYNAMIS_PLACEMENTS -eq 'off') { 'off' } else { 'on' }
  $svcSid = Get-ServiceSid $SvcName
  if (Get-Service -Name $SvcName -ErrorAction SilentlyContinue) {
    Stop-Service -Name $SvcName -Force -ErrorAction SilentlyContinue
    # Until this run has finished, the service does not start on its own (an earlier run may have stopped half-way).
    Invoke-Sc @('config', $SvcName, 'start=', 'demand')
    $known = $null
    try { $known = (New-Object System.Security.Principal.NTAccount -ArgumentList 'NT SERVICE', $SvcName).Translate([System.Security.Principal.SecurityIdentifier]).Value } catch { }
    if ($known -and $known -ne $svcSid) { throw "DYNAMIS: Windows gives the service SID $known, the installer computed $svcSid" }
  }
  $dirs = @{ bin = 'ReadAndExecute'; engine = 'ReadAndExecute'; agent = 'Modify'; models = 'Modify'; home = 'Modify'; tmp = 'Modify' }
  New-Item -ItemType Directory -Force -Path $SvcRoot | Out-Null
  foreach ($d in $dirs.Keys) { New-Item -ItemType Directory -Force -Path (Join-Path $SvcRoot $d) | Out-Null }
  # The folders are closed before anything is downloaded into them; files already there (a rerun) take the new rules.
  foreach ($d in $dirs.Keys) { Set-SvcFolderAcl (Join-Path $SvcRoot $d) $dirs[$d] $svcSid }
  Set-SvcFolderAcl $SvcRoot 'ReadAndExecute' $svcSid
  $tmp = Join-Path $env:TEMP ('dynamis-' + [guid]::NewGuid().ToString('N'))
  New-Item -ItemType Directory -Path $tmp | Out-Null
  try {
    $agentExe = Join-Path $SvcRoot 'bin\dynamis-agent.exe'
    Write-Host 'DYNAMIS: downloading the agent (signed manifest)'
    Get-SignedAgent $tmp $agentExe
    $ollamaExe = Join-Path $SvcRoot 'engine\ollama.exe'
    if (-not (Test-Path -LiteralPath $ollamaExe)) {
      Write-Host 'DYNAMIS: downloading Ollama for Windows (pinned release, about 1.8 GB with its GPU libraries)'
      $zip = Join-Path $tmp 'ollama.zip'
      Invoke-WebRequest $SvcOllamaUrl -OutFile $zip -UseBasicParsing
      if ((Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -ne $SvcOllamaSha256) { throw 'DYNAMIS: the Ollama archive does not match its pinned checksum' }
      Expand-Archive -LiteralPath $zip -DestinationPath (Join-Path $SvcRoot 'engine') -Force
      Remove-Item -LiteralPath $zip -Force
    }
    $sig = Get-AuthenticodeSignature -LiteralPath $ollamaExe
    $subject = [string]$sig.SignerCertificate.Subject
    if ($sig.Status -ne 'Valid' -or $subject -notmatch $SvcOllamaSigner -or $subject -notmatch $SvcOllamaSerial -or
        $sig.SignerCertificate.Issuer -notmatch $SvcOllamaIssuer) {
      Remove-Item -LiteralPath (Join-Path $SvcRoot 'engine') -Recurse -Force
      throw "DYNAMIS: ollama.exe is not signed by Ollama Inc. as pinned ($($sig.Status), $($sig.SignerCertificate.Subject)); removed"
    }
  } finally {
    Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
  }
  $relay = 'wss://' + ([Uri]$Base).Authority + '/v1/tunnel'
  $svcArgs = "-service $SvcName -engine-exe `"$ollamaExe`" -server $relay -engine http://127.0.0.1:11435 -isolation user -accept-placements $placements -placed-only on"
  if ($wallet) { $svcArgs += " -wallet $wallet" }
  $binPath = "`"$agentExe`" $svcArgs"
  if (Get-Service -Name $SvcName -ErrorAction SilentlyContinue) {
    Invoke-Sc @('config', $SvcName, 'binPath=', $binPath, 'obj=', "NT SERVICE\$SvcName", 'start=', 'demand')
  } else {
    Invoke-Sc @('create', $SvcName, 'binPath=', $binPath, 'obj=', "NT SERVICE\$SvcName", 'start=', 'demand', 'DisplayName=', 'DYNAMIS isolated provider')
  }
  Invoke-Sc @('description', $SvcName, 'DYNAMIS provider agent and its own Ollama, isolated: own account, no private network, own folder.')
  # The four hardening points: a write-restricted service SID, minimal privileges, a firewall rule for this service,
  # and (above) the pinned Authenticode signer.
  if ($RelaxedSandbox) {
    Invoke-Sc @('sidtype', $SvcName, 'unrestricted')
    Write-Host 'DYNAMIS: -RelaxedSandbox: the service SID is not write-restricted and keeps default privileges.'
  } else {
    Invoke-Sc @('sidtype', $SvcName, 'restricted')
    Invoke-Sc @('privs', $SvcName, 'SeChangeNotifyPrivilege/SeIncreaseWorkingSetPrivilege/SeCreateGlobalPrivilege')
  }
  $envBlock = @("DYNAMIS_HOME=$SvcRoot\agent", 'DYNAMIS_PANEL_ADDR=127.0.0.1:7842', 'OLLAMA_HOST=127.0.0.1:11435',
    "OLLAMA_MODELS=$SvcRoot\models", 'OLLAMA_KEEP_ALIVE=30m', 'OLLAMA_GO_TEMPLATE=1', 'OLLAMA_LOAD_TIMEOUT=30m', "USERPROFILE=$SvcRoot\home", "HOME=$SvcRoot\home",
    "TMP=$SvcRoot\tmp", "TEMP=$SvcRoot\tmp", "LOCALAPPDATA=$SvcRoot\home\AppData\Local", "APPDATA=$SvcRoot\home\AppData\Roaming")
  New-ItemProperty -Path "HKLM:\SYSTEM\CurrentControlSet\Services\$SvcName" -Name 'Environment' -PropertyType MultiString -Value $envBlock -Force | Out-Null
  Get-NetFirewallRule -Name $SvcRule -ErrorAction SilentlyContinue | Remove-NetFirewallRule
  New-NetFirewallRule -Name $SvcRule -DisplayName 'DYNAMIS isolated provider: no private networks' -Direction Outbound -Action Block `
    -Service $SvcName -RemoteAddress $PrivateRanges | Out-Null
  # Starts with Windows only now that its folders, environment and firewall rule are all in place.
  Invoke-Sc @('config', $SvcName, 'start=', 'auto')
  Start-Service -Name $SvcName
  $deadline = (Get-Date).AddSeconds(90)
  while ((Get-Date) -lt $deadline) {
    try { Invoke-RestMethod 'http://127.0.0.1:11435/api/version' -TimeoutSec 2 | Out-Null; break } catch { Start-Sleep -Seconds 2 }
  }
  # The Windows agent is a GUI-subsystem program: PowerShell gets no output from '& agent -id' (0.2.8 printed an empty
  # ID on 2026-12-13). The ID goes through a file, as in the ordinary install below.
  $provider = ''
  $idPath = Join-Path $env:TEMP ('dynamis-id-' + [guid]::NewGuid().ToString('N'))
  $env:DYNAMIS_HOME = Join-Path $SvcRoot 'agent'
  try {
    $idProcess = Start-Process $agentExe -ArgumentList "-id-file `"$idPath`"" -Wait -PassThru -WindowStyle Hidden
    if ($idProcess.ExitCode -eq 0 -and (Test-Path -LiteralPath $idPath)) { $provider = [IO.File]::ReadAllText($idPath).Trim() }
  } finally {
    Remove-Item Env:DYNAMIS_HOME
    Remove-Item -LiteralPath $idPath -Force -ErrorAction SilentlyContinue
  }
  if ($provider -notmatch '^p[0-9a-f]{20}$') { $provider = '(ID not read: the panel shows it)' }
  Write-Host "DYNAMIS: isolated provider $provider runs as the service $SvcName (engine on 127.0.0.1:11435, panel 127.0.0.1:7842)."
  Write-Host 'DYNAMIS: it takes placements from this hub''s store only. Your own Ollama, LM Studio, WSL and Docker are not touched.'
  Write-Host 'DYNAMIS: its panel (administrator PowerShell; opens in the browser with this computer''s token):'
  Write-Host ('  $env:DYNAMIS_HOME="{0}\agent"; $env:DYNAMIS_PANEL_ADDR=''127.0.0.1:7842''; & "{1}" -panel' -f $SvcRoot, $agentExe)
  Write-Host "DYNAMIS: if the GPU is not used under the restricted sandbox, reinstall with -RelaxedSandbox and tell us."
  Write-Host "DYNAMIS: remove (administrator): & ([scriptblock]::Create((irm $Base/install.ps1))) -UninstallIsolated"
}

function Invoke-IsolatedUninstall {
  Unregister-ScheduledTask -TaskName $IsoTask -Confirm:$false -ErrorAction SilentlyContinue
  if (Get-Command Get-NetFirewallHyperVRule -ErrorAction SilentlyContinue) {
    Get-NetFirewallHyperVRule -Name $IsoRule -ErrorAction SilentlyContinue | Remove-NetFirewallHyperVRule -ErrorAction SilentlyContinue
  }
  if (Test-IsoDistro) {
    $answer = Ask "Delete the '$IsoDistro' WSL distro with its models and provider identity? (y/n)" 'n'
    if ($answer -match '^(y|yes)$') { Invoke-Wsl @('--unregister', $IsoDistro); Write-Host 'DYNAMIS: distro deleted.' }
    else { Invoke-Wsl @('--terminate', $IsoDistro); Write-Host "DYNAMIS: distro stopped and kept; delete it later with: wsl --unregister $IsoDistro" }
  }
}

function Test-Wsl {
  $ErrorActionPreference = 'Continue'
  & wsl.exe --status *> $null
  return ($LASTEXITCODE -eq 0)
}

function Invoke-IsolatedInstall {
  # 1. WSL itself. Enabling it needs an administrator and a restart; the installer does not do that silently.
  if (-not (Test-Wsl)) {
    Write-Host 'DYNAMIS: WSL is not enabled on this computer. In a PowerShell opened as administrator run:'
    Write-Host '  wsl --install --no-distribution'
    Write-Host 'then restart Windows and run this installer again with -Isolated.'
    return
  }
  # 2. Mirrored networking shares 127.0.0.1 with Windows: the distro could reach every local service of yours.
  $wslconfig = Join-Path $env:USERPROFILE '.wslconfig'
  if ((Test-Path -LiteralPath $wslconfig) -and ((Get-Content -LiteralPath $wslconfig -Raw) -match '(?im)^\s*networkingMode\s*=\s*mirrored')) {
    throw "DYNAMIS: $wslconfig sets networkingMode=mirrored, which shares 127.0.0.1 with Windows. Use the default NAT mode for an isolated provider."
  }
  $answerModels = if ($env:DYNAMIS_MODELS) { $env:DYNAMIS_MODELS } else { Ask 'Models for the isolated engine (separated by spaces)' 'qwen2.5:7b' }
  $wallet = if ($env:DYNAMIS_WALLET) { $env:DYNAMIS_WALLET } else { Ask 'Payout wallet on Base (0x..., empty: set later)' '' }
  if ($wallet -and $wallet -notmatch '^0x[0-9a-fA-F]{40}$') { throw 'DYNAMIS: the payout wallet must be 0x and 40 hexadecimal digits' }
  if ($answerModels -notmatch '^[a-z0-9._:, -]*$') { throw 'DYNAMIS: model names may use a-z, 0-9 and . _ : -' }

  $tmp = Join-Path $env:TEMP ('dynamis-' + [guid]::NewGuid().ToString('N'))
  New-Item -ItemType Directory -Path $tmp | Out-Null
  try {
    $installer = Get-SignedInstaller $tmp
    # 3. The distro, once.
    if (-not (Test-IsoDistro)) {
      Write-Host 'DYNAMIS: downloading the Ubuntu 24.04 WSL image (about 360 MB)'
      $rootfs = Join-Path $tmp 'rootfs.tar.gz'
      Invoke-WebRequest $IsoRootfsUrl -OutFile $rootfs -UseBasicParsing
      if ((Get-FileHash -LiteralPath $rootfs -Algorithm SHA256).Hash -ne $IsoRootfsSha256) {
        throw 'DYNAMIS: the Ubuntu image does not match its pinned checksum'
      }
      $disk = Join-Path $dir 'wsl'
      New-Item -ItemType Directory -Force -Path $disk | Out-Null
      Invoke-Wsl @('--import', $IsoDistro, $disk, $rootfs, '--version', '2')
      Remove-Item -LiteralPath $rootfs -Force
    }
    # 4. No Windows drives, no Windows programs, systemd for the sandboxed services.
    $wslConf = @'
[automount]
enabled = false
mountFsTab = false

[interop]
enabled = false
appendWindowsPath = false

[boot]
systemd = true

[user]
default = root
'@
    Invoke-Wsl @('-d', $IsoDistro, '-u', 'root', '--', 'sh', '-c', "tr -d '\r' > /etc/wsl.conf") $wslConf
    Invoke-Wsl @('--terminate', $IsoDistro)
    Invoke-Wsl @('-d', $IsoDistro, '-u', 'root', '--', 'sh', '-c',
      'export DEBIAN_FRONTEND=noninteractive; apt-get update -q && apt-get install -y -q --no-install-recommends ca-certificates curl openssl zstd tar')
    # 5. The Linux isolated install inside, from the install.sh the signed manifest names.
    $envs = @('DYNAMIS_YES=1', "DYNAMIS_MODELS=$($answerModels -replace ',', ' ')", "DYNAMIS_BASE=$Base")
    if ($wallet) { $envs += "DYNAMIS_WALLET=$wallet" }
    Invoke-Wsl (@('-d', $IsoDistro, '-u', 'root', '--', 'env') + $envs + @('sh', '-c',
      "tr -d '\r' > /root/dynamis-install.sh && sh /root/dynamis-install.sh --isolated --vm")) $installer
  } finally {
    Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
  }
  # 6. WSL stops an idle distro even with services running: one hidden session keeps it up from logon.
  $action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -WindowStyle Hidden -Command `"wsl.exe -d $IsoDistro -u root -- sleep infinity`""
  $trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
  $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero)
  Register-ScheduledTask -TaskName $IsoTask -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
  Start-ScheduledTask -TaskName $IsoTask
  # 7. Optional: a Hyper-V firewall rule. It applies to every WSL distro on this computer, not only this one.
  $build = [Environment]::OSVersion.Version.Build
  if ($BlockLanForAllWsl) {
    $admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    if ($build -lt 22621 -or -not (Get-Command New-NetFirewallHyperVRule -ErrorAction SilentlyContinue)) {
      Write-Host 'DYNAMIS: this Windows has no Hyper-V firewall for WSL (Windows 11 22H2 or later); the sandbox inside the distro still blocks the local network.'
    } elseif (-not $admin) {
      Write-Host 'DYNAMIS: -BlockLanForAllWsl needs an administrator PowerShell; the sandbox inside the distro still blocks the local network.'
    } else {
      Get-NetFirewallHyperVRule -Name $IsoRule -ErrorAction SilentlyContinue | Remove-NetFirewallHyperVRule
      New-NetFirewallHyperVRule -Name $IsoRule -DisplayName 'DYNAMIS: WSL distros may not reach the local network' -Direction Outbound `
        -VMCreatorId $WslVmCreator -Action Block -RemoteAddresses @('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '169.254.0.0/16', '100.64.0.0/10') | Out-Null
      Write-Host 'DYNAMIS: Hyper-V firewall rule added: no WSL distro on this computer reaches the local network now.'
    }
  }
  Write-Host "DYNAMIS: isolated provider installed in the WSL distro '$IsoDistro'. Logs: wsl -d $IsoDistro -u root -- journalctl -u dynamis-agent -f"
  Write-Host 'DYNAMIS: its panel: this prints the address with the token; open it in the Windows browser (WSL forwards 127.0.0.1):'
  Write-Host "  wsl -d $IsoDistro -u root -- env DYNAMIS_HOME=/var/lib/private/dynamis DYNAMIS_PANEL_ADDR=127.0.0.1:7842 /opt/dynamis/bin/dynamis-agent -panel"
  Write-Host "DYNAMIS: remove: & ([scriptblock]::Create((irm $Base/install.ps1))) -UninstallIsolated"
}

if ($UninstallIsolated) {
  if (Get-Service -Name $SvcName -ErrorAction SilentlyContinue) { Invoke-IsolatedServiceUninstall }
  if (Get-Command wsl.exe -ErrorAction SilentlyContinue) { Invoke-IsolatedUninstall }
  return
}
if ($Isolated -and $Wsl) { Invoke-IsolatedInstall; return }
if ($Isolated) { Invoke-IsolatedServiceInstall; return }

if ($UpdateOnly -or (-not $FullInstall -and (Test-Path -LiteralPath $exe -PathType Leaf) -and
    (Get-ScheduledTask -TaskName 'Dynamis Agent' -ErrorAction SilentlyContinue))) {
  Install-Agent -RestartExisting
  return
}

# --- 1. The GPU
function Get-Gpu {
  $smi = Get-Command nvidia-smi -ErrorAction SilentlyContinue
  $path = if ($smi) { $smi.Source } elseif (Test-Path "$env:SystemRoot\System32\nvidia-smi.exe") { "$env:SystemRoot\System32\nvidia-smi.exe" } else { $null }
  if ($path) {
    $line = & $path --query-gpu=name,memory.total --format=csv,noheader,nounits 2>$null | Select-Object -First 1
    if ($line) {
      $parts = $line -split ','
      return @{ Name = $parts[0].Trim(); Gb = [math]::Round([double]$parts[1].Trim() / 1024, 1); Nvidia = $true }
    }
  }
  # Other vendors: the display driver records the card's memory (64-bit) in the registry.
  $best = $null
  $class = 'HKLM:\SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}'
  Get-ChildItem $class -ErrorAction SilentlyContinue | ForEach-Object {
    $p = Get-ItemProperty $_.PSPath -ErrorAction SilentlyContinue
    $bytes = $p.'HardwareInformation.qwMemorySize'
    if ($bytes) {
      $gb = [math]::Round([double]$bytes / 1GB, 1)
      if (-not $best -or $gb -gt $best.Gb) { $best = @{ Name = $p.DriverDesc; Gb = $gb; Nvidia = $false } }
    }
  }
  return $best
}

$gpu = Get-Gpu
$ramGb = [math]::Round((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1GB, 0)
if ($gpu -and $gpu.Gb -ge 3) {
  Write-Host ("DYNAMIS: GPU {0}, {1} GB; memory {2} GB" -f $gpu.Name, $gpu.Gb, $ramGb)
  $budget = $gpu.Gb - 1.5      # room for the context (KV cache) and the engine itself
} else {
  Write-Host ("DYNAMIS: no GPU with 3 GB or more found; memory {0} GB. Models will run on the processor, slowly." -f $ramGb)
  $budget = [math]::Min(6, $ramGb / 3)
}

# --- 2. The model engine
function Test-Engine {
  foreach ($p in 11434, 1234, 8080) {
    try { Invoke-WebRequest "http://127.0.0.1:$p/v1/models" -UseBasicParsing -TimeoutSec 2 | Out-Null; return $p } catch {}
  }
  return $null
}

function Find-Ollama {
  $cmd = Get-Command ollama -ErrorAction SilentlyContinue
  if ($cmd) { return $cmd.Source }
  $local = Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe'
  if (Test-Path $local) { return $local }
  return $null
}

function Initialize-OllamaContext {
  # The Ollama app can override this server default with its own context setting.
  if (-not [string]::IsNullOrWhiteSpace($env:OLLAMA_CONTEXT_LENGTH)) { return }
  foreach ($scope in 'User', 'Machine') {
    $context = [Environment]::GetEnvironmentVariable('OLLAMA_CONTEXT_LENGTH', $scope)
    if (-not [string]::IsNullOrWhiteSpace($context)) {
      $env:OLLAMA_CONTEXT_LENGTH = $context
      return
    }
  }
  [Environment]::SetEnvironmentVariable('OLLAMA_CONTEXT_LENGTH', '16384', 'User')
  $env:OLLAMA_CONTEXT_LENGTH = '16384'
  Write-Host 'DYNAMIS: Ollama default context is 16K tokens.'
}

function Initialize-OllamaKeepAlive {
  # Ollama unloads a model 5 minutes after its last request, so the next buyer waits 10-15 s for it to load, and the
  # market routes around a cold model. Offer to keep it loaded for 30 minutes; the GPU memory stays taken meanwhile.
  foreach ($scope in 'Process', 'User', 'Machine') {
    if (-not [string]::IsNullOrWhiteSpace([Environment]::GetEnvironmentVariable('OLLAMA_KEEP_ALIVE', $scope))) { return }
  }
  if ((Ask 'Keep the model in GPU memory for 30 minutes after each request? Faster first answers; that memory stays taken meanwhile. (y/n)' 'y') -notmatch '^[yY]') { return }
  [Environment]::SetEnvironmentVariable('OLLAMA_KEEP_ALIVE', '30m', 'User')
  $env:OLLAMA_KEEP_ALIVE = '30m'
  Write-Host 'DYNAMIS: Ollama keeps a model loaded for 30 minutes after a request (applies from the next Ollama start).'
}

function Install-Ollama {
  # Both installer paths may start the Ollama app before returning.
  Initialize-OllamaContext
  Initialize-OllamaKeepAlive
  if (Get-Command winget -ErrorAction SilentlyContinue) {
    Write-Host 'DYNAMIS: installing Ollama with winget'
    # winget waits for the installer only; output shows its own progress.
    winget install -e --id Ollama.Ollama --silent --accept-package-agreements --accept-source-agreements --disable-interactivity | Out-Host
    if (Find-Ollama) { return }
  }
  Write-Host 'DYNAMIS: downloading the Ollama installer from ollama.com (about 1 GB; a few minutes)'
  $setup = Join-Path $env:TEMP ('OllamaSetup-' + [guid]::NewGuid().ToString('N') + '.exe')
  Invoke-WebRequest 'https://ollama.com/download/OllamaSetup.exe' -OutFile $setup -UseBasicParsing
  $sig = Get-AuthenticodeSignature $setup
  if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notmatch 'Ollama') {
    Remove-Item $setup -Force -ErrorAction SilentlyContinue
    throw "DYNAMIS: the Ollama installer is not signed by Ollama ($($sig.Status)); not running it"
  }
  Write-Host 'DYNAMIS: installing Ollama'
  # Not Start-Process -Wait: it waits for every process the installer starts, and the installer starts Ollama itself,
  # which keeps running - the script hung there. Wait for the installer process alone.
  $proc = Start-Process $setup -ArgumentList '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART' -PassThru
  $proc.WaitForExit()
  Remove-Item $setup -Force -ErrorAction SilentlyContinue
}

function Start-Ollama([string]$ollama) {
  if ((Test-Engine) -eq 11434) { return $true }
  Initialize-OllamaContext
  Initialize-OllamaKeepAlive
  $app = Join-Path (Split-Path $ollama) 'ollama app.exe'
  if (Test-Path $app) { Start-Process $app } else { Start-Process $ollama -ArgumentList 'serve' -WindowStyle Hidden }
  for ($i = 0; $i -lt 60; $i++) { Start-Sleep -Seconds 1; if ((Test-Engine) -eq 11434) { return $true } }
  return $false
}

$hostSetting = @($env:OLLAMA_HOST, [Environment]::GetEnvironmentVariable('OLLAMA_HOST', 'User')) | Where-Object { $_ } | Select-Object -First 1
if ($hostSetting -and $hostSetting -notmatch '^(https?://)?(127\.0\.0\.1|localhost)(:\d+)?$') {
  Write-Host "DYNAMIS: OLLAMA_HOST is '$hostSetting'. The agent refuses to serve an engine reachable from the network; remove that setting."
}

$port = Test-Engine
$ollama = Find-Ollama
if (-not $port -and -not $ollama) {
  Write-Host 'DYNAMIS: no model engine on this computer. Ollama (free, MIT license) runs the models.'
  if ((Ask 'Install Ollama now? (y/n)' 'y') -match '^[yY]') { Install-Ollama; $ollama = Find-Ollama }
}
if ($ollama -and $port -ne 1234 -and $port -ne 8080) {
  if (-not (Start-Ollama $ollama)) { Write-Host 'DYNAMIS: Ollama is installed but does not answer yet; the agent keeps checking.' }
}

# --- 3. Models that fit
# Sizes are Ollama's 4-bit downloads. "fits" = the weights plus the context fit in GPU memory.
$catalogue = @(
  @{ Tag = 'qwen2.5:1.5b';     Gb = 1.0;  Note = 'tiny and fast: sorting, short answers' },
  @{ Tag = 'llama3.2:3b';      Gb = 2.0;  Note = 'small: chat, summaries' },
  @{ Tag = 'qwen2.5:3b';       Gb = 1.9;  Note = 'small, can call functions' },
  @{ Tag = 'qwen2.5:7b';       Gb = 4.7;  Note = 'good all-round, calls functions (agents such as ARGUS)' },
  @{ Tag = 'llama3.1:8b';      Gb = 4.9;  Note = 'good all-round, calls functions' },
  @{ Tag = 'qwen2.5-coder:7b'; Gb = 4.7;  Note = 'code' },
  @{ Tag = 'mistral-nemo:12b'; Gb = 7.1;  Note = 'stronger, long context' },
  @{ Tag = 'qwen2.5:14b';      Gb = 9.0;  Note = 'stronger, calls functions' },
  @{ Tag = 'qwen2.5:32b';      Gb = 20.0; Note = 'strong; needs 24 GB' }
)
$fits = @($catalogue | Where-Object { $_.Gb -le $budget })
$recommended = ($fits | Where-Object { $_.Tag -like 'qwen2.5:*' } | Sort-Object { $_.Gb } | Select-Object -Last 1)
if (-not $recommended) { $recommended = $catalogue[0] }

$have = @()
if ($ollama -and (Test-Engine) -eq 11434) {
  try { $have = @((Invoke-RestMethod 'http://127.0.0.1:11434/api/tags' -TimeoutSec 5).models | ForEach-Object { $_.name }) } catch {}
}

if ($ollama -and (Test-Engine) -eq 11434) {
  if ($env:DYNAMIS_MODELS) {
    $pick = $env:DYNAMIS_MODELS -split ',' | ForEach-Object { $_.Trim() } | Where-Object { $_ }
  } else {
    Write-Host ''
    Write-Host 'DYNAMIS: models for this computer'
    for ($i = 0; $i -lt $catalogue.Count; $i++) {
      $m = $catalogue[$i]
      $state = if ($m.Gb -le $budget) { 'fits the GPU' } elseif ($m.Gb -le $budget + 4) { 'partly on the processor, slower' } else { 'too big' }
      $mark = if ($m.Tag -eq $recommended.Tag) { '*' } else { ' ' }
      $got = if ($have -contains $m.Tag -or $have -contains "$($m.Tag):latest") { ' (already here)' } else { '' }
      Write-Host ("  {0}{1,2}. {2,-18} {3,5} GB  {4}; {5}{6}" -f $mark, ($i + 1), $m.Tag, $m.Gb, $state, $m.Note, $got)
    }
    $default = [string]([array]::IndexOf($catalogue, $recommended) + 1)
    $answer = Ask 'Numbers to download, comma separated (0 = none). * = recommended' $default
    $pick = @()
    foreach ($n in ($answer -split '[,\s]+' | Where-Object { $_ -match '^\d+$' })) {
      $k = [int]$n
      if ($k -ge 1 -and $k -le $catalogue.Count) { $pick += $catalogue[$k - 1].Tag }
    }
    if ((Ask 'Also the embeddings model nomic-embed-text (0.3 GB, for search)? (y/n)' 'y') -match '^[yY]') { $pick += 'nomic-embed-text' }
  }
  foreach ($tag in ($pick | Select-Object -Unique)) {
    if ($tag -notmatch '^[a-z0-9][a-z0-9._-]*(:[a-z0-9._-]+)?$') { Write-Host "DYNAMIS: skipping '$tag'"; continue }
    $installedTag = if ($tag.Contains(':')) { $tag } else { "${tag}:latest" }
    if ($have -contains $tag -or $have -contains $installedTag) {
      Write-Host "DYNAMIS: $tag is already installed"
      continue
    }
    Write-Host "DYNAMIS: downloading $tag (the size is in the list above)"
    & $ollama pull $tag
  }
} elseif (-not (Test-Engine)) {
  Write-Host 'DYNAMIS: no engine yet. Later: install Ollama (winget install Ollama.Ollama), then: ollama pull qwen2.5:7b . The agent waits for it.'
}

# --- 4. The agent
Install-Agent

# --- 5. Prepare the public pilot identity
$relay = 'wss://' + $origin.Authority + '/v1/tunnel'
$settingsProcess = Start-Process $exe -ArgumentList "-set -server `"$relay`"" -Wait -PassThru
if ($settingsProcess.ExitCode -ne 0) { throw 'DYNAMIS: could not configure the relay' }
$idPath = Join-Path $env:TEMP ('dynamis-id-' + [guid]::NewGuid().ToString('N'))
try {
  $idProcess = Start-Process $exe -ArgumentList "-id-file `"$idPath`"" -Wait -PassThru
  if ($idProcess.ExitCode -ne 0) { throw 'DYNAMIS: could not create the provider identity' }
  $provider = [IO.File]::ReadAllText($idPath).Trim()
  if ($provider -notmatch '^p[0-9a-f]{20}$') { throw 'DYNAMIS: unexpected provider ID' }
} finally {
  Remove-Item -LiteralPath $idPath -Force -ErrorAction SilentlyContinue
}
Write-Host "DYNAMIS: provider ID $provider. The agent connects by itself and starts on probation: after three passed relay checks (about 45 minutes) it receives paid requests. Set your payout wallet with: dynamis-agent -set -wallet 0xYourBaseAddress (then restart the agent). Earnings: https://dynamis.modelmarket.dev/earnings"

$action = New-ScheduledTaskAction -Execute $exe
$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
  -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName 'Dynamis Agent' -Action $action -Trigger $trigger -Settings $settings -Principal $principal `
  -Description 'DYNAMIS provider agent: shares this GPU with the federation' -Force | Out-Null
Start-ScheduledTask -TaskName 'Dynamis Agent'

$log = Join-Path $HOME '.dynamis\agent.log'
$url = $null
for ($i = 0; $i -lt 25 -and -not $url; $i++) {
  Start-Sleep -Seconds 1
  try {
    $record = Invoke-RestMethod "$Base/v1/providers/$provider" -TimeoutSec 3
    if ($record.id -eq $provider) { $url = "$Base/p/$provider/" }
  } catch {
    # A provider awaiting approval or an engine is absent from the catalogue.
  }
}
if ($url) { Write-Host "DYNAMIS: online at $url" }
else { Write-Host "DYNAMIS: installed. Check the engine and relay approval for $provider in the local panel." }
Write-Host "DYNAMIS: everyone online: $Base/   log: $log"

# --- 7. The panel: the agent's web panel on 127.0.0.1:7841 (status, Pause/Start, load, models, payout address)
if ((Ask 'Open the DYNAMIS panel now? (y/n)' 'y') -match '^[yY]') { & $exe -panel | Out-Host }
Write-Host "DYNAMIS: commands: & '$exe' -status | -pause | -resume | -panel"
