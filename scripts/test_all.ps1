# 一次跑完「根目录脚本测试 + 后端全量」，并给出统一的退出码。
#
# 用法（仓库根目录）：
#   powershell -ExecutionPolicy Bypass -File scripts/test_all.ps1
#   powershell -ExecutionPolicy Bypass -File scripts/test_all.ps1 -Fast   # 只跑根目录
#
# 为什么不是一句 pytest：仓库里有两个同名顶层包（根 schemas/ 与 ai-backend/schemas.py），
# 一起收集会互相覆盖 sys.path，见根 pytest.ini 的注释。
param(
    [switch]$Fast,
    [string]$Python = "python"
)

$ErrorActionPreference = 'Continue'
$repo = Split-Path -Parent $PSScriptRoot
$failed = 0
$started = Get-Date

Write-Host "== 1/2 根目录脚本测试" -ForegroundColor Cyan
Push-Location $repo
& $Python -m pytest -q -p no:cacheprovider 2>&1 | Select-Object -Last 3
if ($LASTEXITCODE -ne 0) { $failed = 1; Write-Host "根目录测试失败" -ForegroundColor Red }
Pop-Location

if (-not $Fast) {
    Write-Host "== 2/2 后端全量（ai-backend）" -ForegroundColor Cyan
    Push-Location (Join-Path $repo 'ai-backend')
    & $Python -m pytest -q -p no:cacheprovider 2>&1 | Select-Object -Last 3
    if ($LASTEXITCODE -ne 0) { $failed = 1; Write-Host "后端测试失败" -ForegroundColor Red }
    Pop-Location
}

$elapsed = [int]((Get-Date) - $started).TotalSeconds
if ($failed -eq 0) {
    Write-Host "ALL GREEN（${elapsed}s）" -ForegroundColor Green
} else {
    Write-Host "FAILED（${elapsed}s）" -ForegroundColor Red
}
exit $failed
