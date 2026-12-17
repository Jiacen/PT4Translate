# 开发、测试与提交

本说明对应教师试点分支 `teacher-portable-pilot`。产品入口见 [README](../README.md)，操作约束见 [AGENTS.md](../AGENTS.md)。上游 Qt、Web 和 Docker 入口继续保留，本轮交付使用 `scripts/run_sitrain.py` 和 `SITRAIN-Teacher.spec`。

## 开发环境

目标运行环境是 Windows + Microsoft Office。推荐 Python 3.12；本机 fix7 回归环境为 Python 3.14.5，原生 Office 能力还依赖 Windows COM。Node.js 仅用于前端回归，不是教师端依赖。Office 自动化须在允许启动本机 Office 的终端中执行；沙箱可能限制 COM，不能把此类环境失败当作格式回归或改用简化渲染。

首次安装可运行 `Setup-SITRAIN.bat`。该脚本创建 `.venv/` 并安装以下运行依赖：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements/base.txt -r requirements/web.txt pymupdf rapidocr onnxruntime opencv-python-headless "numpy<2.5"
```

按工作需要额外安装测试、Windows COM 和构建工具：

```powershell
.\.venv\Scripts\python.exe -m pip install pytest httpx pywin32 "PyInstaller>=6.18"
```

从仓库根目录运行 `Start-SITRAIN.bat`，或直接运行 `.\.venv\Scripts\python.exe scripts/run_sitrain.py`。默认端口为 9000，数据目录为 `sitrain_data/`。新克隆的仓库不含 Key、教师数据或绿色 ZIP；通过管理设置配置自己的 Provider。

## 隔离调试

用户可能正在使用默认服务。调试另开 PowerShell，使用全新数据目录和未占用端口，环境变量须在导入应用前设置：

```powershell
$runId = [guid]::NewGuid().ToString('N').Substring(0, 8)
$env:SITRAIN_DATA_ROOT = Join-Path ([System.IO.Path]::GetTempPath()) "st-dev-$runId"
$env:SITRAIN_PORT = '9042'
.\.venv\Scripts\python.exe scripts/run_sitrain.py
```

临时数据位于仓库外；停止时在这个调试窗口按 `Ctrl+C`。不要对用户现有服务运行停止命令，不要用其数据库做自动化测试。Office 和部分 Windows 文件接口受路径长度限制，临时目录与绿色版解压目录均使用短路径，避免在深层目录后叠加完整 GUID。

## 回归测试

下面是教师版核心回归集，测试使用合成材料和 mock Provider，不需要真实 Key。使用新的 `--basetemp`，避免 pytest 清理旧测试目录；不要传入已有教材或运行数据目录。示例在仓库父目录创建短临时路径；若父目录路径仍很长，改到有写权限的更短目录。某些沙箱会把系统 TEMP 重定向到深层目录，不能假定 TEMP 一定更短。

```powershell
$testRun = Join-Path (Split-Path -Parent $PWD) (".work_pytest_" + [guid]::NewGuid().ToString('N').Substring(0, 6))
$regressionFiles = @(
  'tests/test_sitrain_phase1.py',
  'tests/test_teacher_portable.py',
  'tests/test_ppt_review.py',
  'tests/test_ppt_fidelity.py',
  'tests/test_mapping_review.py',
  'tests/test_project_file_delete.py',
  'tests/test_translation_limits.py',
  'tests/test_word_republish.py',
  'tests/test_file_replace.py',
  'tests/test_task_progress.py',
  'tests/test_sync_delivery_gate.py'
)
.\.venv\Scripts\python.exe -m pytest @regressionFiles -q --basetemp $testRun -k 'not test_edited_export_opens_in_powerpoint'
```

前端回归使用 Node 内置测试器，无需安装 npm 依赖：

```powershell
node --test tests/test_package_import_ui.cjs tests/test_mapping_review_ui.cjs tests/test_project_file_actions_ui.cjs tests/test_translation_recovery_ui.cjs tests/test_word_republish_ui.cjs tests/test_file_tools_ui.cjs
```

2026-12-17 按上述命令在本机验证：核心集 123 通过、1 项排除，前端 25 通过。上述核心集仍包含原生预览调用，需要可用的 Office 自动化环境。

上述核心回归排除 `test_edited_export_opens_in_powerpoint`。涉及 Office 格式、预览、页码或冻结入口的改动，还需在 Windows + Office 中单独执行原生验证：

```powershell
$nativeRun = Join-Path (Split-Path -Parent $PWD) (".work_pytest_n_" + [guid]::NewGuid().ToString('N').Substring(0, 6))
.\.venv\Scripts\python.exe -m pytest tests/test_ppt_review.py -q --basetemp $nativeRun -k test_edited_export_opens_in_powerpoint
```

该用例启动本机 PowerPoint，冷启动可能超时。记录实际结果，不能把未执行或排除项算作通过。还应从全新解压的绿色包验证冻结入口、整页预览、Word/PPT 校对、重复发布及完整下载。真实教材和测试截图仅放在非 Git 资料目录或被忽略的测试目录。

按修改范围补跑上游格式回归，如 `tests/test_corpus_pptx.py`、`tests/test_corpus_docx.py`、`tests/test_corpus_xlsx.py`。整个上游测试库还包含产品范围外的 Qt、媒体和可选插件测试，不能用缺依赖跳过代替对应功能验收。

## 版本和发包

教师版版本来源为 `sitrain_app/__init__.py` 中的 `__version__`、`__build__` 和 `__release__`，当前为 `0.1.2` / `7` / `0.1.2-fix7`。Windows 文件版本为 `0.1.2.7`。根目录 `version.json` 是上游版本，不是教师版版本。

版本更新同时维护 `docs/releases/v<release>.txt`、[CHANGELOG](../CHANGELOG.md) 和 [teacher_portable.md](teacher_portable.md)。发包脚本自动读取版本说明；不要手工复制开发数据进入 ZIP。

构建及干净数据库生成命令见[教师绿色版](teacher_portable.md#构建运行包)。构建目录、发包目录必须使用新的唯一名称，不删除旧产物、不覆盖已发凭证。共用 Qwen Key 的试点方案已有用户授权，保持随包；源码、日志和 Git 不包含该 Key。

## 提交检查

```powershell
git status --short
git diff --check
git diff --cached --check
git diff --cached --stat
git diff --cached --name-status
```

确认本次调用的新模块、静态 JS 和回归测试都包含在提交中；生成的 ZIP、EXE、数据库、测试输出、`.env` 和 relay 凭证不包含在提交中。`.gitignore` 只影响尚未跟踪的文件；已被跟踪的测试产物须仅从 Git 索引移除，保留本地文件，不重写历史。

本轮工程整理取消了根目录 `.work_pytest_*` 下 1,815 个生成文件的 Git 跟踪，并补齐忽略规则。这些文件仍在本机；Git 客户端显示的删除是提交树的清理，不是磁盘删除。

源码说明和脚本改动不会修改已经发出的 ZIP。需要新分发包时重新构建并验证，保留原包及其 SHA-256。提交、推送和发布包上传分别执行；不要在未经要求时自动推送。
