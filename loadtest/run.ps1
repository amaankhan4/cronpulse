# Runs one k6 load scenario against the local Compose stack and records a k6
# summary plus container/metric samples in loadtest/results/.
#
# Examples:
#   pwsh loadtest/run.ps1 -Scenario heartbeat -Rate 20 -Duration 60s
#   pwsh loadtest/run.ps1 -Scenario heartbeat -Rate 100 -Duration 120s -LoadMode
#   pwsh loadtest/run.ps1 -Scenario reads -Rate 20 -Duration 60s
#   pwsh loadtest/run.ps1 -Scenario writes -Rate 10 -Duration 60s
#
# -LoadMode raises ONLY the heartbeat per-IP token bucket on the api service for
# the duration of the run (the per-token buckets and all other rate limits stay
# at their configured values), then recreates the api with the normal settings.
# Use it to measure ingest capacity rather than the limiter itself.
param(
  [ValidateSet('heartbeat', 'reads', 'writes')]
  [string]$Scenario = 'heartbeat',
  [int]$Rate = 50,
  [string]$Duration = '60s',
  [int]$PreVus = 50,
  [int]$MaxVus = 400,
  [switch]$LoadMode,
  [string]$DataFile = 'loadtest/data.json',
  [string]$K6Image = 'grafana/k6'
)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo
$dockerBin = "$env:LOCALAPPDATA\Programs\DockerDesktop\resources\bin"
if (Test-Path $dockerBin) { $env:Path = "$dockerBin;$env:Path" }

if (-not (Test-Path $DataFile)) {
  throw "Seed data not found: $DataFile. Run 'python loadtest/seed.py' first."
}
$dataFileFull = (Resolve-Path $DataFile).Path
$loadtestDir = Split-Path -Parent $dataFileFull
$dataFileName = Split-Path -Leaf $dataFileFull

$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$results = Join-Path $repo 'loadtest/results'
New-Item -ItemType Directory -Force -Path $results | Out-Null
$summary = Join-Path $results "$stamp-$Scenario-summary.json"
$samples = Join-Path $results "$stamp-$Scenario-metrics.txt"

$loadModeVars = @(
  'HEARTBEAT_IP_RATE_LIMIT_PER_MINUTE',
  'HEARTBEAT_IP_BURST'
)
$savedEnv = @{}
foreach ($name in $loadModeVars) { $savedEnv[$name] = [Environment]::GetEnvironmentVariable($name) }

try {
  if ($LoadMode) {
    $env:HEARTBEAT_IP_RATE_LIMIT_PER_MINUTE = '90000'
    $env:HEARTBEAT_IP_BURST = '9000'
    Write-Host 'Load mode: recreating api with relaxed heartbeat per-IP bucket...'
    docker compose up -d --wait --force-recreate --no-deps api | Out-Null
  }

  $apiId = (& docker compose ps -q api).Trim()
  $workerId = (& docker compose ps -q worker).Trim()
  if (-not $apiId) { throw 'api container is not running' }

  # Sample container CPU/memory and internal metrics while k6 runs.
  $sampler = Start-Job -ScriptBlock {
    param($ApiId, $WorkerId, $Samples, $StopFile, $DockerBin)
    $env:Path = "$DockerBin;$env:Path"
    $metricsScript = "import urllib.request; text=urllib.request.urlopen('http://127.0.0.1:9100/metrics', timeout=3).read().decode(); " +
      "print('\n'.join(l for l in text.splitlines() if l.startswith(('cronpulse_db_pool_connections','cronpulse_monitors_due_backlog','cronpulse_detection_lag_seconds','cronpulse_outbox_pending','cronpulse_outbox_oldest_pending_age_seconds','cronpulse_http_requests_total'))))"
    while (-not (Test-Path $StopFile)) {
      Add-Content -Path $Samples -Value "== $(Get-Date -Format o) =="
      (docker stats --no-stream --format '{{.Name}} {{.CPUPerc}} {{.MemUsage}}' 2>$null) |
        Add-Content -Path $Samples
      foreach ($container in @(@('api', $ApiId), @('worker', $WorkerId))) {
        if (-not $container[1]) { continue }
        Add-Content -Path $Samples -Value "# $($container[0]) metrics"
        (docker exec $container[1] python -c $metricsScript 2>$null) |
          Add-Content -Path $Samples
      }
      Start-Sleep -Seconds 3
    }
  } -ArgumentList $apiId, $workerId, $samples, "$samples.stop", $dockerBin

  $dockerArgs = @(
    'run', '--rm',
    '-v', "${loadtestDir}:/loadtest",
    '-e', "DATA_FILE=/loadtest/$dataFileName",
    '-e', "RATE=$Rate",
    '-e', "DURATION=$Duration",
    '-e', "PRE_VUS=$PreVus",
    '-e', "MAX_VUS=$MaxVus",
    '-e', "SUMMARY_OUT=/loadtest/results/$(Split-Path -Leaf $summary)",
    $K6Image,
    'run', "/loadtest/$Scenario.js"
  )
  Write-Host ("k6: {0} rate={1}/s duration={2}" -f $Scenario, $Rate, $Duration)
  & docker @dockerArgs
  $k6Exit = $LASTEXITCODE

  New-Item -ItemType File -Path "$samples.stop" -Force | Out-Null
  Stop-Job $sampler -ErrorAction SilentlyContinue
  Remove-Job $sampler -Force -ErrorAction SilentlyContinue

  Write-Host "k6 summary: $summary"
  Write-Host "metrics samples: $samples"
  $logs = Join-Path $results "$stamp-$Scenario-container-logs.txt"
  (& docker compose logs api worker --no-color 2>&1) | Set-Content -Path $logs
  Write-Host "container logs: $logs"
  if ($k6Exit -ne 0) { throw "k6 exited with code $k6Exit" }
}
finally {
  Get-ChildItem -Path $results -Filter '*.stop' -ErrorAction SilentlyContinue | Remove-Item -Force
  if ($LoadMode) {
    foreach ($name in $loadModeVars) {
      if ($null -eq $savedEnv[$name]) { Remove-Item "Env:$name" -ErrorAction SilentlyContinue }
      else { Set-Item "Env:$name" $savedEnv[$name] }
    }
    Write-Host 'Restoring api to configured rate limits...'
    docker compose up -d --wait --force-recreate --no-deps api | Out-Null
  }
}
