$ErrorActionPreference = "Stop"

$repoRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
$wslRepoRoot = "/mnt/" + $repoRoot.Path.Substring(0, 1).ToLower() + $repoRoot.Path.Substring(2).Replace("\", "/")

Write-Host "Starting Docker daemon in WSL Ubuntu..."
wsl -d Ubuntu -u root -- bash -lc "if ! docker info >/dev/null 2>&1; then mkdir -p /var/log /var/run; nohup dockerd --host=unix:///var/run/docker.sock > /var/log/dockerd.log 2>&1 & sleep 5; fi; docker info >/dev/null"

Write-Host "Starting Milvus standalone..."
wsl -d Ubuntu -u root -- bash -lc "cd '$wslRepoRoot' && docker compose -p credit-review-milvus -f docker-compose.milvus.yml up -d"

Write-Host "Waiting for Milvus health..."
wsl -d Ubuntu -u root -- bash -lc "for i in {1..30}; do if docker ps --filter name=milvus-standalone --format '{{.Status}}' | grep -q healthy; then exit 0; fi; sleep 5; done; docker logs --tail 120 milvus-standalone; exit 1"

Write-Host "Building Milvus RAG index..."
python (Join-Path $PSScriptRoot "build_milvus_index.py")

Write-Host "Milvus is ready at http://localhost:19530"
