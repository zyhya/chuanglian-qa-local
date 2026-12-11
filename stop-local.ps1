$ErrorActionPreference = 'Stop'

$projectRoot = $PSScriptRoot
$dataDirectory = Join-Path $projectRoot '.runtime'
$pidFile = Join-Path $dataDirectory 'server.pid'

if (Test-Path -LiteralPath $pidFile) {
    $serverId = [int](Get-Content -LiteralPath $pidFile -Raw).Trim()
    $server = Get-Process -Id $serverId -ErrorAction SilentlyContinue

    if ($server -and $server.ProcessName -eq 'python') {
        $serverPath = $server.Path
        if ($serverPath -eq (Join-Path $projectRoot '.venv\Scripts\python.exe')) {
            Stop-Process -Id $serverId
        }
    }

    Remove-Item -LiteralPath $pidFile -Force
}

Write-Output '本地服务已停止。'
