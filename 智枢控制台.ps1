<#
智枢 Nexus AI · PowerShell 图形化控制台
================================================

双击根目录的“智枢控制台.lnk”，或在 PowerShell 中执行：
    powershell -NoProfile -ExecutionPolicy Bypass -File .\智枢控制台.ps1

无界面调用（后端 / 运维）：
    powershell -NoProfile -ExecutionPolicy Bypass `
      -File .\智枢控制台.ps1 -Headless -Action SelfCheck -AsJson

设计约束：
- 8000 是 TLS 公网入口，健康检查必须忽略本机自签名证书；
- 8001 是本机明文入口；
- 启动/重启前先自检；单点失败不能拖垮另一个后端；
- 端口有监听但健康检查失败时视为未知占用，不自动结束；
- frpc 是可选组件，缺失只跳过，不影响本机入口。
#>

param(
    [switch]$Headless,
    [ValidateSet('Status', 'Preflight', 'SelfCheck', 'Start', 'Restart', 'Stop')]
    [string]$Action = 'Status',
    [switch]$AsJson,
    [string]$ProgressFile = '',
    [switch]$SmokeTest
)

$ErrorActionPreference = 'Stop'
$ScriptPath = $MyInvocation.MyCommand.Path
$Root = Split-Path -Parent $ScriptPath
Set-Location -LiteralPath $Root

$Backend = Join-Path $Root 'ai-backend'
$Logs = Join-Path $Root 'logs'
$EnvFile = Join-Path $Backend '.env'
$DataDir = Join-Path $Backend 'data'
$FrpcDir = Join-Path $Root 'FRP\ChmlFrp-0.70.1_261101_windows_amd64\ChmlFrp-0.70.1_261101_windows_amd64'
$FrpcExe = Join-Path $FrpcDir 'frpc.exe'
$FrpcToml = Join-Path $FrpcDir 'frpc.toml'
$TlsCert = Join-Path $Root '.nginx\certs\zhishu.fullchain.pem'
$TlsKey = Join-Path $Root '.nginx\certs\zhishu.key'
$LocalUrl = 'http://127.0.0.1:8001/'
$PublicUrl = 'https://zhishu.owo.lat/'
$RestartLog = Join-Path $Logs 'launcher-restart.log'
$PublicUrlTrimmed = $PublicUrl.TrimEnd('/')

$script:ActionLog = New-Object System.Collections.Generic.List[string]
$script:ProgressFile = $ProgressFile
$script:JsonMode = [bool]$AsJson
$script:PythonPath = $null
$script:PythonVersion = $null
$script:NetstatCache = [pscustomobject]@{ At = [datetime]::MinValue; Lines = @() }

# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
function Write-ActionLog {
    param([string]$Message)

    if ($null -eq $Message) { return }
    $stamp = Get-Date -Format 'HH:mm:ss'
    $line = "[$stamp] $Message"
    $script:ActionLog.Add($line) | Out-Null

    if ($script:JsonMode) {
        try { [Console]::Error.WriteLine($line) } catch {}
    }

    if ($script:ProgressFile) {
        try {
            [System.IO.File]::AppendAllText(
                $script:ProgressFile,
                $line + [Environment]::NewLine,
                (New-Object System.Text.UTF8Encoding($false))
            )
        } catch {
            # 进度文件只是 UI 辅助；写不了不能影响主流程
        }
    }
}

function Get-ErrorText {
    param($ErrorRecord)

    if ($null -eq $ErrorRecord) { return '未知错误' }
    try {
        $message = $ErrorRecord.Exception.Message
        if ($message) { return [string]$message }
        return (($ErrorRecord | Out-String).Trim())
    } catch {
        return '未知错误'
    }
}

function New-Check {
    param(
        [string]$Key,
        [string]$Label,
        [string]$Status,
        [string]$Detail,
        [bool]$Required = $false,
        [string]$Hint = ''
    )

    return [pscustomobject]@{
        key      = $Key
        label    = $Label
        status   = $Status
        detail   = $Detail
        required = $Required
        hint     = $Hint
    }
}

# ---------------------------------------------------------------------------
# Python 解析
# ---------------------------------------------------------------------------
function Test-PythonModule {
    param(
        [string]$Exe,
        [string]$Module
    )

    try {
        $null = & $Exe -c "import $Module" 2>&1
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    }
}

function Get-PythonCandidates {
    $candidates = New-Object System.Collections.Generic.List[string]

    if ($env:NEXUS_PYTHON) {
        $candidates.Add($env:NEXUS_PYTHON) | Out-Null
    }

    $py = Get-Command py -ErrorAction SilentlyContinue
    if ($py) {
        try {
            $out = & $py.Source -3.12 -c "import sys;print(sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $out) {
                $candidates.Add(([string]$out).Trim()) | Out-Null
            }
        } catch {
            # 没有 py launcher 或没有 3.12，继续看其它候选
        }
    }

    $localAppData = [Environment]::GetFolderPath('LocalApplicationData')
    if ($localAppData) {
        $candidates.Add((Join-Path $localAppData 'Programs\Python\Python312\python.exe')) | Out-Null
    }
    $candidates.Add('C:\Python312\python.exe') | Out-Null
    $candidates.Add('C:\Program Files\Python312\python.exe') | Out-Null

    foreach ($name in @('python', 'python3')) {
        $found = Get-Command $name -ErrorAction SilentlyContinue
        if ($found -and $found.Source) {
            $candidates.Add($found.Source) | Out-Null
        }
    }

    return @($candidates)
}

function Resolve-Python {
    if ($script:PythonPath) { return $script:PythonPath }

    $tried = New-Object System.Collections.Generic.List[string]
    foreach ($candidate in @(Get-PythonCandidates)) {
        if ([string]::IsNullOrWhiteSpace($candidate)) { continue }
        if (-not (Test-Path -LiteralPath $candidate)) { continue }
        if ($tried.Contains($candidate)) { continue }
        $tried.Add($candidate) | Out-Null
        if (Test-PythonModule -Exe $candidate -Module 'uvicorn') {
            $script:PythonPath = $candidate
            return $candidate
        }
    }

    $detail = if ($tried.Count -gt 0) { $tried -join "`n  " } else { '（无可用候选）' }
    throw ("找不到装了 uvicorn 的 Python 3.12。已尝试：`n  " + $detail + "`n修复：py -3.12 -m pip install -r ai-backend/requirements.txt，或设置环境变量 NEXUS_PYTHON")
}

function Get-PythonVersion {
    param([string]$Python)

    try {
        $out = & $Python -c "import sys;print(sys.version.split()[0])" 2>$null
        if ($LASTEXITCODE -eq 0 -and $out) { return ([string]$out).Trim() }
    } catch {
        # 版本读不到不影响启动，只影响展示
    }
    return 'unknown'
}

# ---------------------------------------------------------------------------
# 端口 / 进程
# ---------------------------------------------------------------------------
function Test-PortOpen {
    param([int]$Port)

    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $result = $client.BeginConnect('127.0.0.1', $Port, $null, $null)
        if (-not $result.AsyncWaitHandle.WaitOne(700)) { return $false }
        $client.EndConnect($result)
        return $true
    } catch {
        return $false
    } finally {
        $client.Close()
    }
}

function Get-NetstatLines {
    param([double]$TtlSeconds = 1.5, [switch]$Fresh)

    $now = Get-Date
    if (-not $Fresh -and (($now - $script:NetstatCache.At).TotalSeconds -lt $TtlSeconds)) {
        return @($script:NetstatCache.Lines)
    }

    try {
        $lines = @(& netstat -ano 2>$null)
    } catch {
        $lines = @()
    }
    $script:NetstatCache = [pscustomobject]@{ At = $now; Lines = $lines }
    return @($lines)
}

function Get-ListenerPids {
    param([int]$Port, [switch]$Fresh)

    $pids = New-Object System.Collections.Generic.List[int]
    $pattern = '^\s*TCP\s+\S+:' + $Port + '\s+\S+\s+LISTENING\s+(\d+)'

    foreach ($line in @(Get-NetstatLines -Fresh:$Fresh)) {
        if ($line -match $pattern) {
            $value = 0
            if ([int]::TryParse($Matches[1], [ref]$value)) {
                if (-not $pids.Contains($value)) { $pids.Add($value) | Out-Null }
            }
        }
    }
    return @($pids)
}

function Get-FrpcPids {
    $items = @(Get-Process -Name frpc -ErrorAction SilentlyContinue)
    return @($items | ForEach-Object { [int]$_.Id })
}

# ---------------------------------------------------------------------------
# HTTP / 健康检查
# ---------------------------------------------------------------------------
# HttpWebRequest 的证书校验回调运行在 .NET 线程上，该线程没有 PowerShell
# Runspace；若回调写成 scriptblock，会抛 “There is no Runspace available…”，
# 导致 8000 的 HTTPS 自检被误判为连接失败。这里改用静态 .NET 方法。
if (-not ('NexusTlsBypass' -as [type])) {
    Add-Type -TypeDefinition @'
using System.Net.Security;
using System.Security.Cryptography.X509Certificates;
public static class NexusTlsBypass {
    public static RemoteCertificateValidationCallback Create() {
        return (sender, cert, chain, errors) => true;
    }
}
'@
}

function Invoke-HttpGet {
    param(
        [string]$Url,
        [int]$TimeoutSec = 4,
        [switch]$IgnoreTls
    )

    $previousCallback = [System.Net.ServicePointManager]::ServerCertificateValidationCallback
    if ($IgnoreTls) {
        [System.Net.ServicePointManager]::ServerCertificateValidationCallback = [NexusTlsBypass]::Create()
    }

    $watch = [System.Diagnostics.Stopwatch]::StartNew()
    $status = $null
    $body = ''
    $errorText = ''

    try {
        $request = [System.Net.HttpWebRequest]::Create($Url)
        $request.Method = 'GET'
        $request.Timeout = $TimeoutSec * 1000
        $request.ReadWriteTimeout = $TimeoutSec * 1000
        $request.UserAgent = 'NexusPowerShellLauncher/1.0'

        $response = $null
        try {
            $response = $request.GetResponse()
        } catch [System.Net.WebException] {
            $response = $_.Exception.Response
            if ($null -eq $response) { throw }
            $errorText = 'HTTP ' + [int]$response.StatusCode
        }

        $status = [int]$response.StatusCode
        $stream = $response.GetResponseStream()
        $reader = New-Object System.IO.StreamReader($stream)
        $body = $reader.ReadToEnd()
        $reader.Dispose()
        $response.Dispose()
    } catch {
        if (-not $errorText) { $errorText = Get-ErrorText $_ }
    } finally {
        $watch.Stop()
        if ($IgnoreTls) {
            [System.Net.ServicePointManager]::ServerCertificateValidationCallback = $previousCallback
        }
    }

    return [pscustomobject]@{
        Ok     = ($null -ne $status -and $status -ge 200 -and $status -lt 300)
        Status = $status
        Ms     = [int]$watch.ElapsedMilliseconds
        Body   = $body
        Error  = $errorText
    }
}

function Get-HealthUrl {
    param([string]$Key)

    if ($Key -eq '8000') { return 'https://127.0.0.1:8000/health' }
    if ($Key -eq '8001') { return 'http://127.0.0.1:8001/health' }
    return ($PublicUrlTrimmed + '/health')
}

function Get-HealthDetailUrl {
    param([string]$Key)

    if ($Key -eq '8000') { return 'https://127.0.0.1:8000/v1/health/detail' }
    if ($Key -eq '8001') { return 'http://127.0.0.1:8001/v1/health/detail' }
    return ($PublicUrlTrimmed + '/v1/health/detail')
}

function Check-Health {
    param(
        [string]$Key,
        [int]$TimeoutSec = 4
    )

    $result = Invoke-HttpGet -Url (Get-HealthUrl $Key) -TimeoutSec $TimeoutSec -IgnoreTls:($Key -eq '8000')
    return [pscustomobject]@{
        Ok     = $result.Ok
        Status = $result.Status
        Ms     = $result.Ms
        Error  = $result.Error
    }
}

function Wait-Health {
    param(
        [string]$Key,
        [int]$TimeoutSec = 90
    )

    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    while ((Get-Date) -lt $deadline) {
        if ((Check-Health -Key $Key -TimeoutSec 3).Ok) { return $true }
        Start-Sleep -Milliseconds 1200
    }
    return $false
}

function Check-HealthDetail {
    param(
        [string]$Key = '8001',
        [int]$TimeoutSec = 8
    )

    $raw = Invoke-HttpGet -Url (Get-HealthDetailUrl $Key) -TimeoutSec $TimeoutSec -IgnoreTls:($Key -eq '8000')
    $data = $null
    $jsonError = ''
    if ($raw.Body) {
        try {
            $data = $raw.Body | ConvertFrom-Json
        } catch {
            $jsonError = '响应不是合法 JSON'
        }
    }

    $ok = $false
    if ($null -ne $raw.Status -and $raw.Status -lt 400 -and $null -ne $data -and $data.status -eq 'ok') {
        $ok = $true
    }

    $errorText = $raw.Error
    if (-not $ok) {
        if ($jsonError) { $errorText = $jsonError }
        elseif ($null -ne $data) { $errorText = 'status=' + [string]$data.status }
        elseif (-not $errorText) { $errorText = '没有返回数据' }
    }

    return [pscustomobject]@{
        Ok     = $ok
        Status = $raw.Status
        Ms     = $raw.Ms
        Data   = $data
        Error  = $errorText
    }
}

function Get-CertInfo {
    $result = [pscustomobject]@{
        Exists   = (Test-Path -LiteralPath $TlsCert)
        DaysLeft = $null
        NotAfter = ''
    }
    if (-not $result.Exists) { return $result }

    try {
        $certObject = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2($TlsCert)
        $result.NotAfter = $certObject.NotAfter.ToString('yyyy-MM-dd')
        $result.DaysLeft = [int](($certObject.NotAfter - (Get-Date)).TotalDays)
        $certObject.Dispose()
    } catch {
        # PEM 链在部分 .NET Framework 版本上无法直接解析；GUI 只显示“证书已找到”
    }
    return $result
}

# ---------------------------------------------------------------------------
# 启动前自检
# ---------------------------------------------------------------------------
function Get-EnvKeyInfo {
    $missing = New-Object System.Collections.Generic.List[string]
    $placeholders = New-Object System.Collections.Generic.List[string]

    $values = @{}
    try {
        $lines = Get-Content -LiteralPath $EnvFile -Encoding UTF8 -ErrorAction Stop
        foreach ($raw in $lines) {
            $line = $raw.Trim()
            if (-not $line -or $line.StartsWith('#') -or -not $line.Contains('=')) { continue }
            $name, $value = $line.Split('=', 2)
            $name = $name.Trim()
            $value = $value.Trim().Trim('"').Trim("'")
            $values[$name] = $value
        }
    } catch {
        return [pscustomobject]@{ Missing = @('（无法读取 .env）'); Placeholders = @() }
    }

    foreach ($name in @('ARCHIVE_MASTER_KEY', 'STORAGE_MASTER_KEY', 'JWT_SECRET')) {
        $value = [string]$values[$name]
        if (-not $value) {
            $missing.Add($name) | Out-Null
        } elseif ($value.StartsWith('<') -or $value.StartsWith('YOUR') -or $value.ToLowerInvariant() -in @('changeme', 'change-me')) {
            $placeholders.Add($name) | Out-Null
        }
    }

    return [pscustomobject]@{ Missing = @($missing); Placeholders = @($placeholders) }
}

function Invoke-Preflight {
    $checks = New-Object System.Collections.Generic.List[object]
    $pythonOk = $false
    $pythonPath = ''

    # 1) Python 运行时：硬阻断
    try {
        $pythonPath = Resolve-Python
        $version = Get-PythonVersion -Python $pythonPath
        $checks.Add((New-Check 'python' 'Python 运行时' 'ok' ("Python " + $version) $true)) | Out-Null
        $pythonOk = $true
    } catch {
        $checks.Add((New-Check 'python' 'Python 运行时' 'fail' (Get-ErrorText $_) $true `
            '安装 Python 3.12 后执行：py -3.12 -m pip install -r ai-backend/requirements.txt')) | Out-Null
    }

    # 2) 后端文件
    $missingFiles = New-Object System.Collections.Generic.List[string]
    foreach ($path in @((Join-Path $Backend 'api_gateway.py'), (Join-Path $Backend 'requirements.txt'))) {
        if (-not (Test-Path -LiteralPath $path)) {
            $missingFiles.Add($path.Replace($Root + '\', '')) | Out-Null
        }
    }
    if ($missingFiles.Count -gt 0) {
        $checks.Add((New-Check 'backend_files' '后端文件' 'fail' ('缺少：' + ($missingFiles -join ', ')) $true '确认仓库完整，或重新拉取项目。')) | Out-Null
    } else {
        $checks.Add((New-Check 'backend_files' '后端文件' 'ok' 'api_gateway.py / requirements.txt 已找到' $true)) | Out-Null
    }

    # 3) 基础依赖
    if ($pythonOk) {
        $fastapiOk = Test-PythonModule -Exe $pythonPath -Module 'fastapi'
        $uvicornOk = Test-PythonModule -Exe $pythonPath -Module 'uvicorn'
        if ($fastapiOk -and $uvicornOk) {
            $checks.Add((New-Check 'backend_deps' '后端依赖' 'ok' 'FastAPI / uvicorn 可导入' $true)) | Out-Null
        } else {
            $checks.Add((New-Check 'backend_deps' '后端依赖' 'fail' 'FastAPI 或 uvicorn 无法导入' $true `
                'py -3.12 -m pip install -r ai-backend/requirements.txt')) | Out-Null
        }

        if (Test-PythonModule -Exe $pythonPath -Module 'sqlalchemy') {
            $checks.Add((New-Check 'sqlalchemy' 'SQLAlchemy' 'ok' '已安装，数据层可用')) | Out-Null
        } else {
            $checks.Add((New-Check 'sqlalchemy' 'SQLAlchemy' 'warn' '未安装；本地源码运行可能无法导入数据层' $false `
                'py -3.12 -m pip install "SQLAlchemy>=2.0,<3"')) | Out-Null
        }
    }

    # 4) 环境配置：缺失只告警
    if (Test-Path -LiteralPath $EnvFile) {
        $checks.Add((New-Check 'env' '环境配置' 'ok' 'ai-backend/.env 已找到')) | Out-Null
        $envInfo = Get-EnvKeyInfo
        if ($envInfo.Missing.Count -gt 0 -or $envInfo.Placeholders.Count -gt 0) {
            $bits = New-Object System.Collections.Generic.List[string]
            if ($envInfo.Missing.Count -gt 0) { $bits.Add('缺少 ' + ($envInfo.Missing -join ', ')) | Out-Null }
            if ($envInfo.Placeholders.Count -gt 0) { $bits.Add('仍是占位符 ' + ($envInfo.Placeholders -join ', ')) | Out-Null }
            $checks.Add((New-Check 'env_keys' '主密钥' 'warn' ($bits -join '；') $false `
                '复制 ai-backend\.env.example 后填写 64 位 hex；不要提交 .env。')) | Out-Null
        } else {
            $checks.Add((New-Check 'env_keys' '主密钥' 'ok' 'ARCHIVE / STORAGE / JWT 均已配置')) | Out-Null
        }
    } else {
        $checks.Add((New-Check 'env' '环境配置' 'warn' '缺少 ai-backend/.env' $false `
            'Copy-Item ai-backend\.env.example ai-backend\.env，再填写主密钥。')) | Out-Null
    }

    # 5) 日志目录：硬阻断
    $logsOk = $false
    try {
        New-Item -ItemType Directory -Force -Path $Logs | Out-Null
        $probe = Join-Path $Logs ('.write-test-' + $PID)
        [System.IO.File]::WriteAllText($probe, 'ok')
        Remove-Item -LiteralPath $probe -Force
        $logsOk = $true
    } catch {
        $logsOk = $false
    }
    if ($logsOk) {
        $checks.Add((New-Check 'logs' '日志目录' 'ok' $Logs $true)) | Out-Null
    } else {
        $checks.Add((New-Check 'logs' '日志目录' 'fail' '无法创建或写入 logs/' $true `
            '检查目录权限，或把项目移到当前用户可写的位置。')) | Out-Null
    }

    # 6) TLS：只影响 8000
    if ((Test-Path -LiteralPath $TlsCert) -and (Test-Path -LiteralPath $TlsKey)) {
        $checks.Add((New-Check 'tls' 'TLS 证书' 'ok' '8000 证书与私钥已找到')) | Out-Null
    } else {
        $checks.Add((New-Check 'tls' 'TLS 证书' 'warn' '缺少 .nginx/certs/ 证书或私钥；8000 公网入口将无法启动' $false `
            '把 zhishu.fullchain.pem / zhishu.key 放入 .nginx/certs/。')) | Out-Null
    }

    # 7) frpc：可选
    if ((Test-Path -LiteralPath $FrpcExe) -and (Test-Path -LiteralPath $FrpcToml)) {
        $checks.Add((New-Check 'frpc' '内网隧道' 'ok' 'frpc.exe / frpc.toml 已找到')) | Out-Null
    } else {
        $checks.Add((New-Check 'frpc' '内网隧道' 'warn' '缺少 frpc.exe 或 frpc.toml；公网隧道不会启动' $false `
            '把 chmlfrp 客户端与配置放入 FRP/；本机 8001 仍可用。')) | Out-Null
    }

    # 8) 端口：有监听但健康失败时，不自动杀
    foreach ($port in @(8000, 8001)) {
        $pids = @(Get-ListenerPids -Port $port -Fresh)
        if ($pids.Count -eq 0) {
            $checks.Add((New-Check ('port_' + $port) ('端口 ' + $port) 'ok' '端口空闲')) | Out-Null
            continue
        }

        $health = Check-Health -Key ([string]$port) -TimeoutSec 2
        $pidText = ($pids | Sort-Object | ForEach-Object { [string]$_ }) -join '/'
        if ($health.Ok) {
            $checks.Add((New-Check ('port_' + $port) ('端口 ' + $port) 'ok' ("已有健康实例（PID $pidText，$($health.Ms)ms）"))) | Out-Null
        } else {
            $checks.Add((New-Check ('port_' + $port) ('端口 ' + $port) 'warn' ("端口被 PID $pidText 占用，但健康检查失败") $false `
                '启动器不会自动结束未知进程；请先在任务管理器确认 PID，或点「全部停止」后重试。')) | Out-Null
        }
    }

    # 9) 数据目录
    if (Test-Path -LiteralPath $DataDir) {
        $checks.Add((New-Check 'data' '数据目录' 'ok' 'ai-backend/data 已找到')) | Out-Null
    } else {
        $checks.Add((New-Check 'data' '数据目录' 'warn' 'ai-backend/data 不存在，首次启动会自动创建')) | Out-Null
    }

    return $checks.ToArray()
}

function Invoke-SelfCheck {
    $checks = @(Invoke-Preflight)
    $live = @{}

    foreach ($pair in @(@('8000', 8000), @('8001', 8001))) {
        $key = $pair[0]
        $port = [int]$pair[1]
        if (Test-PortOpen -Port $port) {
            $live[$key] = Check-Health -Key $key -TimeoutSec 4
        } else {
            $live[$key] = [pscustomobject]@{ Ok = $false; Status = $null; Ms = $null; Error = '未运行' }
        }
    }

    $detail = [pscustomobject]@{ Ok = $false; Status = $null; Ms = $null; Data = @{}; Error = '未运行' }
    if (Test-PortOpen -Port 8001) {
        $detail = Check-HealthDetail -Key '8001' -TimeoutSec 8
    }

    foreach ($item in $checks) {
        Write-ActionLog (Format-Check $item)
    }

    foreach ($key in @('8000', '8001')) {
        $item = $live[$key]
        if ($item.Ok) {
            Write-ActionLog ("● $key 健康 $($item.Status) · $($item.Ms)ms")
        } else {
            Write-ActionLog ("○ $key 不可达：$($item.Error)")
        }
    }

    $data = $detail.Data
    if ($data -and $data.components) {
        foreach ($component in $data.components.PSObject.Properties) {
            $name = $component.Name
            $item = $component.Value
            $icon = '?'
            if ($item.status -eq 'up') { $icon = '●' }
            elseif ($item.status -eq 'down') { $icon = '○' }
            elseif ($item.status -eq 'unconfigured') { $icon = '–' }
            $latency = '—'
            if ($null -ne $item.latency_ms) { $latency = ([string]$item.latency_ms) + 'ms' }
            $detailText = [string]$item.detail
            if ($detailText.Length -gt 60) { $detailText = $detailText.Substring(0, 60) }
            Write-ActionLog ("$icon $name · $($item.status) · $latency · $detailText")
        }
    } elseif ($detail.Error) {
        Write-ActionLog ("○ 组件体检：$($detail.Error)")
    }

    $counts = @{ ok = 0; warn = 0; fail = 0; skip = 0 }
    foreach ($item in $checks) {
        if ($counts.ContainsKey($item.status)) { $counts[$item.status]++ } else { $counts[$item.status] = 1 }
    }
    $blocking = @($checks | Where-Object { $_.required -and $_.status -eq 'fail' })

    $ok = ($blocking.Count -eq 0)
    if ($ok) {
        $message = "自检完成：ok $($counts['ok']) / warn $($counts['warn']) / fail $($counts['fail'])"
    } else {
        $message = "自检未通过：$($blocking.Count) 项阻断（ok $($counts['ok']) / warn $($counts['warn']) / fail $($counts['fail'])）"
    }
    Write-ActionLog $message

    return [pscustomobject]@{
        ok       = $ok
        action   = 'SelfCheck'
        counts   = $counts
        checks   = @($checks)
        live     = $live
        detail   = $detail
        blocking = @($blocking)
        message  = $message
        logs     = @($script:ActionLog)
        time     = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')
    }
}

function Format-Check {
    param($Item)

    $icon = '?'
    if ($Item.status -eq 'ok') { $icon = '●' }
    elseif ($Item.status -eq 'warn') { $icon = '○' }
    elseif ($Item.status -eq 'fail') { $icon = '✕' }
    elseif ($Item.status -eq 'skip') { $icon = '–' }

    $line = "$icon $($Item.label)：$($Item.detail)"
    if ($Item.hint -and $Item.status -ne 'ok') { $line += " ｜ 建议：$($Item.hint)" }
    return $line
}

# ---------------------------------------------------------------------------
# 启动 / 停止
# ---------------------------------------------------------------------------
function Start-DetachedCommand {
    param(
        [string]$FilePath,
        [string]$Arguments,
        [string]$WorkingDirectory,
        [string]$OutPath,
        [string]$ErrPath
    )

    # cmd 的 start /b 会先创建一个完全脱离当前 PowerShell 管道的子进程，
    # 再把 stdout/stderr 重定向到文件；避免 uvicorn 持有父进程管道导致 CLI 不返回。
    $inner = '"' + $FilePath + '" ' + $Arguments + ' > "' + $OutPath + '" 2> "' + $ErrPath + '"'
    $cmdLine = '/c start "" /b ' + $inner
    $cmdExe = $env:ComSpec
    if (-not $cmdExe) { $cmdExe = 'cmd.exe' }
    Start-Process -FilePath $cmdExe -ArgumentList $cmdLine `
        -WorkingDirectory $WorkingDirectory -WindowStyle Hidden -PassThru -ErrorAction Stop | Out-Null
}

function Start-Backend {
    param(
        [int]$Port,
        [bool]$Tls,
        [bool]$Prewarm
    )

    $python = Resolve-Python
    if ($Tls -and ((-not (Test-Path -LiteralPath $TlsCert)) -or (-not (Test-Path -LiteralPath $TlsKey)))) {
        throw "缺 TLS 证书，无法启动 8000：$TlsCert / $TlsKey"
    }

    New-Item -ItemType Directory -Force -Path $Logs | Out-Null

    $outName = 'backend-local.out'
    $errName = 'backend-local.err'
    if ($Port -eq 8000) {
        $outName = 'backend-8000.out'
        $errName = 'backend-8000.err'
    }
    $outPath = Join-Path $Logs $outName
    $errPath = Join-Path $Logs $errName

    $hostAddress = '127.0.0.1'
    if ($Tls) { $hostAddress = '0.0.0.0' }

    $argString = "-m uvicorn api_gateway:app --host $hostAddress --port $Port --workers 1"
    if ($Tls) {
        $argString += " --ssl-keyfile `"$TlsKey`" --ssl-certfile `"$TlsCert`""
    }

    $oldPrewarm = $env:PAST_MEMORY_PREWARM
    $oldUnbuffered = $env:PYTHONUNBUFFERED
    try {
        if ($Prewarm) { $env:PAST_MEMORY_PREWARM = '1' } else { $env:PAST_MEMORY_PREWARM = '0' }
        $env:PYTHONUNBUFFERED = '1'
        Start-DetachedCommand -FilePath $python -Arguments $argString `
            -WorkingDirectory $Backend -OutPath $outPath -ErrPath $errPath
    } finally {
        if ($null -eq $oldPrewarm) { Remove-Item Env:PAST_MEMORY_PREWARM -ErrorAction SilentlyContinue }
        else { $env:PAST_MEMORY_PREWARM = $oldPrewarm }
        if ($null -eq $oldUnbuffered) { Remove-Item Env:PYTHONUNBUFFERED -ErrorAction SilentlyContinue }
        else { $env:PYTHONUNBUFFERED = $oldUnbuffered }
    }

    # start /b 不返回子进程 PID，等端口监听后回查真实 PID。
    $deadline = (Get-Date).AddSeconds(4)
    while ((Get-Date) -lt $deadline) {
        $pids = @(Get-ListenerPids -Port $Port -Fresh)
        if ($pids.Count -gt 0) { return [int]$pids[0] }
        Start-Sleep -Milliseconds 250
    }
    return 0
}

function Start-Frpc {
    if ((-not (Test-Path -LiteralPath $FrpcExe)) -or (-not (Test-Path -LiteralPath $FrpcToml))) {
        return $null
    }

    New-Item -ItemType Directory -Force -Path $Logs | Out-Null
    $outPath = Join-Path $Logs 'frpc.out'
    $errPath = Join-Path $Logs 'frpc.err'
    Start-DetachedCommand -FilePath $FrpcExe -Arguments '-c "frpc.toml"' `
        -WorkingDirectory $FrpcDir -OutPath $outPath -ErrPath $errPath
    Start-Sleep -Milliseconds 500
    $pids = @(Get-FrpcPids)
    if ($pids.Count -gt 0) { return [int]$pids[0] }
    return 0
}

function Stop-Port {
    param([int]$Port)

    $stopped = New-Object System.Collections.Generic.List[int]
    foreach ($processId in @(Get-ListenerPids -Port $Port -Fresh)) {
        try {
            Stop-Process -Id $processId -Force -ErrorAction Stop
            $stopped.Add($processId) | Out-Null
            Write-ActionLog "停止占用 $Port 的进程 $processId"
        } catch {
            Write-ActionLog "停止 $Port 的进程 $processId 失败：$(Get-ErrorText $_)"
        }
    }
    return @($stopped)
}

function Stop-Frpc {
    $stopped = New-Object System.Collections.Generic.List[int]
    foreach ($processId in @(Get-FrpcPids)) {
        try {
            Stop-Process -Id $processId -Force -ErrorAction Stop
            $stopped.Add($processId) | Out-Null
            Write-ActionLog "停止隧道进程 $processId"
        } catch {
            Write-ActionLog "停止隧道进程 $processId 失败：$(Get-ErrorText $_)"
        }
    }
    return @($stopped)
}

function Invoke-StopAll {
    $stopped = New-Object System.Collections.Generic.List[int]
    foreach ($processId in @(Stop-Port -Port 8000)) { $stopped.Add($processId) | Out-Null }
    foreach ($processId in @(Stop-Port -Port 8001)) { $stopped.Add($processId) | Out-Null }
    foreach ($processId in @(Stop-Frpc)) { $stopped.Add($processId) | Out-Null }
    Write-ActionLog '后端与隧道已全部停止'
    return [pscustomobject]@{
        ok      = $true
        action  = 'Stop'
        stopped = @($stopped)
        message = '已停止后端与隧道'
        logs    = @($script:ActionLog)
        time    = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')
    }
}

function Set-ServiceResult {
    param(
        [hashtable]$Results,
        [string]$Key,
        [string]$Status,
        $ProcessId = $null,
        [string]$ErrorText = '',
        [bool]$Optional = $false
    )

    $Results[$Key] = [pscustomobject]@{
        status   = $Status
        pid      = $ProcessId
        error    = $ErrorText
        optional = $Optional
    }
}

function Invoke-EnsureBackend {
    param(
        [int]$Port,
        [bool]$Tls,
        [bool]$Prewarm,
        [int]$TimeoutSec,
        [hashtable]$Results
    )

    $key = [string]$Port
    if (Test-PortOpen -Port $Port) {
        $existingPids = @(Get-ListenerPids -Port $Port -Fresh)
        $existingPid = $null
        if ($existingPids.Count -gt 0) { $existingPid = $existingPids[0] }
        if (Wait-Health -Key $key -TimeoutSec 8) {
            Write-ActionLog "$Port 已在运行且健康，跳过"
            Set-ServiceResult -Results $Results -Key $key -Status 'running' -ProcessId $existingPid
        } else {
            Write-ActionLog "$Port 端口被占用，但健康检查失败；不杀未知进程"
            Set-ServiceResult -Results $Results -Key $key -Status 'failed' `
                -ProcessId $existingPid -ErrorText "$Port 端口被其他进程占用且健康检查失败"
        }
        return
    }

    try {
        $childId = Start-Backend -Port $Port -Tls $Tls -Prewarm $Prewarm
    } catch {
        Write-ActionLog "$Port 启动失败：$(Get-ErrorText $_)"
        Set-ServiceResult -Results $Results -Key $key -Status 'failed' -ErrorText (Get-ErrorText $_)
        return
    }

    Write-ActionLog "启动 $Port（$(if ($Tls) { 'TLS' } else { '本机明文' })）pid=$(if ($childId) { $childId } else { '待探测' })"
    if (Wait-Health -Key $key -TimeoutSec $TimeoutSec) {
        $target = if ($Tls) { 'https://zhishu.owo.lat' } else { 'http://127.0.0.1:8001' }
        $listenerPids = @(Get-ListenerPids -Port $Port -Fresh)
        $actualPid = if ($listenerPids.Count -gt 0) { $listenerPids[0] } else { $childId }
        Write-ActionLog "$Port 就绪 → $target"
        Set-ServiceResult -Results $Results -Key $key -Status 'started' -ProcessId $actualPid
        return
    }

    Write-ActionLog "$Port 启动超时，清理半启动进程"
    $listenerPids = @(Get-ListenerPids -Port $Port -Fresh)
    if ($listenerPids.Count -eq 0 -and $childId) { $listenerPids = @($childId) }
    foreach ($processId in $listenerPids) {
        try {
            Stop-Process -Id $processId -Force -ErrorAction Stop
            Write-ActionLog "$Port 已清理本次启动的进程 $processId"
        } catch {
            Write-ActionLog "$Port 清理进程 $processId 失败：$(Get-ErrorText $_)"
        }
    }
    $errName = if ($Port -eq 8000) { 'backend-8000.err' } else { 'backend-local.err' }
    Set-ServiceResult -Results $Results -Key $key -Status 'failed' -ProcessId $childId `
        -ErrorText "$Port 启动超时，详见 logs/$errName"
}

function Invoke-EnsureAll {
    param(
        [string[]]$Only = @('8000', '8001', 'frpc'),
        [int]$TimeoutSec = 90
    )

    $targets = @($Only)
    if (-not $targets -or $targets.Count -eq 0) { $targets = @('8000', '8001', 'frpc') }
    $results = @{}

    if ($targets -contains '8000') {
        Invoke-EnsureBackend -Port 8000 -Tls $true -Prewarm $true -TimeoutSec $TimeoutSec -Results $results
    }
    if ($targets -contains '8001') {
        Invoke-EnsureBackend -Port 8001 -Tls $false -Prewarm $false -TimeoutSec $TimeoutSec -Results $results
    }

    if ($targets -contains 'frpc') {
        $frpcPids = @(Get-FrpcPids)
        if ($frpcPids.Count -gt 0) {
            Write-ActionLog 'frpc 已在运行，跳过'
            Set-ServiceResult -Results $results -Key 'frpc' -Status 'running' -ProcessId $frpcPids[0] -Optional $true
        } else {
            try {
                $frpcId = Start-Frpc
                if ($frpcId) {
                    Write-ActionLog "启动 frpc pid=$frpcId（公网需面板里 NEXUSWEB 隧道处于开启状态）"
                    Set-ServiceResult -Results $results -Key 'frpc' -Status 'started' -ProcessId $frpcId -Optional $true
                } else {
                    Write-ActionLog '未找到 frpc 或 frpc.toml，跳过隧道（本机 8001 仍可用）'
                    Set-ServiceResult -Results $results -Key 'frpc' -Status 'skipped' `
                        -ErrorText '未找到 frpc 或 frpc.toml' -Optional $true
                }
            } catch {
                Write-ActionLog "frpc 启动失败：$(Get-ErrorText $_)"
                Set-ServiceResult -Results $results -Key 'frpc' -Status 'failed' -ErrorText (Get-ErrorText $_) -Optional $true
            }
        }
    }

    return $results
}

function Invoke-RestartBackends {
    param([int]$TimeoutSec = 90)

    foreach ($port in @(8000, 8001)) {
        $pids = @(Get-ListenerPids -Port $port -Fresh)
        if ($pids.Count -eq 0) { continue }

        if (-not (Check-Health -Key ([string]$port) -TimeoutSec 3).Ok) {
            $pidText = ($pids | Sort-Object | ForEach-Object { [string]$_ }) -join '/'
            Write-ActionLog "$port 端口被 PID $pidText 占用，健康检查失败；为安全起见跳过该端口重启"
            continue
        }

        Stop-Port -Port $port
    }

    Start-Sleep -Milliseconds 1200
    return Invoke-EnsureAll -Only @('8000', '8001') -TimeoutSec $TimeoutSec
}

# ---------------------------------------------------------------------------
# 动作包装
# ---------------------------------------------------------------------------
function Invoke-ActionStart {
    $checks = @(Invoke-Preflight)
    foreach ($item in $checks) { Write-ActionLog (Format-Check $item) }
    $blocking = @($checks | Where-Object { $_.required -and $_.status -eq 'fail' })
    if ($blocking.Count -gt 0) {
        $message = '自检未通过，已停止启动'
        Write-ActionLog $message
        return [pscustomobject]@{
            ok      = $false
            action  = 'Start'
            message = $message
            checks  = @($checks)
            blocking = @($blocking)
            logs    = @($script:ActionLog)
            time    = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')
        }
    }

    $report = Invoke-EnsureAll
    $failed = New-Object System.Collections.Generic.List[string]
    $skipped = New-Object System.Collections.Generic.List[string]
    foreach ($key in $report.Keys) {
        $item = $report[$key]
        if ($item.status -eq 'failed' -and -not $item.optional) {
            $failed.Add("$key：$($item.error)") | Out-Null
        }
        if ($item.status -eq 'skipped') {
            $skipped.Add("$key：$($item.error)") | Out-Null
        }
    }

    $ok = ($failed.Count -eq 0)
    if ($ok) {
        $message = '已全部就绪'
        if ($skipped.Count -gt 0) { $message += '；可选组件跳过：' + ($skipped -join '；') }
    } else {
        $message = '部分服务未就绪：' + ($failed -join '；')
        if ($skipped.Count -gt 0) { $message += '；可选组件跳过：' + ($skipped -join '；') }
    }
    Write-ActionLog $message

    return [pscustomobject]@{
        ok      = $ok
        action  = 'Start'
        message = $message
        report  = $report
        logs    = @($script:ActionLog)
        time    = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')
    }
}

function Invoke-ActionRestart {
    $checks = @(Invoke-Preflight)
    foreach ($item in $checks) { Write-ActionLog (Format-Check $item) }
    $blocking = @($checks | Where-Object { $_.required -and $_.status -eq 'fail' })
    if ($blocking.Count -gt 0) {
        $message = '自检未通过，已停止重启'
        Write-ActionLog $message
        return [pscustomobject]@{
            ok       = $false
            action   = 'Restart'
            message  = $message
            checks   = @($checks)
            blocking = @($blocking)
            logs     = @($script:ActionLog)
            time     = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')
        }
    }

    $report = Invoke-RestartBackends
    $failed = New-Object System.Collections.Generic.List[string]
    foreach ($key in $report.Keys) {
        $item = $report[$key]
        if ($item.status -eq 'failed' -and -not $item.optional) {
            $failed.Add("$key：$($item.error)") | Out-Null
        }
    }

    $ok = ($failed.Count -eq 0)
    if ($ok) {
        $message = '两个后端已重启（隧道未动）'
    } else {
        $message = '重启后仍有服务未就绪：' + ($failed -join '；')
    }
    Write-ActionLog $message

    return [pscustomobject]@{
        ok      = $ok
        action  = 'Restart'
        message = $message
        report  = $report
        logs    = @($script:ActionLog)
        time    = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')
    }
}

function Invoke-ActionPreflight {
    $checks = @(Invoke-Preflight)
    $blocking = @($checks | Where-Object { $_.required -and $_.status -eq 'fail' })
    return [pscustomobject]@{
        ok       = ($blocking.Count -eq 0)
        action   = 'Preflight'
        checks   = @($checks)
        blocking = @($blocking)
        logs     = @()
        time     = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')
    }
}

function Invoke-Status {
    $p8000 = @(Get-ListenerPids -Port 8000 -Fresh)
    $p8001 = @(Get-ListenerPids -Port 8001 -Fresh)
    $frpc = @(Get-FrpcPids)

    $services = @(
        [pscustomobject]@{
            key = '8000'; title = '公网后端'; port = 8000
            pid = $(if ($p8000.Count -gt 0) { $p8000[0] } else { $null })
            running = ($p8000.Count -gt 0); note = 'TLS · zhishu.owo.lat'
        },
        [pscustomobject]@{
            key = '8001'; title = '本机后端'; port = 8001
            pid = $(if ($p8001.Count -gt 0) { $p8001[0] } else { $null })
            running = ($p8001.Count -gt 0); note = '明文 · 免证书警告'
        },
        [pscustomobject]@{
            key = 'frpc'; title = '内网隧道'; port = $null
            pid = $(if ($frpc.Count -gt 0) { $frpc[0] } else { $null })
            running = ($frpc.Count -gt 0); note = 'NEXUSWEB'
        }
    )

    return [pscustomobject]@{
        ok       = $true
        time     = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')
        services = @($services)
        cert     = Get-CertInfo
        python   = [pscustomobject]@{ path = $script:PythonPath; version = $script:PythonVersion }
        urls     = [pscustomobject]@{ local = $LocalUrl; public = $PublicUrl; settings = 'http://127.0.0.1:8001/settings'; docs = 'http://127.0.0.1:8001/docs' }
    }
}

# ---------------------------------------------------------------------------
# 无界面入口
# ---------------------------------------------------------------------------
function Invoke-Headless {
    $result = $null

    switch ($Action) {
        'Status' { $result = Invoke-Status }
        'Preflight' { $result = Invoke-ActionPreflight }
        'SelfCheck' { $result = Invoke-SelfCheck }
        'Start' { $result = Invoke-ActionStart }
        'Restart' { $result = Invoke-ActionRestart }
        'Stop' { $result = Invoke-StopAll }
        default { throw "未知动作：$Action" }
    }

    if ($AsJson) {
        $result | ConvertTo-Json -Depth 12 -Compress
    } else {
        if ($result -and $result.logs) {
            foreach ($line in @($result.logs)) { Write-Host $line }
        }
        if ($result -and $result.message) { Write-Host $result.message }
        if ($Action -eq 'Status') { $result | Format-List }
    }

    if ($result -and -not $result.ok) { exit 1 }
    exit 0
}

# ---------------------------------------------------------------------------
# GUI
# ---------------------------------------------------------------------------
function Show-ConsoleGui {
    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing
    [System.Windows.Forms.Application]::EnableVisualStyles()

    $colorBg = [System.Drawing.ColorTranslator]::FromHtml('#070a18')
    $colorPanel = [System.Drawing.ColorTranslator]::FromHtml('#0b1020')
    $colorCard = [System.Drawing.ColorTranslator]::FromHtml('#111832')
    $colorLine = [System.Drawing.ColorTranslator]::FromHtml('#232b49')
    $colorText = [System.Drawing.ColorTranslator]::FromHtml('#e9edf7')
    $colorMuted = [System.Drawing.ColorTranslator]::FromHtml('#8b93ad')
    $colorAccent = [System.Drawing.ColorTranslator]::FromHtml('#a78bfa')
    $colorAccentHover = [System.Drawing.ColorTranslator]::FromHtml('#bda6ff')
    $colorOk = [System.Drawing.ColorTranslator]::FromHtml('#3ddc97')
    $colorWarn = [System.Drawing.ColorTranslator]::FromHtml('#ffb44d')
    $colorBad = [System.Drawing.ColorTranslator]::FromHtml('#ff6b7d')

    $fontName = 'Microsoft YaHei UI'
    $fontNormal = New-Object System.Drawing.Font($fontName, 10)
    $fontSmall = New-Object System.Drawing.Font($fontName, 9)
    $fontTitle = New-Object System.Drawing.Font($fontName, 18, [System.Drawing.FontStyle]::Bold)
    $fontCardTitle = New-Object System.Drawing.Font($fontName, 12, [System.Drawing.FontStyle]::Bold)
    $fontCardState = New-Object System.Drawing.Font($fontName, 20, [System.Drawing.FontStyle]::Bold)
    $fontMono = New-Object System.Drawing.Font('Cascadia Mono', 9)

    $form = New-Object System.Windows.Forms.Form
    $form.Text = '智枢 Nexus AI · PowerShell 控制台'
    $form.ClientSize = New-Object System.Drawing.Size(1080, 740)
    $form.StartPosition = 'CenterScreen'
    $form.FormBorderStyle = 'FixedSingle'
    $form.MaximizeBox = $false
    $form.BackColor = $colorBg
    $form.ForeColor = $colorText
    $form.Font = $fontNormal

    $script:UiForm = $form
    $script:UiButtons = @()
    $script:UiLog = $null
    $script:UiStatus = $null
    $script:UiFooter = $null
    $script:UiCards = @{}
    $script:UiBusy = $false
    $script:UiJob = $null
    $script:UiJobLabel = ''
    $script:UiProgressFile = $null
    $script:UiProgressOffset = 0
    $script:UiProgressSaw = $false

    function New-UiButton {
        param(
            [string]$Text,
            [string]$BackColor,
            [string]$ForeColor,
            [System.Windows.Forms.Control]$Parent,
            [scriptblock]$OnClick,
            [int]$Width = 100
        )

        $button = New-Object System.Windows.Forms.Button
        $button.Text = $Text
        $button.Width = $Width
        $button.Height = 38
        $button.FlatStyle = 'Flat'
        $button.FlatAppearance.BorderSize = 0
        $button.BackColor = [System.Drawing.ColorTranslator]::FromHtml($BackColor)
        $button.ForeColor = [System.Drawing.ColorTranslator]::FromHtml($ForeColor)
        $button.Font = New-Object System.Drawing.Font($fontName, 10, [System.Drawing.FontStyle]::Bold)
        $button.Cursor = 'Hand'
        $button.Add_Click($OnClick)
        $button.Add_MouseEnter({
            param($sender, $event)
            $sender.BackColor = $colorAccentHover
        })
        $button.Add_MouseLeave({
            param($sender, $event)
            $sender.BackColor = [System.Drawing.ColorTranslator]::FromHtml($BackColor)
        })
        $Parent.Controls.Add($button)
        $script:UiButtons += $button
        return $button
    }

    function New-UiCard {
        param(
            [string]$Title,
            [int]$X,
            [int]$Y
        )

        $panel = New-Object System.Windows.Forms.Panel
        $panel.Location = New-Object System.Drawing.Point($X, $Y)
        $panel.Size = New-Object System.Drawing.Size(330, 112)
        $panel.BackColor = $colorCard
        $panel.BorderStyle = 'FixedSingle'

        $dot = New-Object System.Windows.Forms.Label
        $dot.Text = '●'
        $dot.AutoSize = $true
        $dot.Font = New-Object System.Drawing.Font($fontName, 12, [System.Drawing.FontStyle]::Bold)
        $dot.ForeColor = $colorMuted
        $dot.Location = New-Object System.Drawing.Point(14, 8)
        $panel.Controls.Add($dot)

        $titleLabel = New-Object System.Windows.Forms.Label
        $titleLabel.Text = $Title
        $titleLabel.AutoSize = $true
        $titleLabel.Font = $fontCardTitle
        $titleLabel.ForeColor = $colorText
        $titleLabel.Location = New-Object System.Drawing.Point(34, 8)
        $panel.Controls.Add($titleLabel)

        $state = New-Object System.Windows.Forms.Label
        $state.Text = '已停止'
        $state.AutoSize = $false
        $state.Size = New-Object System.Drawing.Size(298, 34)
        $state.Location = New-Object System.Drawing.Point(14, 32)
        $state.Font = $fontCardState
        $state.ForeColor = $colorMuted
        $panel.Controls.Add($state)

        $detail = New-Object System.Windows.Forms.Label
        $detail.Text = '—'
        $detail.AutoSize = $false
        $detail.Size = New-Object System.Drawing.Size(298, 20)
        $detail.Location = New-Object System.Drawing.Point(14, 68)
        $detail.Font = $fontSmall
        $detail.ForeColor = $colorMuted
        $panel.Controls.Add($detail)

        $note = New-Object System.Windows.Forms.Label
        $note.Text = ''
        $note.AutoSize = $false
        $note.Size = New-Object System.Drawing.Size(298, 18)
        $note.Location = New-Object System.Drawing.Point(14, 87)
        $note.Font = $fontSmall
        $note.ForeColor = $colorMuted
        $panel.Controls.Add($note)

        return [pscustomobject]@{ Panel = $panel; Dot = $dot; State = $state; Detail = $detail; Note = $note }
    }

    # 顶部标题
    $header = New-Object System.Windows.Forms.Label
    $header.Text = '智枢 Nexus AI · 一键启动 / 重启 / 自检'
    $header.AutoSize = $false
    $header.Size = New-Object System.Drawing.Size(900, 32)
    $header.Location = New-Object System.Drawing.Point(24, 16)
    $header.Font = $fontTitle
    $header.ForeColor = $colorText
    $form.Controls.Add($header)

    $subtitle = New-Object System.Windows.Forms.Label
    $subtitle.Text = '8000 TLS 公网入口 · 8001 本机明文 · frpc 隧道 · 启动前自检与单点失败隔离'
    $subtitle.AutoSize = $false
    $subtitle.Size = New-Object System.Drawing.Size(920, 20)
    $subtitle.Location = New-Object System.Drawing.Point(26, 50)
    $subtitle.Font = $fontSmall
    $subtitle.ForeColor = $colorMuted
    $form.Controls.Add($subtitle)

    # 三张状态卡
    $card8000 = New-UiCard -Title '公网后端 8000' -X 24 -Y 88
    $card8001 = New-UiCard -Title '本机后端 8001' -X 375 -Y 88
    $cardFrpc = New-UiCard -Title '内网隧道 frpc' -X 726 -Y 88
    foreach ($card in @($card8000, $card8001, $cardFrpc)) { $form.Controls.Add($card.Panel) }
    $script:UiCards = @{ '8000' = $card8000; '8001' = $card8001; 'frpc' = $cardFrpc }

    # 按钮
    $buttonPanel = New-Object System.Windows.Forms.Panel
    $buttonPanel.Location = New-Object System.Drawing.Point(24, 216)
    $buttonPanel.Size = New-Object System.Drawing.Size(1032, 46)
    $buttonPanel.BackColor = $colorBg
    $form.Controls.Add($buttonPanel)

    $script:UiButtons = @()
    $null = New-UiButton -Text '一键启动' -BackColor '#a78bfa' -ForeColor '#0b1020' -Parent $buttonPanel -Width 100 -OnClick {
        Start-UiAction -ActionName 'Start' -Label '一键启动'
    }
    $null = New-UiButton -Text '重启后端' -BackColor '#0b1020' -ForeColor '#e9edf7' -Parent $buttonPanel -Width 100 -OnClick {
        Start-UiAction -ActionName 'Restart' -Label '重启后端'
    }
    $null = New-UiButton -Text '一键自检' -BackColor '#0b1020' -ForeColor '#e9edf7' -Parent $buttonPanel -Width 100 -OnClick {
        Start-UiAction -ActionName 'SelfCheck' -Label '一键自检'
    }
    $null = New-UiButton -Text '全部停止' -BackColor '#2a1420' -ForeColor '#ff6b7d' -Parent $buttonPanel -Width 100 -OnClick {
        $answer = [System.Windows.Forms.MessageBox]::Show('会同时停掉公网入口和本机入口，确定吗？', '停止服务', 'YesNo', 'Question')
        if ($answer -eq 'Yes') { Start-UiAction -ActionName 'Stop' -Label '全部停止' }
    }
    $null = New-UiButton -Text '刷新状态' -BackColor '#0b1020' -ForeColor '#e9edf7' -Parent $buttonPanel -Width 96 -OnClick {
        Update-UiCards
    }
    $null = New-UiButton -Text '打开工作台' -BackColor '#0b1020' -ForeColor '#e9edf7' -Parent $buttonPanel -Width 110 -OnClick {
        Start-Process $LocalUrl
    }

    # 操作记录
    $logTitle = New-Object System.Windows.Forms.Label
    $logTitle.Text = '操作记录'
    $logTitle.AutoSize = $true
    $logTitle.Font = $fontCardTitle
    $logTitle.ForeColor = $colorText
    $logTitle.Location = New-Object System.Drawing.Point(24, 274)
    $form.Controls.Add($logTitle)

    $logBox = New-Object System.Windows.Forms.TextBox
    $logBox.Multiline = $true
    $logBox.ReadOnly = $true
    $logBox.ScrollBars = 'Vertical'
    $logBox.WordWrap = $false
    $logBox.BackColor = [System.Drawing.ColorTranslator]::FromHtml('#080c19')
    $logBox.ForeColor = [System.Drawing.ColorTranslator]::FromHtml('#c7cee2')
    $logBox.Font = $fontMono
    $logBox.Location = New-Object System.Drawing.Point(24, 300)
    $logBox.Size = New-Object System.Drawing.Size(1032, 370)
    $logBox.Text = '（还没有操作，点「一键启动」或「一键自检」试试）'
    $form.Controls.Add($logBox)
    $script:UiLog = $logBox

    $statusLabel = New-Object System.Windows.Forms.Label
    $statusLabel.Text = '就绪'
    $statusLabel.AutoSize = $true
    $statusLabel.Font = $fontSmall
    $statusLabel.ForeColor = $colorMuted
    $statusLabel.Location = New-Object System.Drawing.Point(24, 690)
    $form.Controls.Add($statusLabel)
    $script:UiStatus = $statusLabel

    $footerLabel = New-Object System.Windows.Forms.Label
    $footerLabel.Text = ''
    $footerLabel.AutoSize = $false
    $footerLabel.TextAlign = 'MiddleRight'
    $footerLabel.Size = New-Object System.Drawing.Size(620, 20)
    $footerLabel.Location = New-Object System.Drawing.Point(436, 690)
    $footerLabel.Font = $fontSmall
    $footerLabel.ForeColor = $colorMuted
    $form.Controls.Add($footerLabel)
    $script:UiFooter = $footerLabel

    function Append-UiLog {
        param([string]$Text)

        if ([string]::IsNullOrWhiteSpace($Text)) { return }
        $line = $Text.TrimEnd()
        if ($line -notmatch '^\[\d\d:\d\d:\d\d\]') {
            $line = '[' + (Get-Date -Format 'HH:mm:ss') + '] ' + $line
        }

        $existing = $script:UiLog.Text
        if ($existing.StartsWith('（还没有操作')) { $existing = '' }
        if ($existing.Length -gt 220000) { $existing = $existing.Substring($existing.Length - 110000) }
        $script:UiLog.Text = $existing + $(if ($existing) { [Environment]::NewLine } else { '' }) + $line
        $script:UiLog.SelectionStart = $script:UiLog.Text.Length
        $script:UiLog.ScrollToCaret()
    }

    function Set-UiBusy {
        param([bool]$Busy, [string]$Message)

        $script:UiBusy = $Busy
        foreach ($button in $script:UiButtons) { $button.Enabled = (-not $Busy) }
        if ($Message) { $script:UiStatus.Text = $Message }
    }

    function Update-UiCards {
        try {
            $snap = Invoke-Status
            foreach ($service in @($snap.services)) {
                $card = $script:UiCards[$service.key]
                if ($null -eq $card) { continue }
                if ($service.running) {
                    $card.Dot.ForeColor = $colorOk
                    $card.State.Text = '运行中'
                    $card.State.ForeColor = $colorText
                    $parts = @()
                    if ($service.port) { $parts += "端口 $($service.port)" }
                    if ($service.pid) { $parts += "PID $($service.pid)" } else { $parts += 'PID 未知' }
                    $card.Detail.Text = ($parts -join ' · ')
                } else {
                    $card.Dot.ForeColor = $colorMuted
                    $card.State.Text = '已停止'
                    $card.State.ForeColor = $colorMuted
                    $card.Detail.Text = '—'
                }
                if ($service.key -eq 'frpc' -and $service.running) {
                    $card.Note.Text = '隧道进程在跑 · NEXUSWEB'
                    $card.Note.ForeColor = $colorOk
                } else {
                    $card.Note.Text = $service.note
                    $card.Note.ForeColor = $colorMuted
                }
            }

            $running = @($snap.services | Where-Object { $_.running }).Count
            $bits = @("$running/3 运行中")
            if ($snap.cert.DaysLeft -ne $null) { $bits += "证书 $($snap.cert.DaysLeft) 天" }
            elseif (-not $snap.cert.Exists) { $bits += '证书缺失' }
            $bits += ($snap.time.Substring(11))
            $script:UiFooter.Text = ($bits -join ' ｜ ')
        } catch {
            Append-UiLog "状态检查失败：$(Get-ErrorText $_)"
        }
    }

    function Start-UiAction {
        param([string]$ActionName, [string]$Label)

        if ($script:UiBusy) { return }
        Set-UiBusy -Busy $true -Message "$Label…"
        Append-UiLog "$Label…"

        $progress = Join-Path ([System.IO.Path]::GetTempPath()) ('nexus-launcher-' + [guid]::NewGuid().ToString('N') + '.log')
        $script:UiProgressFile = $progress
        $script:UiProgressOffset = 0
        $script:UiProgressSaw = $false
        $script:UiJobLabel = $Label
        $script:UiLastActionResult = $null

        $script:UiJob = Start-Job -ScriptBlock {
            param($LauncherPath, $LauncherAction, $ProgressPath)
            & $LauncherPath -Headless -Action $LauncherAction -AsJson -ProgressFile $ProgressPath
        } -ArgumentList $ScriptPath, $ActionName, $progress
    }

    function Read-UiProgress {
        if (-not $script:UiProgressFile) { return }
        if (-not (Test-Path -LiteralPath $script:UiProgressFile)) { return }
        try {
            $text = [System.IO.File]::ReadAllText($script:UiProgressFile, [System.Text.Encoding]::UTF8)
            if ($text.Length -gt $script:UiProgressOffset) {
                $newText = $text.Substring($script:UiProgressOffset).TrimEnd()
                $script:UiProgressOffset = $text.Length
                if ($newText) {
                    foreach ($line in ($newText -split "`r?`n")) {
                        if ($line.Trim()) { Append-UiLog $line }
                    }
                    $script:UiProgressSaw = $true
                }
            }
        } catch {
            # 进度文件可能正在写入；下一 tick 再读
        }
    }

    function Finish-UiJob {
        if ($null -eq $script:UiJob) { return }
        Read-UiProgress

        if ($script:UiJob.State -eq 'Running') { return }

        $out = @()
        try { $out = @(Receive-Job -Job $script:UiJob -ErrorAction SilentlyContinue) } catch {}
        $jsonText = ($out | ForEach-Object { [string]$_ }) -join "`n"
        $result = $null
        if ($jsonText.Trim()) {
            try { $result = $jsonText | ConvertFrom-Json } catch { $result = $null }
        }
        $script:UiLastActionResult = $result

        if (-not $script:UiProgressSaw -and $result -and $result.logs) {
            foreach ($line in @($result.logs)) { Append-UiLog ([string]$line) }
        }

        if ($result -and $result.message) { Append-UiLog ([string]$result.message) }
        elseif ($jsonText.Trim() -and -not $result) { Append-UiLog $jsonText }

        $stateText = [string]$script:UiJob.State
        if ($stateText -notin @('Completed', 'Running')) {
            Append-UiLog "后台任务状态：$stateText"
        }

        $ok = $true
        if ($result -and $result.PSObject.Properties['ok']) { $ok = [bool]$result.ok }
        if ($stateText -ne 'Completed') { $ok = $false }

        $message = $script:UiJobLabel
        if ($ok) { $message += '：完成' } else { $message += '：失败' }
        Set-UiBusy -Busy $false -Message $message

        Remove-Job -Job $script:UiJob -Force -ErrorAction SilentlyContinue
        $script:UiJob = $null
        if ($script:UiProgressFile) {
            Remove-Item -LiteralPath $script:UiProgressFile -Force -ErrorAction SilentlyContinue
        }
        $script:UiProgressFile = $null
        Update-UiCards
    }

    $timer = New-Object System.Windows.Forms.Timer
    $timer.Interval = 600
    $timer.Add_Tick({
        Read-UiProgress
        Finish-UiJob
    })
    $timer.Start()

    # 首次刷新
    Update-UiCards

    if ($SmokeTest) {
        $smokeTimer = New-Object System.Windows.Forms.Timer
        $smokeTimer.Interval = 1500
        $smokeTimer.Add_Tick({
            $script:SmokeTimer.Stop()
            if ($null -ne $script:UiButtons -and $script:UiButtons.Count -gt 2) {
                $script:UiButtons[2].PerformClick()
            }
            $script:SmokeCloseTimer.Start()
        })
        $script:SmokeTimer = $smokeTimer

        $smokeClose = New-Object System.Windows.Forms.Timer
        $smokeClose.Interval = 1000
        $script:SmokeDeadline = (Get-Date).AddSeconds(30)
        $smokeClose.Add_Tick({
            if ($null -eq $script:UiJob -or (Get-Date) -ge $script:SmokeDeadline) {
                $script:SmokeCloseTimer.Stop()
                $script:UiForm.Close()
            }
        })
        $script:SmokeCloseTimer = $smokeClose

        $smokeTimer.Start()
    }

    [void]$form.ShowDialog()
    $timer.Stop()
    $timer.Dispose()
    $form.Dispose()
}

# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------
if ($Headless) {
    Invoke-Headless
} else {
    try {
        Show-ConsoleGui
    } catch {
        $guiError = $_
        try {
            New-Item -ItemType Directory -Force -Path $Logs | Out-Null
            $errorText = ($guiError.Exception.ToString() + [Environment]::NewLine + $guiError.ScriptStackTrace)
            [System.IO.File]::WriteAllText((Join-Path $Logs 'launcher-gui.err'), $errorText, [System.Text.Encoding]::UTF8)
        } catch {
            # 日志写不了也不能掩盖原始错误
        }
        try {
            Add-Type -AssemblyName System.Windows.Forms
            [System.Windows.Forms.MessageBox]::Show(
                "PowerShell 控制台启动失败，详见 logs/launcher-gui.err`n`n" + $guiError.Exception.Message,
                '智枢控制台启动失败', 'OK', 'Error'
            ) | Out-Null
        } catch {}
        throw
    }

    if ($SmokeTest) {
        if ($script:UiLastActionResult) {
            Write-Output ("GUI OK action=$($script:UiLastActionResult.action) ok=$($script:UiLastActionResult.ok)")
        } else {
            Write-Output 'GUI OK no-action-result'
        }
    }
}
