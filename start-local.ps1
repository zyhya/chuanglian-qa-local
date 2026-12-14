$ErrorActionPreference = 'Stop'

$projectRoot = $PSScriptRoot
$dataDirectory = Join-Path $projectRoot '.runtime'
$logDirectory = Join-Path $dataDirectory 'logs'
$pidFile = Join-Path $dataDirectory 'server.pid'
$stdoutLog = Join-Path $logDirectory 'server.stdout.log'
$stderrLog = Join-Path $logDirectory 'server.stderr.log'
$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
$url = 'http://127.0.0.1:5186/'

if (-not (Test-Path -LiteralPath $python)) {
    throw "Python 虚拟环境尚未安装，请检查 $python"
}

$existingResponse = $null
try {
    $existingResponse = Invoke-WebRequest -Uri $url -TimeoutSec 2 -UseBasicParsing
} catch {
}

if ($existingResponse -and $existingResponse.Content.Contains('<title>创联教育自动化测试平台</title>')) {
    Write-Output "平台已运行：$url"
    exit 0
}

New-Item -ItemType Directory -Path $logDirectory -Force | Out-Null
$env:CHUANGLIAN_DATA_DIR = $dataDirectory
if (-not $env:CHUANGLIAN_RUNNER_APP_SERVER) {
    $env:CHUANGLIAN_RUNNER_APP_SERVER = '1'
}
if (-not $env:CHUANGLIAN_RUNNER_REPAIR_TURN) {
    $env:CHUANGLIAN_RUNNER_REPAIR_TURN = '1'
}
$env:PYTHONUTF8 = '1'

$server = Start-Process -FilePath $python `
    -ArgumentList @('-m', 'uvicorn', 'backend.app:app', '--host', '127.0.0.1', '--port', '5186') `
    -WorkingDirectory $projectRoot `
    -RedirectStandardOutput $stdoutLog `
    -RedirectStandardError $stderrLog `
    -PassThru `
    -WindowStyle Hidden

$server.Id | Set-Content -LiteralPath $pidFile -Encoding ASCII

for ($attempt = 0; $attempt -lt 30; $attempt++) {
    Start-Sleep -Seconds 1

    if ($server.HasExited) {
        Remove-Item -LiteralPath $pidFile -Force -ErrorAction SilentlyContinue
        Get-Content -LiteralPath $stderrLog -ErrorAction SilentlyContinue
        throw "本地服务启动失败。查看日志：$stderrLog"
    }

    try {
        $response = Invoke-WebRequest -Uri $url -TimeoutSec 2 -UseBasicParsing
        if ($response.Content.Contains('<title>创联教育自动化测试平台</title>')) {
            Write-Output "平台已启动：$url"
            Write-Output '初始登录账号：admin，初始密码：123456'
            Write-Output "停止服务：powershell -ExecutionPolicy Bypass -File `"$projectRoot\stop-local.ps1`""
            exit 0
        }
    } catch {
    }
}

if (-not $server.HasExited) {
    Stop-Process -Id $server.Id -Force
}
Remove-Item -LiteralPath $pidFile -Force -ErrorAction SilentlyContinue
Get-Content -LiteralPath $stderrLog -ErrorAction SilentlyContinue
throw "服务启动后未能打开首页。查看日志：$stderrLog"
