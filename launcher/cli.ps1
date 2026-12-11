<#
智枢启动器 · 命令行版
====================
用法：
  .\启动智枢CLI.cmd status
  .\启动智枢CLI.cmd start
  .\启动智枢CLI.cmd stop
  .\启动智枢CLI.cmd restart
  .\启动智枢CLI.cmd check
  .\启动智枢CLI.cmd logs -Service 8000 -Lines 30
  .\启动智枢CLI.cmd open -Target public

也支持直接调用 PowerShell：
  pwsh -NoProfile -ExecutionPolicy Bypass -File .\launcher\cli.ps1 -Action status
#>

param(
    [ValidateSet('status', 'start', 'stop', 'restart', 'open', 'logs', 'check', 'help')]
    [string]$Action = 'status',

    [ValidateSet('local', 'public', 'settings', 'docs', 'forum', 'admin')]
    [string]$Target = 'local',

    [ValidateSet('all', '8000', '8001', 'frpc')]
    [string]$Service = 'all',

    [int]$Lines = 20,
    [int]$TimeoutSec = 30,
    [switch]$Json
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'core.ps1')

function Get-StateText {
    param([string]$Status)
    switch ($Status) {
        'healthy' { return '健康' }
        'unhealthy' { return '异常' }
        'stopped' { return '未运行' }
        'conflict' { return '端口冲突' }
        'unknown' { return '未知' }
        default { return $Status }
    }
}

function Write-StatusText {
    param($Status)

    Write-Host ''
    Write-Host '智枢启动器 · 服务状态' -ForegroundColor Cyan
    Write-Host ('生成时间  ' + $Status.generated_at) -ForegroundColor DarkGray
    if ($Status.python.ok) {
        Write-Host ('Python    ' + $Status.python.path + '  (' + $Status.python.version + ')') -ForegroundColor DarkGray
    } else {
        Write-Host 'Python    未找到可用的 Python 3.12 / uvicorn' -ForegroundColor Yellow
    }
    Write-Host ''

    foreach ($item in @($Status.services)) {
        $state = Get-StateText -Status $item.status
        $color = switch ($item.status) {
            'healthy' { 'Green' }
            'stopped' { 'DarkGray' }
            'conflict' { 'Red' }
            'unhealthy' { 'Yellow' }
            'unknown' { 'Yellow' }
            default { 'Gray' }
        }
        $pidText = if ($item.pid) { "PID $($item.pid)" } else { 'PID -' }
        Write-Host ('  {0,-12} {1,-8} {2,-18} {3}' -f $item.title, $state, $pidText, $item.detail) -ForegroundColor $color
    }

    Write-Host ''
    Write-Host ('本机  ' + $Status.urls.local) -ForegroundColor DarkGray
    Write-Host ('公网  ' + $Status.urls.public) -ForegroundColor DarkGray
    Write-Host ('管理台 ' + $Status.urls.admin) -ForegroundColor DarkGray
    Write-Host ''
}

function Write-ActionText {
    param($Result, [string]$Title)

    Write-Host ''
    Write-Host ('智枢启动器 · ' + $Title) -ForegroundColor Cyan
    foreach ($item in @($Result.services)) {
        $state = Get-StateText -Status $item.status
        $color = if ($item.status -eq 'failed' -or $item.status -eq 'conflict') { 'Red' } elseif ($item.status -eq 'started') { 'Green' } elseif ($item.status -eq 'skipped') { 'Yellow' } else { 'Gray' }
        Write-Host ('  {0,-8} {1,-8} {2}' -f $item.key, $state, $item.message) -ForegroundColor $color
    }
    Write-Host ''
    if ($Result.ok) { Write-Host $Result.message -ForegroundColor Green }
    else { Write-Host $Result.message -ForegroundColor Yellow }
    Write-Host ''
}

function Write-CheckText {
    param($Checks)

    Write-Host ''
    Write-Host '智枢启动器 · 启动前自检' -ForegroundColor Cyan
    foreach ($item in @($Checks.checks)) {
        $color = switch ($item.status) {
            'ok' { 'Green' }
            'warn' { 'Yellow' }
            'fail' { 'Red' }
            default { 'Gray' }
        }
        Write-Host ('  [{0,-4}] {1,-18} {2}' -f $item.status, $item.label, $item.message) -ForegroundColor $color
    }
    Write-Host ''
    if ($Checks.ok) { Write-Host '自检通过，可以启动。' -ForegroundColor Green }
    else { Write-Host ('存在阻塞项：' + (($Checks.blocking -join ', '))) -ForegroundColor Red }
    Write-Host ''
}

function Write-HelpText {
    Write-Host ''
    Write-Host '智枢启动器 · 命令行版' -ForegroundColor Cyan
    Write-Host '  status                 查看 8000 / 8001 / frpc 状态（默认）'
    Write-Host '  start                  启动全部（已在运行且健康的服务会跳过）'
    Write-Host '  stop                   停止本项目后端与 frpc；端口被别人占用时不误杀'
    Write-Host '  restart                先停止再启动'
    Write-Host '  check                  启动前自检'
    Write-Host '  logs  -Service 8000    查看启动器日志，支持 8000 / 8001 / frpc / all'
    Write-Host '  open  -Target public   打开 local / public / settings / docs / forum / admin'
    Write-Host ''
    Write-Host '参数：-Json 输出 JSON；-Lines N 指定日志行数；-TimeoutSec N 指定启动等待秒数。'
    Write-Host ''
}

$result = $null
$exitCode = 0
try {
    switch ($Action) {
        'status' {
            $result = Get-LauncherStatus
            if ($Json) { $result | ConvertTo-Json -Depth 8 }
            else { Write-StatusText -Status $result }
            if (-not $result.ok) { $exitCode = 1 }
        }
        'start' {
            $result = Start-All -TimeoutSec $TimeoutSec
            if ($Json) { $result | ConvertTo-Json -Depth 8 }
            else { Write-ActionText -Result $result -Title '启动' }
            if (-not $result.ok) { $exitCode = 1 }
        }
        'stop' {
            $result = Stop-All
            if ($Json) { $result | ConvertTo-Json -Depth 8 }
            else { Write-ActionText -Result $result -Title '停止' }
            if (-not $result.ok) { $exitCode = 1 }
        }
        'restart' {
            $result = Restart-All -TimeoutSec $TimeoutSec
            if ($Json) { $result | ConvertTo-Json -Depth 8 }
            else { Write-ActionText -Result $result -Title '重启' }
            if (-not $result.ok) { $exitCode = 1 }
        }
        'check' {
            $result = Get-Preflight
            if ($Json) { $result | ConvertTo-Json -Depth 8 }
            else { Write-CheckText -Checks $result }
            if (-not $result.ok) { $exitCode = 1 }
        }
        'logs' {
            $entries = Get-LauncherLog -Service $Service -Lines $Lines
            $result = [pscustomobject]@{ ok = $true; action = 'logs'; service = $Service; entries = @($entries) }
            if ($Json) { $result | ConvertTo-Json -Depth 8 }
            else {
                Write-Host ''
                Write-Host ('智枢启动器 · 日志（' + $Service + '）') -ForegroundColor Cyan
                if ($entries.Count -eq 0) { Write-Host '  （暂无日志）' -ForegroundColor DarkGray }
                foreach ($entry in @($entries)) { Write-Host ('  [' + $entry.service + '] ' + $entry.line) }
                Write-Host ''
            }
        }
        'open' {
            $result = Open-LauncherUrl -Target $Target
            if ($Json) { $result | ConvertTo-Json -Depth 8 }
            else { Write-Host ('已打开：' + $result.url) -ForegroundColor Green }
        }
        'help' {
            Write-HelpText
        }
        default {
            Write-HelpText
        }
    }
} catch {
    $exitCode = 1
    $result = [pscustomobject]@{
        ok      = $false
        action  = $Action
        error   = $_.Exception.Message
    }
    if ($Json) { $result | ConvertTo-Json -Depth 6 }
    else {
        Write-Host ''
        Write-Host ('操作失败：' + $_.Exception.Message) -ForegroundColor Red
        Write-Host ''
    }
}

if ($exitCode -ne 0 -and $Action -eq 'status' -and -not $Json) {
    Write-Host '提示：可执行 .\启动智枢CLI.cmd start 启动缺失服务。' -ForegroundColor DarkGray
}
exit $exitCode
