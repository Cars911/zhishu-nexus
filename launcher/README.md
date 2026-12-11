# 智枢启动器（新版双入口）

`launcher/` 下是一套独立的启动器实现，和旧的 `智枢控制台.*` 并行保留，互不覆盖。

## 两个入口

| 版本 | 根目录入口 | 实现 | 适合 |
|---|---|---|---|
| GUI | `启动智枢.cmd` | `launcher/gui.ps1` | 日常双击使用 |
| CLI | `启动智枢CLI.cmd` | `launcher/cli.ps1` | 终端、脚本、运维 |

GUI 的 `.cmd` 只是双击包装：隐藏 PowerShell 宿主窗口并打开 WinForms 界面。真正的启停、健康检查和日志逻辑在 `launcher/core.ps1`，GUI 与 CLI 共用同一套。

## GUI 版

双击项目根目录的 `启动智枢.cmd`。

界面包含：

- 8000 / 8001 / frpc 三张状态卡：PID、健康状态、HTTP 状态码；
- 启动全部、重启全部、停止全部、自检、刷新；
- 打开本机、打开公网、打开设置；
- 运行日志区域，显示后台操作结果与最近的后端日志。

耗时操作会在后台 PowerShell 进程中执行，界面不会因为 uvicorn 启动而卡住。

## CLI 版

```powershell
.\启动智枢CLI.cmd status
.\启动智枢CLI.cmd start
.\启动智枢CLI.cmd stop
.\启动智枢CLI.cmd restart
.\启动智枢CLI.cmd check

.\启动智枢CLI.cmd logs -Service 8000 -Lines 30
.\启动智枢CLI.cmd logs -Service all -Lines 20

.\启动智枢CLI.cmd open -Target local
.\启动智枢CLI.cmd open -Target public
.\启动智枢CLI.cmd open -Target settings
.\启动智枢CLI.cmd open -Target docs
```

脚本和运维工具需要机器可读结果时加 `-Json`：

```powershell
.\启动智枢CLI.cmd status -Json
.\启动智枢CLI.cmd start -Json
.\启动智枢CLI.cmd check -Json
```

`-TimeoutSec` 控制启动等待时间，默认 30 秒。

## 服务与行为

- **8000**：TLS 公网入口，使用 `.nginx/certs/zhishu.fullchain.pem` 与 `zhishu.key`，健康检查 `/health`。
- **8001**：本机明文入口，健康检查 `/health`。
- **frpc**：可选内网隧道；找不到 `frpc.exe` 或 `frpc.toml` 时只跳过，不影响本机入口。
- **已在运行且健康**：`start` 直接跳过，不重复拉起。
- **端口被其他程序占用**：只报告冲突；`stop` 不会结束非本项目进程。
- **停止判定**：检查进程命令行，只有包含 `uvicorn` 与 `api_gateway:app` 的进程才会被结束。
- **单点失败隔离**：8000 失败不影响 8001；frpc 失败不影响整体启动结果。

## 日志

启动器自己的日志在 `logs/launcher/`：

| 文件 | 内容 |
|---|---|
| `backend-8000.out.log` / `.err.log` | 8000 TLS 后端 |
| `backend-8001.out.log` / `.err.log` | 8001 本机后端 |
| `frpc.out.log` / `.err.log` | 内网隧道 |
| `actions.log` | 启动、停止、重启的操作记录 |

## 前置条件

- Windows 10/11，自带 Windows PowerShell 5.1 或 PowerShell 7；
- Python 3.12，且已安装 `uvicorn`（可用 `NEXUS_PYTHON` 指定解释器）；
- 8000 需要 TLS 证书；只使用 8001 时可以没有证书。

## 和旧控制台的关系

旧的 `智枢控制台.cmd` / `智枢控制台.ps1` 未改动，仍可继续使用；新版入口不会修改旧脚本，也不会清理旧日志。两套启动器都会识别 8000 / 8001 上属于本项目的 uvicorn 进程，因此可以交替使用，但同一时间只建议运行其中一套界面。
