[CmdletBinding()]
param(
  [switch]$NoBrowser
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$pythonPath = Join-Path $projectRoot ".venv\Scripts\python.exe"
$pagePort = 8030
$mcpPort = 8031
$pageUrl = "http://127.0.0.1:$pagePort/opentopia-flow"

if (-not (Test-Path -LiteralPath $pythonPath -PathType Leaf)) {
  throw "Python virtual environment not found: $pythonPath"
}

function Assert-TcpPortAvailable {
  param([int]$Port, [string]$Purpose)
  $listener = [System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() |
    Where-Object { $_.Port -eq $Port } |
    Select-Object -First 1
  if ($listener) {
    throw "$Purpose port $Port is already in use. Stop that service or change the port in this script."
  }
}

function Wait-RemoteMcp {
  param([System.Diagnostics.Process]$Process, [int]$Port)
  $metadataUrl = "http://127.0.0.1:$Port/.well-known/oauth-protected-resource/mcp"
  for ($attempt = 0; $attempt -lt 40; $attempt++) {
    $Process.Refresh()
    if ($Process.HasExited) {
      throw "Remote MCP failed to start (exit code $($Process.ExitCode))."
    }
    try {
      $response = Invoke-WebRequest -Uri $metadataUrl -UseBasicParsing -TimeoutSec 1
      if ($response.StatusCode -eq 200) {
        return
      }
    } catch {
      Start-Sleep -Milliseconds 250
    }
  }
  throw "Remote MCP did not become ready at $metadataUrl."
}

Assert-TcpPortAvailable -Port $pagePort -Purpose "Flow sender"
Assert-TcpPortAvailable -Port $mcpPort -Purpose "Remote MCP"

$browserJob = $null
$mcpProcess = $null
if (-not $NoBrowser) {
  $browserJob = Start-Job -ArgumentList $pageUrl -ScriptBlock {
    param($Url)
    for ($attempt = 0; $attempt -lt 80; $attempt++) {
      try {
        Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 1 | Out-Null
        Start-Process $Url
        return
      } catch {
        Start-Sleep -Milliseconds 250
      }
    }
  }
}

Push-Location $projectRoot
try {
  $env:PYTHONPATH = (Join-Path $projectRoot "src")
  Write-Host "Flow sender: $pageUrl"
  Write-Host "Remote MCP: http://127.0.0.1:$mcpPort/mcp"
  Write-Host "Create that remote MCP Connection in OpenTopia, then click Connect account."
  $mcpProcess = Start-Process -FilePath $pythonPath -ArgumentList @(
    "-m", "credit_review.mcp_server", "--transport", "streamable-http",
    "--oauth", "--host", "127.0.0.1", "--port", "$mcpPort"
  ) -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru
  Wait-RemoteMcp -Process $mcpProcess -Port $mcpPort
  & $pythonPath -m uvicorn credit_review.api:app --app-dir src --host 127.0.0.1 --port $pagePort
} finally {
  Pop-Location
  if ($mcpProcess -and -not $mcpProcess.HasExited) {
    Stop-Process -Id $mcpProcess.Id -Force -ErrorAction SilentlyContinue
  }
  if ($browserJob) {
    Stop-Job $browserJob -ErrorAction SilentlyContinue
    Remove-Job $browserJob -Force -ErrorAction SilentlyContinue
  }
}
