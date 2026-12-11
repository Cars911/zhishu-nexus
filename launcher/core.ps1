<#
智枢启动器 · 共用核心
=====================
这个文件只放状态、自检、启停和日志逻辑，不直接画界面。
GUI（gui.ps1）和 CLI（cli.ps1）都通过 dot-source 复用它。

设计约束：
- 8000 是 TLS 公网入口，证书自签，健康检查必须跳过本机证书校验；
- 8001 是本机明文入口；
- 只停止确认属于本项目的 uvicorn 进程，端口被别的程序占用时绝不误杀；
- frpc 是可选组件，缺失只跳过，不影响 8000/8001；
- GUI 和 CLI 的 JSON 输出保持同一套结构。
#>

$ErrorActionPreference = 'Stop'

$script:LauncherDir = $PSScriptRoot
$script:Root = Split-Path -Parent $PSScriptRoot
$script:BackendDir = Join-Path $script:Root 'ai-backend'
$script:LogsDir = Join-Path $script:Root 'logs'
$script:LauncherLogDir = Join-Path $script:LogsDir 'launcher'
$script:CertFile = Join-Path $script:Root '.nginx\certs\zhishu.fullchain.pem'
$script:KeyFile = Join-Path $script:Root '.nginx\certs\zhishu.key'
$script:LocalUrl = 'http://127.0.0.1:8001/'
$script:PublicUrl = 'https://zhishu.owo.lat/'
$script:AdminUrl = 'http://localhost:5174/'
$script:FrpcDir = ''
$script:FrpcExe = ''
$script:FrpcToml = ''
$script:PythonPath = $null
$script:PythonVersion = $null
$script:NetstatAt = [datetime]::MinValue
$script:NetstatLines = @()

function Initialize-LauncherPaths {
    if (-not (Test-Path -LiteralPath $script:LogsDir)) {
        New-Item -ItemType Directory -Force -Path $script:LogsDir | Out-Null
    }
    if (-not (Test-Path -LiteralPath $script:LauncherLogDir)) {
        New-Item -ItemType Directory -Force -Path $script:LauncherLogDir | Out-Null
    }

    $frpRoot = Join-Path $script:Root 'FRP'
    if (Test-Path -LiteralPath $frpRoot) {
        $found = @(Get-ChildItem -LiteralPath $frpRoot -Recurse -Filter 'frpc.exe' -ErrorAction SilentlyContinue |
            Sort-Object LastWriteTime -Descending | Select-Object -First 1)
        if ($found.Count -gt 0) {
            $script:FrpcExe = $found[0].FullName
            $script:FrpcDir = Split-Path -Parent $script:FrpcExe
            $candidateToml = Join-Path $script:FrpcDir 'frpc.toml'
            if (Test-Path -LiteralPath $candidateToml) { $script:FrpcToml = $candidateToml }
        }
    }
}

Initialize-LauncherPaths

function Write-LauncherActionLog {
    param([string]$Message)

    try {
        $line = '[{0}] {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Message
        Add-Content -LiteralPath (Join-Path $script:LauncherLogDir 'actions.log') -Value $line -Encoding UTF8
    } catch {
        # 日志失败不影响启动流程
    }
}

function New-LauncherCheck {
    param(
        [string]$Key,
        [string]$Label,
        [string]$Status,
        [bool]$Required,
        [string]$Message
    )

    return [pscustomobject]@{
        key      = $Key
        label    = $Label
        status   = $Status
        required = $Required
        message  = $Message
    }
}

function Get-PortPids {
    param(
        [Parameter(Mandatory = $true)][int]$Port,
        [switch]$Fresh
    )

    $now = Get-Date
    if ($Fresh -or (($now - $script:NetstatAt).TotalSeconds -gt 1.2)) {
        try {
            $script:NetstatLines = @(& netstat -ano 2>$null)
        } catch {
            $script:NetstatLines = @()
        }
        $script:NetstatAt = $now
    }

    $pattern = '^\s*TCP\s+\S+:' + $Port + '\s+\S+\s+LISTENING\s+(\d+)'
    $pids = New-Object System.Collections.Generic.List[int]
    foreach ($line in @($script:NetstatLines)) {
        if ($line -match $pattern) {
            $value = 0
            if ([int]::TryParse($Matches[1], [ref]$value) -and -not $pids.Contains($value)) {
                $pids.Add($value) | Out-Null
            }
        }
    }
    return $pids.ToArray()
}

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

function Get-ProcessCommandLine {
    param([int]$ProcessId)

    try {
        $info = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId = $ProcessId" -ErrorAction Stop
        if ($info -and $info.CommandLine) { return [string]$info.CommandLine }
    } catch {
        # 进程可能已退出；交由调用方按未知处理
    }
    return ''
}

function Test-CommandLineIsBackend {
    param([string]$CommandLine)

    if ([string]::IsNullOrWhiteSpace($CommandLine)) { return $false }
    return ($CommandLine -match 'uvicorn' -and $CommandLine -match 'api_gateway:app')
}

function Test-ProcessIsBackend {
    param([int]$ProcessId)

    return (Test-CommandLineIsBackend -CommandLine (Get-ProcessCommandLine -ProcessId $ProcessId))
}

function Get-FrpcProcesses {
    $items = @(Get-Process -Name 'frpc' -ErrorAction SilentlyContinue)
    $result = New-Object System.Collections.Generic.List[object]
    foreach ($item in $items) {
        $path = ''
        try { $path = [string]$item.Path } catch { }
        $known = $false
        if ($path -and $script:FrpcExe) {
            $known = ($path -eq $script:FrpcExe)
        } elseif ($path -and $script:FrpcDir) {
            $known = $path.StartsWith($script:FrpcDir, [System.StringComparison]::OrdinalIgnoreCase)
        }
        $result.Add([pscustomobject]@{ id = [int]$item.Id; path = $path; known = $known }) | Out-Null
    }
    return $result.ToArray()
}

function Get-HealthCode {
    param(
        [string]$Url,
        [int]$TimeoutSec = 2
    )

    # 自签证书的 8000 必须跳过本机证书校验。HttpClientHandler 的回调在
    # .NET 线程执行，不依赖 PowerShell Runspace，比 Invoke-WebRequest 稳。
    if (-not ('NexusLauncherHealth' -as [type])) {
        try {
            Add-Type -TypeDefinition @'
using System;
using System.Net.Http;
public static class NexusLauncherHealth {
    public static int GetStatus(string url, int timeoutMs) {
        try {
            var handler = new HttpClientHandler();
            handler.ServerCertificateCustomValidationCallback =
                (sender, certificate, chain, errors) => true;
            using (var client = new HttpClient(handler)) {
                client.Timeout = TimeSpan.FromMilliseconds(timeoutMs);
                var response = client.GetAsync(url).GetAwaiter().GetResult();
                return (int)response.StatusCode;
            }
        } catch {
            return 0;
        }
    }
}
'@
        } catch {
            # 编译失败时继续走 curl / Invoke-WebRequest
        }
    }

    try {
        $code = [NexusLauncherHealth]::GetStatus($Url, [Math]::Max(1, $TimeoutSec) * 1000)
        if ($code -gt 0) { return $code }
    } catch { }

    $curl = Get-Command 'curl.exe' -ErrorAction SilentlyContinue
    if ($curl) {
        try {
            $tempBody = Join-Path $env:TEMP ('zhishu-health-' + [guid]::NewGuid().ToString('N') + '.tmp')
            $arguments = @(
                '-k',
                '-sS',
                '--max-time', [string]$TimeoutSec,
                '-o', $tempBody,
                '-w', '%{http_code}',
                $Url
            )
            $code = & $curl.Source @arguments 2>$null
            Remove-Item -LiteralPath $tempBody -Force -ErrorAction SilentlyContinue
            $parsed = 0
            if ([int]::TryParse(([string]$code).Trim(), [ref]$parsed) -and $parsed -gt 0) { return $parsed }
        } catch { }
    }

    try {
        $response = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec $TimeoutSec -ErrorAction Stop
        return [int]$response.StatusCode
    } catch {
        return $null
    }
}

function Test-ServiceHealth {
    param(
        [string]$Key,
        [int]$TimeoutSec = 2
    )

    if ($Key -eq '8000') {
        return ((Get-HealthCode -Url 'https://127.0.0.1:8000/health' -TimeoutSec $TimeoutSec) -eq 200)
    }
    if ($Key -eq '8001') {
        return ((Get-HealthCode -Url 'http://127.0.0.1:8001/health' -TimeoutSec $TimeoutSec) -eq 200)
    }
    return $false
}

function Get-ServiceStatus {
    param(
        [Parameter(Mandatory = $true)]
        [ValidateSet('8000', '8001', 'frpc')]
        [string]$Key,

        [switch]$SkipHealth
    )

    if ($Key -eq 'frpc') {
        $processes = @(Get-FrpcProcesses)
        $known = @($processes | Where-Object { $_.known })
        $running = ($processes.Count -gt 0)
        $knownRunning = ($known.Count -gt 0)
        $detail = if (-not $running) { '未运行' } elseif ($knownRunning) { '运行中' } else { '运行中（不是本项目路径）' }
        return [pscustomobject]@{
            key       = 'frpc'
            title     = '内网隧道'
            port      = $null
            running   = $running
            healthy    = $knownRunning
            status     = if ($knownRunning) { 'healthy' } elseif ($running) { 'unknown' } else { 'stopped' }
            pid       = if ($processes.Count -gt 0) { [int]$processes[0].id } else { $null }
            isBackend = $false
            detail    = $detail
            url       = $null
            health    = $null
            command   = ''
        }
    }

    $port = [int]$Key
    $pids = @(Get-PortPids -Port $port -Fresh)
    $pidValue = if ($pids.Count -gt 0) { [int]$pids[0] } else { $null }
    $running = ($pids.Count -gt 0)
    $isBackend = $false
    $command = ''
    if ($running) {
        $command = Get-ProcessCommandLine -ProcessId $pidValue
        $isBackend = Test-CommandLineIsBackend -CommandLine $command
    }

    $health = $null
    if ($running -and -not $SkipHealth) {
        $health = Get-HealthCode -Url $(if ($port -eq 8000) { 'https://127.0.0.1:8000/health' } else { 'http://127.0.0.1:8001/health' }) -TimeoutSec 2
    }

    $healthy = ($health -eq 200)
    $status = 'stopped'
    $detail = '未运行'
    if ($running -and -not $isBackend) {
        $status = 'conflict'
        $detail = '端口被其他程序占用'
    } elseif ($running -and $healthy) {
        $status = 'healthy'
        $detail = '健康'
    } elseif ($running -and ($null -eq $health)) {
        $status = 'unknown'
        $detail = '端口已监听，健康检查不可用'
    } elseif ($running) {
        $status = 'unhealthy'
        $detail = '端口已监听，健康检查失败'
    }

    $title = if ($port -eq 8000) { '公网后端 8000' } else { '本机后端 8001' }
    $url = if ($port -eq 8000) { 'https://127.0.0.1:8000/' } else { 'http://127.0.0.1:8001/' }

    return [pscustomobject]@{
        key       = [string]$port
        title     = $title
        port      = $port
        running   = $running
        healthy   = $healthy
        status    = $status
        pid       = $pidValue
        isBackend = $isBackend
        detail    = $detail
        url       = $url
        health    = $health
        command   = $command
    }
}

function Get-PythonCandidates {
    $candidates = New-Object System.Collections.Generic.List[string]

    if ($env:NEXUS_PYTHON) { $candidates.Add($env:NEXUS_PYTHON) | Out-Null }

    $py = Get-Command 'py' -ErrorAction SilentlyContinue
    if ($py) {
        try {
            $out = & $py.Source -3.12 -c "import sys;print(sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $out) { $candidates.Add(([string]$out).Trim()) | Out-Null }
        } catch { }
    }

    $localAppData = [Environment]::GetFolderPath('LocalApplicationData')
    if ($localAppData) {
        $candidates.Add((Join-Path $localAppData 'Programs\Python\Python312\python.exe')) | Out-Null
    }
    $candidates.Add('C:\Python312\python.exe') | Out-Null
    $candidates.Add('C:\Program Files\Python312\python.exe') | Out-Null

    foreach ($name in @('python', 'python3')) {
        $found = Get-Command $name -ErrorAction SilentlyContinue
        if ($found -and $found.Source) { $candidates.Add($found.Source) | Out-Null }
    }

    return $candidates.ToArray()
}

function Test-PythonUvicorn {
    param([string]$Exe)

    try {
        $null = & $Exe -c "import uvicorn" 2>&1
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    }
}

function Get-PythonVersion {
    param([string]$Exe)

    try {
        $out = & $Exe -c "import sys;print(sys.version.split()[0])" 2>$null
        if ($LASTEXITCODE -eq 0 -and $out) { return ([string]$out).Trim() }
    } catch { }
    return 'unknown'
}

function Resolve-Python {
    param([switch]$Quiet)

    if ($script:PythonPath -and (Test-Path -LiteralPath $script:PythonPath)) {
        return $script:PythonPath
    }

    $tried = New-Object System.Collections.Generic.List[string]
    foreach ($candidate in @(Get-PythonCandidates)) {
        if ([string]::IsNullOrWhiteSpace($candidate)) { continue }
        if (-not (Test-Path -LiteralPath $candidate)) { continue }
        if ($tried.Contains($candidate)) { continue }
        $tried.Add($candidate) | Out-Null
        if (Test-PythonUvicorn -Exe $candidate) {
            $script:PythonPath = $candidate
            $script:PythonVersion = Get-PythonVersion -Exe $candidate
            return $candidate
        }
    }

    if ($Quiet) { return $null }
    $detail = if ($tried.Count -gt 0) { $tried -join "`n  " } else { '（无可用候选）' }
    throw ("找不到安装了 uvicorn 的 Python 3.12。已尝试：`n  " + $detail + "`n修复：py -3.12 -m pip install -r ai-backend/requirements.txt，或设置环境变量 NEXUS_PYTHON")
}

function Get-Preflight {
    $checks = New-Object System.Collections.Generic.List[object]
    $blocking = New-Object System.Collections.Generic.List[string]

    $python = Resolve-Python -Quiet
    $pythonOk = [bool]$python
    $pythonMessage = if ($python) { "$python（$script:PythonVersion，已安装 uvicorn）" } else { '未找到 Python 3.12 或 uvicorn' }
    $checks.Add((New-LauncherCheck 'python' 'Python 运行时' $(if ($pythonOk) { 'ok' } else { 'fail' }) $true $pythonMessage)) | Out-Null
    if (-not $pythonOk) { $blocking.Add('python') | Out-Null }

    $backendFile = Join-Path $script:BackendDir 'api_gateway.py'
    $backendOk = (Test-Path -LiteralPath $backendFile)
    $checks.Add((New-LauncherCheck 'backend_files' '后端入口文件' $(if ($backendOk) { 'ok' } else { 'fail' }) $true $(if ($backendOk) { $backendFile } else { "缺少 $backendFile" }))) | Out-Null
    if (-not $backendOk) { $blocking.Add('backend_files') | Out-Null }

    $requirements = Join-Path $script:BackendDir 'requirements.txt'
    $depsOk = ($pythonOk -and (Test-Path -LiteralPath $requirements))
    $checks.Add((New-LauncherCheck 'backend_deps' '后端依赖清单' $(if ($depsOk) { 'ok' } else { 'fail' }) $true $(if ($depsOk) { $requirements } else { '缺少 requirements.txt 或 Python 不可用' }))) | Out-Null
    if (-not $depsOk) { $blocking.Add('backend_deps') | Out-Null }

    $logsOk = (Test-Path -LiteralPath $script:LogsDir)
    if (-not $logsOk) {
        try {
            New-Item -ItemType Directory -Force -Path $script:LogsDir | Out-Null
            $logsOk = $true
        } catch { }
    }
    $checks.Add((New-LauncherCheck 'logs' '日志目录' $(if ($logsOk) { 'ok' } else { 'warn' }) $true $script:LogsDir)) | Out-Null
    if (-not $logsOk) { $blocking.Add('logs') | Out-Null }

    $certsOk = ((Test-Path -LiteralPath $script:CertFile) -and (Test-Path -LiteralPath $script:KeyFile))
    $checks.Add((New-LauncherCheck 'tls' 'TLS 证书' $(if ($certsOk) { 'ok' } else { 'warn' }) $false $(if ($certsOk) { '证书与私钥已找到' } else { '缺少证书或私钥，8000 无法启动；8001 不受影响' }))) | Out-Null

    $envPath = Join-Path $script:BackendDir '.env'
    $envOk = (Test-Path -LiteralPath $envPath)
    $checks.Add((New-LauncherCheck 'env' '.env 配置' $(if ($envOk) { 'ok' } else { 'warn' }) $false $(if ($envOk) { $envPath } else { '缺少 ai-backend/.env；后端可能因缺少密钥或 API 配置而启动失败' }))) | Out-Null

    $dataDir = Join-Path $script:BackendDir 'data'
    $dataOk = (Test-Path -LiteralPath $dataDir)
    $checks.Add((New-LauncherCheck 'data' '数据目录' $(if ($dataOk) { 'ok' } else { 'warn' }) $false $(if ($dataOk) { $dataDir } else { '数据目录尚未创建，首次启动会自动创建' }))) | Out-Null

    foreach ($port in @(8000, 8001)) {
        $pids = @(Get-PortPids -Port $port -Fresh)
        $label = if ($port -eq 8000) { '8000 端口' } else { '8001 端口' }
        if ($pids.Count -eq 0) {
            $checks.Add((New-LauncherCheck "port$port" $label 'ok' $false '空闲')) | Out-Null
        } else {
            $owner = Get-ProcessCommandLine -ProcessId $pids[0]
            $isBackend = Test-CommandLineIsBackend -CommandLine $owner
            $status = if ($isBackend) { 'ok' } else { 'warn' }
            $text = if ($isBackend) { "本项目后端正在占用（PID $($pids[0])）" } else { "被其他程序占用（PID $($pids[0])），启动前需让出端口" }
            $checks.Add((New-LauncherCheck "port$port" $label $status $false $text)) | Out-Null
        }
    }

    $frpcOk = ($script:FrpcExe -and $script:FrpcToml)
    $checks.Add((New-LauncherCheck 'frpc' '内网隧道 frpc' $(if ($frpcOk) { 'ok' } else { 'warn' }) $false $(if ($frpcOk) { $script:FrpcExe } else { '缺少 frpc.exe 或 frpc.toml，跳过公网隧道' }))) | Out-Null

    return [pscustomobject]@{
        ok       = ($blocking.Count -eq 0)
        checks   = $checks.ToArray()
        blocking = $blocking.ToArray()
    }
}

function Get-LauncherStatus {
    param([switch]$SkipHealth)

    $python = Resolve-Python -Quiet
    $pythonInfo = [pscustomobject]@{
        ok      = [bool]$python
        path    = $python
        version = if ($python) { $script:PythonVersion } else { '' }
    }
    $services = @(
        Get-ServiceStatus -Key '8000' -SkipHealth:$SkipHealth
        Get-ServiceStatus -Key '8001' -SkipHealth:$SkipHealth
        Get-ServiceStatus -Key 'frpc' -SkipHealth:$SkipHealth
    )
    $backends = @($services | Where-Object { $_.key -in @('8000', '8001') })
    $ok = ($backends.Count -eq 2 -and @($backends | Where-Object { -not $_.healthy }).Count -eq 0)
    return [pscustomobject]@{
        ok           = $ok
        generated_at = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')
        python       = $pythonInfo
        services     = $services
        urls         = [pscustomobject]@{
            local   = $script:LocalUrl
            public  = $script:PublicUrl
            settings = 'http://127.0.0.1:8001/settings'
            docs     = 'http://127.0.0.1:8001/docs'
            admin   = $script:AdminUrl
        }
    }
}

function Start-DetachedProcess {
    param(
        [string]$FilePath,
        [string]$Arguments,
        [string]$WorkingDirectory,
        [string]$OutPath,
        [string]$ErrPath
    )

    New-Item -ItemType Directory -Force -Path $script:LauncherLogDir | Out-Null
    $inner = '"' + $FilePath + '" ' + $Arguments + ' > "' + $OutPath + '" 2> "' + $ErrPath + '"'
    $cmdLine = '/c start "" /b ' + $inner
    $cmdExe = $env:ComSpec
    if (-not $cmdExe) { $cmdExe = 'cmd.exe' }
    Start-Process -FilePath $cmdExe -ArgumentList $cmdLine -WorkingDirectory $WorkingDirectory -WindowStyle Hidden -PassThru -ErrorAction Stop | Out-Null
}

function Get-LogTail {
    param(
        [Parameter(Mandatory = $true)]
        [ValidateSet('8000', '8001', 'frpc')]
        [string]$Key,
        [int]$Lines = 20
    )

    $path = switch ($Key) {
        '8000' { Join-Path $script:LauncherLogDir 'backend-8000.err.log' }
        '8001' { Join-Path $script:LauncherLogDir 'backend-8001.err.log' }
        'frpc' { Join-Path $script:LauncherLogDir 'frpc.err.log' }
    }
    if (-not (Test-Path -LiteralPath $path)) { return @() }
    try { return @(Get-Content -LiteralPath $path -Tail $Lines -ErrorAction Stop) } catch { return @() }
}

function Start-Backend {
    param(
        [Parameter(Mandatory = $true)][int]$Port,
        [int]$TimeoutSec = 30
    )

    $python = Resolve-Python
    $tls = ($Port -eq 8000)
    if ($tls -and ((-not (Test-Path -LiteralPath $script:CertFile)) -or (-not (Test-Path -LiteralPath $script:KeyFile)))) {
        throw "缺 TLS 证书，无法启动 8000：$script:CertFile / $script:KeyFile"
    }

    $key = [string]$Port
    $outPath = Join-Path $script:LauncherLogDir "backend-$key.out.log"
    $errPath = Join-Path $script:LauncherLogDir "backend-$key.err.log"
    New-Item -ItemType Directory -Force -Path $script:LauncherLogDir | Out-Null

    $hostAddress = if ($tls) { '0.0.0.0' } else { '127.0.0.1' }
    $argString = "-m uvicorn api_gateway:app --host $hostAddress --port $Port --workers 1"
    if ($tls) {
        $argString += " --ssl-keyfile `"$script:KeyFile`" --ssl-certfile `"$script:CertFile`""
    }

    $oldPrewarm = $env:PAST_MEMORY_PREWARM
    $oldUnbuffered = $env:PYTHONUNBUFFERED
    try {
        if ($tls) { $env:PAST_MEMORY_PREWARM = '1' } else { $env:PAST_MEMORY_PREWARM = '0' }
        $env:PYTHONUNBUFFERED = '1'
        Start-DetachedProcess -FilePath $python -Arguments $argString -WorkingDirectory $script:BackendDir -OutPath $outPath -ErrPath $errPath
    } finally {
        if ($null -eq $oldPrewarm) { Remove-Item Env:PAST_MEMORY_PREWARM -ErrorAction SilentlyContinue }
        else { $env:PAST_MEMORY_PREWARM = $oldPrewarm }
        if ($null -eq $oldUnbuffered) { Remove-Item Env:PYTHONUNBUFFERED -ErrorAction SilentlyContinue }
        else { $env:PYTHONUNBUFFERED = $oldUnbuffered }
    }

    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    $pidValue = 0
    while ((Get-Date) -lt $deadline) {
        $pids = @(Get-PortPids -Port $Port -Fresh)
        if ($pids.Count -gt 0) {
            $pidValue = [int]$pids[0]
            break
        }
        Start-Sleep -Milliseconds 500
    }

    if ($pidValue -eq 0) {
        $tail = (Get-LogTail -Key $key -Lines 16) -join "`n"
        throw "启动 $Port 失败，端口未监听。日志：`n$tail"
    }

    $health = $null
    $healthDeadline = (Get-Date).AddSeconds([Math]::Min(8, [Math]::Max(2, $TimeoutSec)))
    while ((Get-Date) -lt $healthDeadline) {
        $health = Get-HealthCode -Url $(if ($tls) { 'https://127.0.0.1:8000/health' } else { 'http://127.0.0.1:8001/health' }) -TimeoutSec 2
        if ($health -eq 200) { break }
        Start-Sleep -Milliseconds 500
    }

    $healthy = ($health -eq 200)
    Write-LauncherActionLog "启动 $Port 成功，PID=$pidValue，健康检查=$(if ($healthy) { 'ok' } else { '未通过' })"
    return [pscustomobject]@{
        key     = $key
        status  = 'started'
        pid     = $pidValue
        healthy = $healthy
        health  = $health
        message = if ($healthy) { "$Port 已启动" } else { "$Port 已启动，但健康检查未通过" }
    }
}

function Start-Frpc {
    if ((-not $script:FrpcExe) -or (-not $script:FrpcToml)) {
        return [pscustomobject]@{ key = 'frpc'; status = 'skipped'; pid = $null; healthy = $false; message = '未找到 frpc.exe 或 frpc.toml，已跳过' }
    }

    $outPath = Join-Path $script:LauncherLogDir 'frpc.out.log'
    $errPath = Join-Path $script:LauncherLogDir 'frpc.err.log'
    Start-DetachedProcess -FilePath $script:FrpcExe -Arguments '-c "frpc.toml"' -WorkingDirectory $script:FrpcDir -OutPath $outPath -ErrPath $errPath
    Start-Sleep -Milliseconds 600
    $known = @(Get-FrpcProcesses | Where-Object { $_.known })
    $pidValue = if ($known.Count -gt 0) { [int]$known[0].id } else { $null }
    Write-LauncherActionLog "启动 frpc，PID=$(if ($pidValue) { $pidValue } else { '未回查到' })"
    return [pscustomobject]@{ key = 'frpc'; status = if ($pidValue) { 'started' } else { 'unknown' }; pid = $pidValue; healthy = [bool]$pidValue; message = if ($pidValue) { 'frpc 已启动' } else { 'frpc 启动命令已发出，未回查到 PID' } }
}

function Start-All {
    param([int]$TimeoutSec = 30)

    $results = New-Object System.Collections.Generic.List[object]
    $ok = $true
    foreach ($port in @(8000, 8001)) {
        $before = Get-ServiceStatus -Key ([string]$port)
        if ($before.running) {
            if (-not $before.isBackend) {
                $results.Add([pscustomobject]@{ key = [string]$port; status = 'failed'; pid = $before.pid; healthy = $false; message = $before.detail }) | Out-Null
                $ok = $false
                continue
            }
            if ($before.healthy) {
                $results.Add([pscustomobject]@{ key = [string]$port; status = 'skipped'; pid = $before.pid; healthy = $true; message = '已在运行且健康，跳过' }) | Out-Null
            } else {
                $results.Add([pscustomobject]@{ key = [string]$port; status = 'skipped'; pid = $before.pid; healthy = $false; message = '已在运行但健康检查未通过；如需修复请点“重启全部”' }) | Out-Null
                $ok = $false
            }
            continue
        }

        try {
            $result = Start-Backend -Port $port -TimeoutSec $TimeoutSec
            $results.Add($result) | Out-Null
            if (-not $result.healthy) { $ok = $false }
        } catch {
            $results.Add([pscustomobject]@{ key = [string]$port; status = 'failed'; pid = $null; healthy = $false; message = $_.Exception.Message }) | Out-Null
            $ok = $false
        }
    }

    $frpcStatus = Get-ServiceStatus -Key 'frpc'
    if ($frpcStatus.running -and $frpcStatus.healthy) {
        $results.Add([pscustomobject]@{ key = 'frpc'; status = 'skipped'; pid = $frpcStatus.pid; healthy = $true; message = '已在运行，跳过' }) | Out-Null
    } else {
        try {
            $frpcResult = Start-Frpc
            $results.Add($frpcResult) | Out-Null
        } catch {
            $results.Add([pscustomobject]@{ key = 'frpc'; status = 'failed'; pid = $null; healthy = $false; message = $_.Exception.Message }) | Out-Null
            # frpc 是可选组件，失败不改变整体 ok
        }
    }

    return [pscustomobject]@{
        ok       = $ok
        action   = 'start'
        services = $results.ToArray()
        message  = if ($ok) { '启动完成' } else { '有服务未达到健康状态' }
    }
}

function Stop-Backend {
    param([Parameter(Mandatory = $true)][int]$Port)

    $stopped = New-Object System.Collections.Generic.List[int]
    $skipped = New-Object System.Collections.Generic.List[int]
    foreach ($pidValue in @(Get-PortPids -Port $Port -Fresh)) {
        if (Test-ProcessIsBackend -ProcessId $pidValue) {
            try {
                Stop-Process -Id $pidValue -Force -ErrorAction Stop
                $stopped.Add($pidValue) | Out-Null
                Write-LauncherActionLog "停止 $Port 后端进程 PID=$pidValue"
            } catch {
                $skipped.Add($pidValue) | Out-Null
                Write-LauncherActionLog "停止 $Port 进程 PID=$pidValue 失败：$($_.Exception.Message)"
            }
        } else {
            $skipped.Add($pidValue) | Out-Null
            Write-LauncherActionLog "端口 $Port 的 PID=$pidValue 不是本项目后端，未结束"
        }
    }

    $deadline = (Get-Date).AddSeconds(3)
    while ((Get-Date) -lt $deadline -and (Test-PortOpen -Port $Port)) {
        Start-Sleep -Milliseconds 300
    }

    return [pscustomobject]@{
        key     = [string]$Port
        status  = if ($stopped.Count -gt 0) { 'stopped' } elseif ($skipped.Count -gt 0) { 'skipped' } else { 'not-running' }
        pid     = if ($stopped.Count -gt 0) { $stopped[0] } else { $null }
        healthy = $false
        message = if ($stopped.Count -gt 0) { "已停止 PID $($stopped -join ', ')" } elseif ($skipped.Count -gt 0) { "端口被非本项目进程占用，未结束 PID $($skipped -join ', ')" } else { '未运行' }
    }
}

function Stop-Frpc {
    $known = @(Get-FrpcProcesses | Where-Object { $_.known })
    $stopped = New-Object System.Collections.Generic.List[int]
    foreach ($item in $known) {
        try {
            Stop-Process -Id $item.id -Force -ErrorAction Stop
            $stopped.Add($item.id) | Out-Null
            Write-LauncherActionLog "停止 frpc PID=$($item.id)"
        } catch { }
    }
    return [pscustomobject]@{
        key     = 'frpc'
        status  = if ($stopped.Count -gt 0) { 'stopped' } elseif ($known.Count -gt 0) { 'skipped' } else { 'not-running' }
        pid     = if ($stopped.Count -gt 0) { $stopped[0] } else { $null }
        healthy = $false
        message = if ($stopped.Count -gt 0) { "已停止 PID $($stopped -join ', ')" } elseif ($known.Count -gt 0) { '存在 frpc 进程但停止失败' } else { '未运行' }
    }
}

function Stop-All {
    $results = New-Object System.Collections.Generic.List[object]
    foreach ($port in @(8000, 8001)) {
        $results.Add((Stop-Backend -Port $port)) | Out-Null
    }
    $results.Add((Stop-Frpc)) | Out-Null
    $failed = @($results | Where-Object { $_.status -eq 'skipped' })
    return [pscustomobject]@{
        ok       = ($failed.Count -eq 0)
        action   = 'stop'
        services = $results.ToArray()
        message  = if ($failed.Count -eq 0) { '停止完成' } else { '有端口被非本项目进程占用，未误杀' }
    }
}

function Restart-All {
    param([int]$TimeoutSec = 30)

    $stopResult = Stop-All
    Start-Sleep -Milliseconds 800
    $startResult = Start-All -TimeoutSec $TimeoutSec
    return [pscustomobject]@{
        ok       = $startResult.ok
        action   = 'restart'
        services = @($startResult.services)
        stop     = $stopResult
        message  = if ($startResult.ok) { '重启完成' } else { '重启后仍有服务未健康' }
    }
}

function Open-LauncherUrl {
    param(
        [Parameter(Mandatory = $true)]
        [ValidateSet('local', 'public', 'settings', 'docs', 'forum', 'admin')]
        [string]$Target
    )

    $url = switch ($Target) {
        'local' { $script:LocalUrl }
        'public' { $script:PublicUrl }
        'settings' { 'http://127.0.0.1:8001/settings' }
        'docs' { 'http://127.0.0.1:8001/docs' }
        'forum' { 'https://zhishu.owo.lat/campus-forum/' }
        'admin' { $script:AdminUrl }
    }
    Start-Process -FilePath $url -ErrorAction Stop | Out-Null
    return [pscustomobject]@{ ok = $true; action = 'open'; target = $Target; url = $url }
}

function Get-LauncherLog {
    param(
        [ValidateSet('all', '8000', '8001', 'frpc')][string]$Service = 'all',
        [int]$Lines = 20
    )

    $keys = if ($Service -eq 'all') { @('8000', '8001', 'frpc') } else { @($Service) }
    $entries = New-Object System.Collections.Generic.List[object]
    foreach ($key in $keys) {
        foreach ($line in @(Get-LogTail -Key $key -Lines $Lines)) {
            $entries.Add([pscustomobject]@{ service = $key; line = $line }) | Out-Null
        }
    }
    return $entries.ToArray()
}
