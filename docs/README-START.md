# 快速开始（PowerShell 版）

> 2026-12-04 起，桌面启动只剩一个入口：双击根目录 `智枢控制台.cmd`，或直接运行 `智枢控制台.ps1`。
> `智枢控制台.cmd` 只是隐藏 PowerShell 窗口的双击包装，逻辑全在 `智枢控制台.ps1`。

## 第一次准备

1. 安装 Python 3.12。
2. 在项目根目录执行：

```powershell
py -3.12 -m pip install -r ai-backend\requirements.txt
Copy-Item ai-backend\.env.example ai-backend\.env
```

3. 编辑 `ai-backend\.env`，至少填写 `ARCHIVE_MASTER_KEY`、`STORAGE_MASTER_KEY`、`JWT_SECRET`。
4. 把 TLS 证书放到 `.nginx\certs\zhishu.fullchain.pem` 和 `zhishu.key`；没有证书也能只启动本机 8001。

## 启动

- **双击**：`智枢控制台.cmd`
- **PowerShell**：

```powershell
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File .\智枢控制台.ps1
```

- **只跑自检，不开界面**：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\智枢控制台.ps1 -Headless -Action SelfCheck -AsJson
```

## 目录

- `ai-backend\`：FastAPI 后端、模型适配、数据库与业务
- `app\`：原生 Flutter 客户端
- `logs\`：后端、隧道、GUI 和重启日志
- `docs\`：架构、交接、启动器说明；历史文档在 `docs\archive\`
