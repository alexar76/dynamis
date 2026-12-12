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
[CmdletBinding(DefaultParameterSetName = 'Update')]
param(
  [Parameter(ParameterSetName = 'Update')][switch]$UpdateOnly,
  [Parameter(ParameterSetName = 'Full')][switch]$FullInstall,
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
      $rsa.FromXmlString('<RSAKeyValue><Modulus>2FYcIqhzysi3gNYWhdsK8zAbRbnWULOxCOIuT84EwwcKZzxGBWsgpCg8VJ8kg8sw/BH71RkFhtnVr4Y0rWn37Qk250OzLd01XElddPwtsEhU4w42QBtnu2dafUMYH4WuV67yIk8CMKAlp2ApuVc3MWyLA74V28UZN5K2iNb6KH3ReDYnYfbzbgnjXVBxvkjfatuWXNimd4+SkaY/WPuJ+mSzGqL1qU7FRnbfHusHQkZgsyz0MkWHcpq5X1HU5JTLZpdnXTmz7TJMqhB5dGGie+YMI+TH4LwrQl+rBXnuOgMAajuZyEOLodHYQfEkwzFHJKBuVlncH3Wy0Lu/VB09WE3qrCyJMhF0S3D1X7c7WSJHYwlJmAJmxI0KGw1nZvCZ3jPU2zC+ukmgnjLwdF7rkQ9SUWAFTaNk/MR0cMisBrpUxLfJoP4WLJKZhmS7mVxuc8NF5sAclLL5MYNbEUKrESNZbMYtmz1e6xdcqOYg9h0itoGyjCwBwtXxCwQfazZL</Modulus><Exponent>AQAB</Exponent></RSAKeyValue>')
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
Write-Host "DYNAMIS: provider ID $provider. To join the pilot, email this ID to qwezzy721@gmail.com with the subject 'DYNAMIS provider'. The agent connects by itself once the ID is approved."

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
