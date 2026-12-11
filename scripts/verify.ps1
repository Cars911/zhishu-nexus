#Requires -Version 5.1
<#
  智枢 Nexus AI · 基线校验（Windows 封装，只读）
  用法:
      powershell -ExecutionPolicy Bypass -File scripts\verify.ps1
  说明:
      项目依赖装在系统 Python 3.12；PATH 里的 python 可能是无依赖的 3.13，
      因此这里显式用 py -3.12 调起 verify.py。退出码 0 = 硬性校验全过。
#>
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
Push-Location $Root
try {
    & py -3.12 (Join-Path $PSScriptRoot 'verify.py')
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}
