# 教师绿色版试用

教师端是 Windows 绿色文件夹。老师解压后双击 `SITRAIN-Teacher.exe`，浏览器打开 `http://127.0.0.1:9000/`。需已安装 Microsoft Office；翻译需要联网。教材、校对和发布文件保存在同一文件夹下的 `sitrain_data/`，更新程序前必须备份该目录。

首次解压选择较短路径，避免多层目录触发 Windows/Office 的路径长度限制。已有教材数据可能记录绝对路径，升级在原目录替换程序，不直接搬移数据目录。

当前最新本地发布包为 **v0.1.2-fix7（2026-12-16）**：
`teacher_packages/v0.1.2-fix7/SITRAIN-Teacher-v0.1.2-fix7.zip`。
包含本轮重复导入、PPT 原生预览与格式保真、按文件记忆缩放的修复；网页和 EXE
产品版本显示 0.1.2-fix7，Windows 文件版本为 0.1.2.7。发布包使用全新空数据库及原先批准的共用 Qwen 试用配置。
独立解压副本已验证启动、模拟翻译、重启持久化、校对、完整下载和原生 PPT 渲染，
并验证旧任务中的未使用模板 QA 误报会清除，正文数字确实丢失时仍阻止发布，人工校对和修订号保持不变。
测试没有调用外部翻译 API，也没有改动发出的 ZIP。原始 v0.1.2 ZIP 仍保留，不覆盖。
本次新增 Word 真实页码、图片放大对照、逐项明确确认和持久进度计数。
全部确认后只生成一次同步 Word；重新进入识别不会清空已确认项。
Word 页码通过 `--index-word-images` 子进程在独立临时副本上添加零宽书签，
读取 Word 实际分页后缓存；不改动原件，不以图片顺序冒充页码。
fix3 增加教材项目内单个文件删除及恢复：文件先移入本项目“已删除文件”，
原件和校对版本保留，不清理磁盘文件或目录。处理中不可删除；移除一方后，
配套 Word/PPT 暂停映射，剩余文件可独立交付；相同配对恢复后可找回确认进度。
fix4 增加本机进程内共享的 RPM/TPM 限流、429 统一冷却、翻译请求断点和失败章节重试。
默认 Token 预算为 18,000/分钟，包含输入和译文预留，并按返回用量结算。
管理设置可调整预算；多台电脑仍需分配账号预算或接入统一队列。
旧任务在“查看原因”中点击“仅重试本章失败文件”，不必删除或重新上传教材。
fix5 统一 Word/PPT 的发布后校对流程：已发布的 Word 为只读，通过“继续校对”创建副本，
保存后可再次发布，旧发布文件保留。旧版在已发布状态保存过的正文也会接续。
已同步的 PPT 图片保留在 Word 副本中；再次发布后按提示重新生成并确认同步结果，
原有图片对应确认不会清空，交付包使用新的正文和图片。
fix6 增加文件旁的翻译进度和剩余时间估算，以及先预览、再确认的“查找并替换（仅当前文件）”。
Word/PPT 均移除“写入翻译记忆”的界面操作；跨文件规范译法通过术语表明确维护。
旧记忆按原来源文件保留使用，替换不会改动配套文件和其他教材。
fix7 修复装饰图片卡住章节交付以及 Word 查找替换预览提前新增历史版本。
交付按幻灯片候选判断，无候选原图保留；预览不落历史，确认才新增一版。
Key 按用户确认继续随包；旧项目和历史版本保留。
详见 [fix7 版本说明](releases/v0.1.2-fix7.txt)、[更新记录](../CHANGELOG.md)和[开发验证说明](DEVELOPMENT.md)。`teacher_packages/` 下的 QA 解压副本仅用于隔离验证，不作为交付件；最新正式 ZIP 以本文开头的路径为准。

已有任务升级时，先退出旧版服务并备份数据，仅将修正版 EXE、`_internal` 和说明文件
复制到原来的程序目录；保留原 `sitrain_data`，不以新包空数据库覆盖。重启后刷新网页，
确认左下角为 `V0.1.2-fix7`。已有教材无需重新上传，未处理完的图片可继续确认，失败文件可单独重试。

Pilot 基础操作已写入 [教师绿色版使用手册 PDF](teacher_user_manual.pdf)，也可打开[离线网页版](teacher_user_manual.html)预览。手册截图来自早期 Pilot；fix3—fix7 的单文件删除、重复发布、进度和当前文件查找替换等流程，以[更新记录](../CHANGELOG.md)及包内 `版本说明.txt` 为准。

Pilot 发包时，ZIP 内自带可离线打开的 `使用手册.pdf`。老师先解压整个文件夹，再打开 PDF 按步骤操作。ZIP 也保留 `使用手册.html` 和配套截图，便于在浏览器中阅读。

## 构建运行包

PPT 预览必须调用真正的 PowerPoint 渲染。冻结后的程序通过自身的
`--render-ppt-preview` 子进程入口调用 `sitrain_app.ppt_render`；该分支必须先于
Web 服务、浏览器和数据目录初始化执行，不能把 EXE 当作 Python 去运行外置脚本。
渲染失败时报告错误，不使用缺失背景、图形和项目符号的简化重绘。

SITRAIN 默认仅替换 PPT 文字，保留原字体、字号、手动换行、段落/列表样式、
对象位置、裁剪、母版、图片和嵌入媒体。重建前后执行包结构保真检查；预览使用
`ppt-native-v2` 缓存目录，避免继续读取旧的简化预览。中英文字宽不同，固定字体
字号下的自动折行仍需在校对页检查。

在开发机的项目虚拟环境安装 PyInstaller 6.18 或更新版本，然后为本次构建使用新的目录名：

```powershell
$buildTag = 'v0.1.2-fix7-' + [guid]::NewGuid().ToString('N')
.\.venv\Scripts\python.exe -m PyInstaller --distpath "dist/$buildTag" --workpath "build_portable_$buildTag" SITRAIN-Teacher.spec
```

生成目录为 `dist/<buildTag>/SITRAIN-Teacher/`。运行目录只包含程序和依赖，不包含开发机的 `sitrain_data/`、`.venv/`、测试教材或 Git 目录。不要把开发目录整体压缩发给老师。`SITRAIN-Teacher.spec` 与发包脚本从 `sitrain_app/__init__.py` 读取教师版版本；仓库根 `version.json` 保留上游版本，不用于教师版发包。

## 短期共用现有 API Key

管理员运行下列命令，会从当前本地数据库读取正在使用的 Qwen-MT Key，生成一份带全新空数据库的通用绿色 ZIP。给每位老师发送同一个 ZIP 即可；每台电脑运行后在自己的文件夹内保存教材和校对记录。命令不会打印 Key，也不会复制现有教材、术语库、项目或历史记录：

```powershell
.\.venv\Scripts\python.exe scripts/issue_teacher_packages.py --runtime "dist/$buildTag/SITRAIN-Teacher" --output "teacher_packages/$buildTag" --source-db sitrain_data/sitrain.db Shared
```

在同一 PowerShell 会话中执行上述构建和发包命令。输出为 `teacher_packages/<buildTag>/SITRAIN-Teacher-Shared.zip`，发包目录必须为空，脚本拒绝覆盖已发凭证。本机已验证交付件另外命名为本文开头的版本 ZIP；脚本不会自动重建或覆盖它。

ZIP 内的 Key 保存在本地 SQLite 数据库中，技术上可被拿到 ZIP 的人提取。仅向受邀教师发送，监测统一 API 额度，试用结束后轮换 Key。老师之间的数据和术语各自独立；若需要统一术语，可另发一份无凭证的术语表供导入。程序限流只在本机进程内共享，不是跨电脑全局限流。

分发前在独立目录解压新包，检查版本、空教材数据库、原生 Office 预览、校对/发布/下载和 SHA-256；测试模型调用时仅在已授权范围内使用真实 Key。ZIP、验证产物和种子数据库均不提交 GitHub，`.gitignore` 不代替发包内容检查。

## 长期统一翻译入口

如果提供可供老师访问的 HTTPS 地址，可运行 `sitrain_app.relay_server:app`。把上游 Qwen Key 放在服务器环境变量 `SITRAIN_RELAY_UPSTREAM_KEY`，老师凭证 JSON 文件路径放在 `SITRAIN_RELAY_TOKENS_FILE`；对外只开放反向代理的 HTTPS 端口。老师包改用：

```powershell
.\.venv\Scripts\python.exe scripts/issue_teacher_packages.py --runtime "dist/$buildTag/SITRAIN-Teacher" --output "teacher_packages/relay-$buildTag" --relay-url https://translate.example.org/v1 teacher01 teacher02
```

输出的 `relay-tokens.SERVER-ONLY.json` 只能放到网关服务器，不得发给老师。老师 ZIP 只含各自可撤销的入口凭证，不含上游 Qwen Key。
