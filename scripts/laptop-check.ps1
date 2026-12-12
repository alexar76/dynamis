# GPU provider, step 1: what this laptop can serve. Windows PowerShell 5.1 or newer.
#
# Before: install Ollama yourself (it is the engine for the test) and let it start:
#     winget install Ollama.Ollama
# Then, in PowerShell:
#     powershell -ExecutionPolicy Bypass -File .\laptop-check.ps1
#
# What it does: reads the GPU, Windows, CPU and RAM; downloads llama3.1:8b through Ollama (about 4.9 GB) unless
# -SkipPull is given; runs the same prompt three times through Ollama's local API (127.0.0.1:11434 only) and records
# tokens per second, VRAM, temperature and power. Nothing leaves the laptop except the model download from Ollama.
# At the end it writes gpu-check.json next to the script: send that file back.
param(
  [string]$Model = "llama3.1:8b",
  [switch]$SkipPull
)
$ErrorActionPreference = "Stop"
$out = [ordered]@{ checkedAtUtc = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ"); model = $Model }

function Smi([string]$query) {
  $smi = Get-Command nvidia-smi -ErrorAction SilentlyContinue
  if (-not $smi) { return $null }
  $line = & nvidia-smi --query-gpu=$query --format=csv,noheader,nounits 2>$null | Select-Object -First 1
  if (-not $line) { return $null }
  return ($line -split ",\s*")
}

$gpu = Smi "name,memory.total,memory.used,driver_version,temperature.gpu,power.draw,power.limit"
if ($gpu) {
  $out.gpu = [ordered]@{ name = $gpu[0]; vramTotalMiB = [int]$gpu[1]; vramUsedIdleMiB = [int]$gpu[2]; driver = $gpu[3];
    tempIdleC = $gpu[4]; powerIdleW = $gpu[5]; powerLimitW = $gpu[6] }
} else {
  $out.gpu = "nvidia-smi not found: no NVIDIA driver, or another vendor's GPU"
}
$os = Get-CimInstance Win32_OperatingSystem
$cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
$out.system = [ordered]@{ windows = "$($os.Caption) $($os.Version)"; cpu = $cpu.Name.Trim();
  ramGB = [math]::Round($os.TotalVisibleMemorySize / 1MB, 1) }
$wsl = Get-Command wsl -ErrorAction SilentlyContinue
$out.system.wsl = [bool]$wsl
$out.system.docker = [bool](Get-Command docker -ErrorAction SilentlyContinue)

$ollama = Get-Command ollama -ErrorAction SilentlyContinue
if (-not $ollama) {
  $out.ollama = "not installed: run 'winget install Ollama.Ollama', then this script again"
} else {
  $out.ollama = (& ollama --version 2>&1 | Out-String).Trim()
  if (-not $SkipPull) { & ollama pull $Model }
  $prompt = "Explain in about 200 words how a transparency log works, for a software engineer."
  $runs = @()
  foreach ($i in 1..3) {
    $body = @{ model = $Model; prompt = $prompt; stream = $false; options = @{ temperature = 0; seed = 42; num_ctx = 8192 } } | ConvertTo-Json -Depth 5
    # Sample VRAM, temperature and power 4 s into the run, while the model is generating (NVIDIA only).
    $job = if ($gpu) { Start-Job { Start-Sleep -Seconds 4; & nvidia-smi --query-gpu=memory.used,temperature.gpu,power.draw --format=csv,noheader,nounits } } else { $null }
    $r = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:11434/api/generate" -Body $body -ContentType "application/json" -TimeoutSec 600
    $sample = if ($job) { Receive-Job $job -Wait -AutoRemoveJob -ErrorAction SilentlyContinue } else { $null }
    $s = if ($sample) { ($sample | Select-Object -First 1) -split ",\s*" } else { @() }
    $runs += [ordered]@{
      run = $i
      loadSec = [math]::Round($r.load_duration / 1e9, 2)
      promptTokens = $r.prompt_eval_count
      promptTokPerSec = if ($r.prompt_eval_duration) { [math]::Round($r.prompt_eval_count / ($r.prompt_eval_duration / 1e9), 1) } else { $null }
      outputTokens = $r.eval_count
      outputTokPerSec = [math]::Round($r.eval_count / ($r.eval_duration / 1e9), 1)
      vramUsedMiB = if ($s.Count -ge 1) { [int]$s[0] } else { $null }
      tempC = if ($s.Count -ge 2) { $s[1] } else { $null }
      powerW = if ($s.Count -ge 3) { $s[2] } else { $null }
    }
  }
  $out.runs = $runs
  $ps = (& ollama ps 2>&1 | Out-String).Trim()
  $out.ollamaPs = $ps
}

$path = Join-Path $PSScriptRoot "gpu-check.json"
$out | ConvertTo-Json -Depth 6 | Set-Content -Path $path -Encoding UTF8
Write-Host "Written: $path"
Get-Content $path
