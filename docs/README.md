# 文档中心（docs/）

本目录集中存放项目级文档。实时进度日志 `AI_LONG_TASK_PROGRESS.md` 按红线留在仓库根目录；旧的 `AI_PROGRESS.md` 已归档到 `archive/2026-12-04/`。

## 现行文档（先看这三份）

| 文件 | 说明 |
|---|---|
| [架构总览.md](./架构总览.md) | 目录结构、启动链路、模块职责、质量基线、红线（2026-11-30 整理版） |
| [交接文档.md](./交接文档.md) | 运行态快照、账号与安全、配额、记忆、踩坑、故障定位 |
| [启动器说明.md](./启动器说明.md) | PowerShell 图形控制台（一键启动 / 重启 / 自检 / 停止）用法、Python 解释器选择、排障 |

## 版本与发布

| 文件 | 说明 |
|---|---|
| [V1.0.0-发布公告.md](./V1.0.0-发布公告.md) | **当前对外版本**：版本口径、交付内容、测试结果、已知边界、升级回滚 |
| [PITCH.md](./PITCH.md) | 路演 PPT 大纲（10 页） |
| [DAY4_TEST_REPORT.md](./DAY4_TEST_REPORT.md) | 全量测试与覆盖率报告 |
| [SPRINT_PROGRESS.md](./SPRINT_PROGRESS.md) | 5 天 Sprint 逐日进度与执行日志 |

> 版本真源是 `ai-backend/version.py` 的 `APP_VERSION`；对外文案、OpenAPI、`/health` 必须与它一致。

## 历史/专题文档

| 文件 | 说明 |
|---|---|
| [HANDOVER.md](./HANDOVER.md) | 早期部署交接（92 FRP / Nginx 443），部分内容已被 chmlfrp 方案取代 |
| [README-START.md](./README-START.md) | 快速开始：首次准备与打开 PowerShell 控制台 |
| [tools_integration.md](./tools_integration.md) | 工具网关 / UApiPro 接入说明 |
| [nginx-hardening.conf](./nginx-hardening.conf) | Nginx 加固配置参考（未应用到真机） |

## 子目录

- `archive/2026-11-30/` —— 过期架构文档、孤儿 JS、旧落地页、战狼子站（只归档，不参与运行）
- `archive/2026-12-04/` —— 旧 `AI_PROGRESS.md` 与历史启动脚本快照
- `archive/2026-12-07/` —— 作废的 V1.1 内部草案（版本口径已并入 V1.0.0）
- `assets/` —— 架构图、控制台截图、设计稿
- `reference/` —— UApiPro OpenAPI 快照等参考资料
- `threads/` —— 2026-11-22 十二线程交接记录（A–L）

## 维护约定

- 新增项目级文档统一放本目录；子项目文档放各自目录。
- 架构或目录一改，同步更新 `架构总览.md`；启动方式一改，同步更新 `启动器说明.md`。
- 过期文档不要直接删，移到 `archive/<日期>/` 并在 `架构总览.md` 里注明。
