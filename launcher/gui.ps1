<#
智枢启动器 · 图形界面版
=====================
双击根目录的“启动智枢.cmd”即可打开。
界面只负责展示与操作，真正的启停逻辑与 CLI 共用 launcher/core.ps1。
#>

param([switch]$CheckOnly)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'core.ps1')

if ($CheckOnly) {
    Write-Output 'gui-check-ok'
    exit 0
}

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()

$ColorBg = [System.Drawing.Color]::FromArgb(13, 27, 25)
$ColorPanel = [System.Drawing.Color]::FromArgb(22, 51, 46)
$ColorPanelSoft = [System.Drawing.Color]::FromArgb(18, 43, 39)
$ColorText = [System.Drawing.Color]::FromArgb(235, 242, 236)
$ColorMuted = [System.Drawing.Color]::FromArgb(157, 178, 166)
$ColorGold = [System.Drawing.Color]::FromArgb(226, 197, 124)
$ColorGreen = [System.Drawing.Color]::FromArgb(139, 204, 160)
$ColorYellow = [System.Drawing.Color]::FromArgb(226, 190, 112)
$ColorRed = [System.Drawing.Color]::FromArgb(225, 137, 122)
$ColorGray = [System.Drawing.Color]::FromArgb(117, 139, 128)

$script:Buttons = New-Object System.Collections.Generic.List[object]
$script:Cards = @{}
$script:Async = $null
$script:RefreshTimer = $null
$script:JobTimer = $null

function New-UiFont {
    param([double]$Size = 9, [switch]$Bold)
    $style = if ($Bold) { [System.Drawing.FontStyle]::Bold } else { [System.Drawing.FontStyle]::Regular }
    return New-Object System.Drawing.Font('Microsoft YaHei UI', $Size, $style, [System.Drawing.GraphicsUnit]::Point)
}

function Get-StateLabel {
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

function Get-StateColor {
    param([string]$Status)
    switch ($Status) {
        'healthy' { return $ColorGreen }
        'unhealthy' { return $ColorYellow }
        'conflict' { return $ColorRed }
        'stopped' { return $ColorGray }
        'unknown' { return $ColorYellow }
        default { return $ColorMuted }
    }
}

function Add-UiCard {
    param(
        [string]$Key,
        [string]$Title,
        [int]$X,
        [int]$Y
    )

    $panel = New-Object System.Windows.Forms.Panel
    $panel.Location = New-Object System.Drawing.Point($X, $Y)
    $panel.Size = New-Object System.Drawing.Size(278, 126)
    $panel.BackColor = $ColorPanel
    $panel.BorderStyle = [System.Windows.Forms.BorderStyle]::FixedSingle
    $script:Form.Controls.Add($panel)

    $dot = New-Object System.Windows.Forms.Label
    $dot.Text = '●'
    $dot.Font = New-UiFont -Size 14
    $dot.ForeColor = $ColorGray
    $dot.Location = New-Object System.Drawing.Point(12, 8)
    $dot.Size = New-Object System.Drawing.Size(24, 24)
    $panel.Controls.Add($dot)

    $titleLabel = New-Object System.Windows.Forms.Label
    $titleLabel.Text = $Title
    $titleLabel.Font = New-UiFont -Size 10 -Bold
    $titleLabel.ForeColor = $ColorText
    $titleLabel.Location = New-Object System.Drawing.Point(38, 8)
    $titleLabel.Size = New-Object System.Drawing.Size(226, 24)
    $panel.Controls.Add($titleLabel)

    $state = New-Object System.Windows.Forms.Label
    $state.Text = '读取中…'
    $state.Font = New-UiFont -Size 9 -Bold
    $state.ForeColor = $ColorMuted
    $state.Location = New-Object System.Drawing.Point(14, 44)
    $state.Size = New-Object System.Drawing.Size(248, 20)
    $panel.Controls.Add($state)

    $meta = New-Object System.Windows.Forms.Label
    $meta.Text = '正在读取状态'
    $meta.Font = New-UiFont -Size 8.5
    $meta.ForeColor = $ColorMuted
    $meta.Location = New-Object System.Drawing.Point(14, 70)
    $meta.Size = New-Object System.Drawing.Size(248, 42)
    $panel.Controls.Add($meta)

    $script:Cards[$Key] = [pscustomobject]@{
        panel = $panel
        dot   = $dot
        state = $state
        meta  = $meta
    }
}

function Add-UiButton {
    param(
        [string]$Text,
        [int]$X,
        [int]$Y,
        [int]$Width = 104,
        [scriptblock]$OnClick
    )

    $button = New-Object System.Windows.Forms.Button
    $button.Text = $Text
    $button.Location = New-Object System.Drawing.Point($X, $Y)
    $button.Size = New-Object System.Drawing.Size($Width, 34)
    $button.FlatStyle = [System.Windows.Forms.FlatStyle]::Flat
    $button.FlatAppearance.BorderSize = 1
    $button.FlatAppearance.BorderColor = [System.Drawing.Color]::FromArgb(62, 96, 83)
    $button.BackColor = $ColorPanelSoft
    $button.ForeColor = $ColorText
    $button.Font = New-UiFont -Size 9
    $button.Cursor = [System.Windows.Forms.Cursors]::Hand
    $button.Add_Click($OnClick)
    $script:Form.Controls.Add($button)
    $script:Buttons.Add($button) | Out-Null
    return $button
}

$script:Form = New-Object System.Windows.Forms.Form
$script:Form.Text = '智枢启动器'
$script:Form.ClientSize = New-Object System.Drawing.Size(900, 680)
$script:Form.StartPosition = [System.Windows.Forms.FormStartPosition]::CenterScreen
$script:Form.FormBorderStyle = [System.Windows.Forms.FormBorderStyle]::FixedSingle
$script:Form.MaximizeBox = $false
$script:Form.BackColor = $ColorBg
$script:Form.ForeColor = $ColorText
$script:Form.Font = New-UiFont -Size 9

$accent = New-Object System.Windows.Forms.Panel
$accent.Location = New-Object System.Drawing.Point(0, 0)
$accent.Size = New-Object System.Drawing.Size(900, 3)
$accent.BackColor = $ColorGold
$script:Form.Controls.Add($accent)

$title = New-Object System.Windows.Forms.Label
$title.Text = '智枢启动器'
$title.Font = New-UiFont -Size 18 -Bold
$title.ForeColor = $ColorText
$title.Location = New-Object System.Drawing.Point(24, 18)
$title.Size = New-Object System.Drawing.Size(260, 32)
$script:Form.Controls.Add($title)

$subtitle = New-Object System.Windows.Forms.Label
$subtitle.Text = '8000 TLS 公网入口 · 8001 本机明文入口 · frpc 可选隧道'
$subtitle.Font = New-UiFont -Size 9
$subtitle.ForeColor = $ColorMuted
$subtitle.Location = New-Object System.Drawing.Point(26, 52)
$subtitle.Size = New-Object System.Drawing.Size(560, 20)
$script:Form.Controls.Add($subtitle)

$script:Overall = New-Object System.Windows.Forms.Label
$script:Overall.Text = '正在读取状态'
$script:Overall.Font = New-UiFont -Size 9 -Bold
$script:Overall.ForeColor = $ColorMuted
$script:Overall.TextAlign = [System.Drawing.ContentAlignment]::MiddleRight
$script:Overall.Location = New-Object System.Drawing.Point(650, 28)
$script:Overall.Size = New-Object System.Drawing.Size(226, 24)
$script:Form.Controls.Add($script:Overall)

Add-UiCard -Key '8000' -Title '公网后端 8000' -X 24 -Y 94
Add-UiCard -Key '8001' -Title '本机后端 8001' -X 311 -Y 94
Add-UiCard -Key 'frpc' -Title '内网隧道 frpc' -X 598 -Y 94

$btnStart = Add-UiButton -Text '启动全部' -X 24 -Y 238 -Width 104 -OnClick {
    Start-ActionProcess -ActionName 'start' -Label '正在启动 8000 / 8001 / frpc…'
}
$btnRestart = Add-UiButton -Text '重启全部' -X 136 -Y 238 -Width 104 -OnClick {
    Start-ActionProcess -ActionName 'restart' -Label '正在重启全部服务…'
}
$btnStop = Add-UiButton -Text '停止全部' -X 248 -Y 238 -Width 104 -OnClick {
    $answer = [System.Windows.Forms.MessageBox]::Show(
        '确定停止 8000、8001 与 frpc 吗？' + "`r`n" + '只会停止确认属于本项目的进程。',
        '智枢启动器',
        [System.Windows.Forms.MessageBoxButtons]::YesNo,
        [System.Windows.Forms.MessageBoxIcon]::Question
    )
    if ($answer -eq [System.Windows.Forms.DialogResult]::Yes) {
        Start-ActionProcess -ActionName 'stop' -Label '正在停止服务…'
    }
}
$btnCheck = Add-UiButton -Text '自检' -X 360 -Y 238 -Width 80 -OnClick {
    Start-ActionProcess -ActionName 'check' -Label '正在执行启动前自检…'
}
$btnRefresh = Add-UiButton -Text '刷新' -X 448 -Y 238 -Width 80 -OnClick {
    Update-Dashboard -WithHealth $true
}
$btnLocal = Add-UiButton -Text '打开本机' -X 532 -Y 238 -Width 100 -OnClick {
    try { Open-LauncherUrl -Target 'local' | Out-Null; Set-Log '已在本机浏览器打开 127.0.0.1:8001' } catch { Set-Log ('打开失败：' + $_.Exception.Message) }
}
$btnPublic = Add-UiButton -Text '打开公网' -X 640 -Y 238 -Width 100 -OnClick {
    try { Open-LauncherUrl -Target 'public' | Out-Null; Set-Log '已在浏览器打开 zhishu.owo.lat' } catch { Set-Log ('打开失败：' + $_.Exception.Message) }
}
$btnSettings = Add-UiButton -Text '打开设置' -X 748 -Y 238 -Width 128 -OnClick {
    try { Open-LauncherUrl -Target 'settings' | Out-Null; Set-Log '已打开设置页' } catch { Set-Log ('打开失败：' + $_.Exception.Message) }
}

$logTitle = New-Object System.Windows.Forms.Label
$logTitle.Text = '运行日志'
$logTitle.Font = New-UiFont -Size 9 -Bold
$logTitle.ForeColor = $ColorText
$logTitle.Location = New-Object System.Drawing.Point(24, 292)
$logTitle.Size = New-Object System.Drawing.Size(120, 20)
$script:Form.Controls.Add($logTitle)

$script:LogBox = New-Object System.Windows.Forms.TextBox
$script:LogBox.Multiline = $true
$script:LogBox.ReadOnly = $true
$script:LogBox.ScrollBars = [System.Windows.Forms.ScrollBars]::Vertical
$script:LogBox.BackColor = [System.Drawing.Color]::FromArgb(8, 20, 18)
$script:LogBox.ForeColor = [System.Drawing.Color]::FromArgb(201, 215, 206)
$script:LogBox.BorderStyle = [System.Windows.Forms.BorderStyle]::FixedSingle
$script:LogBox.Font = New-Object System.Drawing.Font('Consolas', 9)
$script:LogBox.Location = New-Object System.Drawing.Point(24, 316)
$script:LogBox.Size = New-Object System.Drawing.Size(852, 270)
$script:Form.Controls.Add($script:LogBox)

$script:Footer = New-Object System.Windows.Forms.Label
$script:Footer.Text = '准备就绪'
$script:Footer.Font = New-UiFont -Size 8.5
$script:Footer.ForeColor = $ColorMuted
$script:Footer.Location = New-Object System.Drawing.Point(24, 604)
$script:Footer.Size = New-Object System.Drawing.Size(852, 20)
$script:Form.Controls.Add($script:Footer)

function Set-Log {
    param([string]$Text)
    if (-not $script:LogBox) { return }
    $line = '[{0}] {1}' -f (Get-Date -Format 'HH:mm:ss'), $Text
    $script:LogBox.AppendText($line + "`r`n")
    $script:LogBox.SelectionStart = $script:LogBox.TextLength
    $script:LogBox.ScrollToCaret()
}

function Set-Busy {
    param([bool]$Busy)
    foreach ($button in $script:Buttons) { $button.Enabled = -not $Busy }
    if ($Busy) { $script:Form.Cursor = [System.Windows.Forms.Cursors]::WaitCursor }
    else { $script:Form.Cursor = [System.Windows.Forms.Cursors]::Default }
}

function Get-HostPowerShell {
    $candidate = Join-Path $PSHOME 'powershell.exe'
    if (Test-Path -LiteralPath $candidate) { return $candidate }
    $candidate = Join-Path $PSHOME 'pwsh.exe'
    if (Test-Path -LiteralPath $candidate) { return $candidate }
    $found = Get-Command 'powershell.exe' -ErrorAction SilentlyContinue
    if ($found) { return $found.Source }
    return 'powershell.exe'
}

function Start-ActionProcess {
    param([string]$ActionName, [string]$Label)

    if ($script:Async) {
        Set-Log '已有操作在进行，请稍候。'
        return
    }

    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $outPath = Join-Path $script:LauncherLogDir ("job-$ActionName-$stamp.json")
    $errPath = Join-Path $script:LauncherLogDir ("job-$ActionName-$stamp.err.log")
    $cliPath = Join-Path $PSScriptRoot 'cli.ps1'
    $hostExe = Get-HostPowerShell
    $arguments = '-NoLogo -NoProfile -ExecutionPolicy Bypass -File "' + $cliPath + '" -Action ' + $ActionName + ' -Json'
    try {
        $process = Start-Process -FilePath $hostExe -ArgumentList $arguments -WorkingDirectory $script:Root -WindowStyle Hidden -RedirectStandardOutput $outPath -RedirectStandardError $errPath -PassThru -ErrorAction Stop
    } catch {
        Set-Log ('无法启动后台任务：' + $_.Exception.Message)
        return
    }

    $script:Async = [pscustomobject]@{
        action  = $ActionName
        process = $process
        outPath = $outPath
        errPath = $errPath
        label   = $Label
    }
    $script:Overall.Text = $Label
    $script:Overall.ForeColor = $ColorYellow
    $script:Footer.Text = $Label
    Set-Busy $true
    Set-Log $Label
}

function Complete-ActionProcess {
    if (-not $script:Async) { return }
    $job = $script:Async
    $outText = ''
    $errText = ''
    try { if (Test-Path -LiteralPath $job.outPath) { $outText = Get-Content -LiteralPath $job.outPath -Raw -ErrorAction Stop } } catch { }
    try { if (Test-Path -LiteralPath $job.errPath) { $errText = Get-Content -LiteralPath $job.errPath -Raw -ErrorAction Stop } } catch { }

    $data = $null
    try { if (-not [string]::IsNullOrWhiteSpace($outText)) { $data = $outText | ConvertFrom-Json } } catch { }

    if ($data) {
        if ($data.PSObject.Properties['error'] -and $data.error) {
            Set-Log ('操作失败：' + $data.error)
        }
        if ($data.PSObject.Properties['services'] -and $data.services) {
            foreach ($item in @($data.services)) {
                $state = Get-StateLabel -Status $item.status
                Set-Log ("{0}  {1}  {2}" -f $item.key, $state, $item.message)
            }
        }
        if ($data.PSObject.Properties['checks'] -and $data.checks) {
            foreach ($item in @($data.checks)) {
                Set-Log ("[{0}] {1}：{2}" -f $item.status, $item.label, $item.message)
            }
        }
        if ($data.PSObject.Properties['message'] -and $data.message) {
            Set-Log $data.message
        }
    } elseif (-not [string]::IsNullOrWhiteSpace($errText)) {
        Set-Log ('后台任务错误：' + $errText.Trim())
    } else {
        Set-Log '操作结束，但没有返回可解析的结果。'
    }

    if (-not $data -and $job.process.ExitCode -ne 0) {
        Set-Log ("后台任务退出码：{0}" -f $job.process.ExitCode)
    }

    foreach ($path in @($job.outPath, $job.errPath)) {
        try { if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue } } catch { }
    }

    $script:Async = $null
    Set-Busy $false
    Update-Dashboard -WithHealth $true
    Set-Log '操作完成。'
}

function Update-Dashboard {
    param([bool]$WithHealth = $false)

    try {
        $status = if ($WithHealth) { Get-LauncherStatus } else { Get-LauncherStatus -SkipHealth }
        $script:LastStatus = $status

        foreach ($key in @('8000', '8001', 'frpc')) {
            $card = $script:Cards[$key]
            $item = @($status.services | Where-Object { $_.key -eq $key } | Select-Object -First 1)
            if (-not $item -or $item.Count -eq 0) { continue }
            $service = $item[0]
            $color = Get-StateColor -Status $service.status
            $card.dot.ForeColor = $color
            $card.state.ForeColor = $color
            $card.state.Text = (Get-StateLabel -Status $service.status)
            $pidText = if ($service.pid) { "PID $($service.pid)" } else { 'PID -' }
            if ($key -eq 'frpc') {
                $card.meta.Text = $pidText + "`r`n" + $service.detail
            } else {
                $healthText = if ($service.health) { "HTTP $($service.health)" } else { '无健康响应' }
                $card.meta.Text = $pidText + "`r`n" + $service.detail + " · " + $healthText
            }
        }

        if ($status.ok) {
            $script:Overall.Text = '全部健康'
            $script:Overall.ForeColor = $ColorGreen
        } else {
            $script:Overall.Text = '有服务未就绪'
            $script:Overall.ForeColor = $ColorYellow
        }
        $script:Footer.Text = 'Python：' + $(if ($status.python.ok) { $status.python.path } else { '未找到' }) + '    本机：' + $status.urls.local
    } catch {
        $script:Overall.Text = '状态读取失败'
        $script:Overall.ForeColor = $ColorRed
        $script:Footer.Text = $_.Exception.Message
        Write-LauncherActionLog ('GUI 状态读取失败：' + $_.Exception.Message)
    }
}

$script:RefreshTimer = New-Object System.Windows.Forms.Timer
$script:RefreshTimer.Interval = 10000
$script:RefreshTimer.Add_Tick({
    if (-not $script:Async) { Update-Dashboard -WithHealth $true }
})
$script:RefreshTimer.Start()

$script:JobTimer = New-Object System.Windows.Forms.Timer
$script:JobTimer.Interval = 400
$script:JobTimer.Add_Tick({
    if ($script:Async -and $script:Async.process -and $script:Async.process.HasExited) {
        Complete-ActionProcess
    }
})
$script:JobTimer.Start()

$script:Form.Add_Shown({
    Set-Log '智枢启动器已就绪。'
    $recent = Get-LauncherLog -Service 'all' -Lines 8
    foreach ($entry in @($recent)) { Set-Log ("[" + $entry.service + "] " + $entry.line) }
    Update-Dashboard -WithHealth $true
})

$script:Form.Add_FormClosing({
    if ($script:Async -and $script:Async.process -and -not $script:Async.process.HasExited) {
        try { Stop-Process -Id $script:Async.process.Id -Force -ErrorAction SilentlyContinue } catch { }
    }
})

[void]$script:Form.ShowDialog()
