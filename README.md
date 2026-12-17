# SITRAIN 教材翻译与校对平台

面向 Siemens/SITRAIN 教师的本地 Web 工具，提供教材上传、API 翻译、在线校对、发布和完整文件下载。支持单文件任务，也支持按项目、章节管理 Word/PPT 等教材。

当前教师试点版本：**v0.1.2-fix7**（2026-12-16），开发分支：`teacher-portable-pilot`。本仓库保存源码、测试和文档；教师绿色 ZIP 在开发机生成，不随 Git 提交。

## 运行

### 教师绿色版

1. 获取受邀内测的完整 ZIP，解压整个文件夹。
2. 双击 `SITRAIN-Teacher.exe`，浏览器打开 `http://127.0.0.1:9000/`。
3. 教材、配置、校对和历史版本保存在解压目录的 `sitrain_data/`。

教师端需要 Windows 和已安装的 Microsoft Office，无需安装 Python。程序在本机运行，调用翻译 API 需要联网。每台电脑的数据独立保存，共用模型账号的云端额度仍会累计。

升级前退出旧服务并备份 `sitrain_data/`，替换程序和整个 `_internal/`；保留原数据，不用新包的空数据库覆盖。详见[教师绿色版构建与升级](docs/teacher_portable.md)。

### 从源码运行

开发机安装 Python 3.12 和 Microsoft Office，首次运行 `Setup-SITRAIN.bat` 安装依赖，以后运行 `Start-SITRAIN.bat`。停止服务可在服务窗口按 `Ctrl+C`，或运行 `Stop-SITRAIN.ps1`。

开发、依赖、隔离测试、发包和提交检查见[开发说明](docs/DEVELOPMENT.md)。测试使用独立数据目录和端口，避免影响正在使用的教材。

## 当前功能

- 单文件与教材项目两个入口；章节可以只含 Word、只含 PPT，或包含关联文件。
- 支持 PPTX/PPT、DOCX/DOC、XLSX/XLS、PDF、CSV/TSV、TXT/MD/JSON、HTML/HTM。旧 Office 格式转换为现代工作副本，原件保留。
- 可配置 Qwen-MT、DeepSeek、OpenAI-compatible 及自定义 Provider；术语校验、数字 QA、后台持久任务和失败文件重试。
- 文件翻译进度、当前阶段和预计翻译剩余时间；本机进程内共享 RPM/TPM 预算、429 冷却及成功请求断点。
- Word/PPT 在线校对、**查找并替换（仅当前文件）**：先预览命中及修改对照，确认后生成新校对版本。不会修改配套文件、其他教材或术语表；跨文件译法通过术语表明确维护。
- 已发布 Word/PPT 可通过“继续校对”修改并再次发布，原件和历史发布版本保留。
- PPT 原位回填和原生 PowerPoint 预览，保留背景、图片、嵌入媒体、形状、列表、字体及字号。语言长度差异造成的折行仍需人工校对。
- 配套 PPT—Word 图片同步：Word 实际页码、点击放大、逐项确认、进度保存；无幻灯片候选的装饰图片保留并允许直接交付。
- 教材项目内单文件可恢复删除、章节/项目 ZIP 及交付清单。

不提供独立图片、音视频、实时语音或漫画翻译入口。Office 内嵌图片和 PDF 的 OCR 属于教材处理范围。详细能力及边界见 [SITRAIN 功能说明](README_SITRAIN.md)。

## 文档与验证

| 文档 | 内容 |
| --- | --- |
| [开发说明](docs/DEVELOPMENT.md) | 环境、回归命令、版本与提交检查 |
| [教师绿色版](docs/teacher_portable.md) | 构建、共用试用配置、升级及可选网关 |
| [更新记录](CHANGELOG.md) | fix3—fix7 变更及验证范围 |
| [仓库开发约定](AGENTS.md) | 数据保护、文件隔离、版本和安全约束 |
| [教师使用手册](docs/teacher_user_manual.md) | Pilot 基础操作；近期流程以更新记录为准 |
| [基线审计](docs/BASELINE-AUDIT.md) | 上游版本、许可证和复用边界 |

本次提交前按开发说明复跑核心回归：123 通过，1 项独立 Office 用例未计入；前端交互回归 25 通过。fix7 另有 Windows + Office 隔离绿色包的交付和原生预览验证。此记录不代表所有真实教材的排版已验收；新教材仍应在发布前核对完整页面。复现命令与限制见[更新记录](CHANGELOG.md)。

## 工程结构

```text
sitrain_app/           SITRAIN API、业务、版本、同步和 Web UI
core/                 复用的 LinguaHaru 抽取与格式回填内核
scripts/              本地启动、Office 子进程和干净试用包构建
tests/                自动化回归；生成产物不提交
docs/                 构建说明、手册、审计和各版本说明
SITRAIN-Teacher.spec   Windows 绿色版 PyInstaller 配置
```

`sitrain_data/`、`teacher_packages/`、`dist/`、构建缓存、测试临时数据库、`.env` 和凭证文件均不应进入 Git。API Key 仅保存在服务端运行配置中。本轮受邀内测按用户授权将现有共用 Qwen Key 放入全新空数据库的分发 ZIP；该 ZIP 不上传 GitHub，不复制开发机教材或历史数据。

## 上游与许可证

基于 [LinguaHaru](https://github.com/YANG-Haruka/LinguaHaru) `v6.8.1`（`b3f73b8`），沿用 [GPL-3.0](LICENSE)。保留上游翻译内核及原有版权信息。[上游介绍存档](README_UPSTREAM.md)、[中文](README_ZH.md)和[日文](README_JP.md)描述上游能力，不作为本平台的运行入口或支持范围。根目录 `version.json` 为上游版本信息；教师版版本来源为 `sitrain_app/__init__.py`。
