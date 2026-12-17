# SITRAIN 教材智能翻译与校对平台

当前为教师试点 **v0.1.2-fix7**。仓库入口见 [README](README.md)，版本变化见 [CHANGELOG](CHANGELOG.md)，开发和回归命令见 [开发说明](docs/DEVELOPMENT.md)。

本目录是独立于 portable 参考包的新平台仓库，基线为 LinguaHaru `v6.8.1`（提交 `b3f73b8a8dc3cb7eeb120ec3e7b25efd5a60680d`，GPL-3.0）。Office 抽取和格式回填直接复用经测试的 LinguaHaru 内核；SITRAIN 业务、数据、校对与 Provider 层位于 `sitrain_app/`。

## 启动

开发机首次双击 `Setup-SITRAIN.bat` 安装隔离依赖，之后双击 `Start-SITRAIN.bat`。浏览器会打开 `http://127.0.0.1:9000`。停止时运行 `Stop-SITRAIN.ps1`，或在服务窗口按 `Ctrl+C`。无需预装 Python 的教师绿色版构建与分发见 [教师绿色版试用](docs/teacher_portable.md)。

数据默认保存在 `sitrain_data/`：SQLite 数据库、不可变原件、内部工作副本、管线中间文件和发布版本彼此分离。可以用 `SITRAIN_DATA_ROOT` 指向其他数据盘。

## 已实现的阶段一能力

- SITRAIN 品牌本地 Web UI；单文件和教材项目两个并列入口。
- 后端格式白名单、上传/解压规模限制、不安全 Office 容器检查。
- `project → chapter → files` 与 standalone task 数据模型，预留 owner/member。
- SQLite WAL 持久任务；服务重启后运行中任务恢复为 queued。
- `.ppt/.doc/.xls` 通过 Microsoft Office COM 转现代内部副本，保留原件并记录风险。
- 复用 LinguaHaru 的 PPTX/DOCX/XLSX 原位回填；TXT/MD/JSON/HTML/CSV/TSV 自有结构保护管线。
- PyMuPDF 数字/混合/扫描 PDF 分流；PP-OCRv6 Small CPU OCR、坐标/置信度保存及可逆遮盖回填。
- Office 内嵌 PNG/JPEG/BMP/WebP/TIFF 进入同一 OCR 管线，校对后在包内原媒体路径回填，不改变 Office 关系、尺寸与裁剪。
- Qwen-MT、DeepSeek、OpenAI-compatible 和自定义 Provider；严格返回键验证、重试、超时与服务端 Key 存储。
- 上传默认自动识别源语言（中文、英语、德语、法语、意大利语、西班牙语的教材范围），目标语言限定为中文或英文；可手动指定源语言以提高单语技术文档的准确性。
- NFKC/casefold/连字符规范化、源术语别名（仅用于识别同一源术语的不同写法）、最长匹配、翻译前占位、翻译后强校验、数字 QA。
- 全局术语库支持下载 `.xlsx` 空模板或现有术语表，并可批量导入；导入不会覆盖已有源术语，会返回新增、跳过与无效行统计。
- 统一在线校对、修订冲突校验；Word/PPT 提供当前文件查找替换，预览后明确确认。旧翻译记忆仅在原来源文件复用，跨文件规范译法通过术语表维护。
- 原始/工作/发布版本、单文件下载、章节 ZIP 与 SHA-256 交付清单。
- PPT—Word 页面映射、低置信度人工确认、Word 实际页码、图片放大和逐项确认进度；PowerPoint 完整页渲染及 Word 底层媒体替换（保留 Word 对象的裁剪/尺寸/位置）。只有装饰图片、无幻灯片候选时保留原图并直接交付。
- 项目内单文件可恢复删除，Word/PPT 已发布文档“继续校对”及重复发布。
- 文件级翻译进度和 ETA、本机进程共享 RPM/TPM 限流、429 冷却、成功请求断点及仅重试失败文件。

## 验证边界

自动化回归使用合成 Office 和文本样本，真实教材及教师测试数据不提交 Git。fix7 已完成隔离绿色包的 Windows + Office 验证，并对验收报告的最小样本验证无候选章节交付和查找替换历史版本行为；具体结果见 [CHANGELOG](CHANGELOG.md)。这不代表所有真实教材、旧格式或扫描 PDF 均已完成材料级验收，仍须对实际文件逐页检查。

OCR 使用 RapidOCR/ONNX Runtime 和 PP-OCRv6 Small，默认 CPU；依赖和模型以实际安装环境为准。PP-OCRv6 Medium 为后续扩展，当前 PDF 使用 PyMuPDF 坐标回填路线。Office 中的 EMF/WMF OCR 仍需先通过 Office 渲染为栅格预览；PPT—Word 同步本身支持 EMF 媒体替换。

## 测试

### PPTX 页面内校对

- 待校对页面点击文字或图片（重叠对象可使用对象列表选择），在页内编辑区修改后点击“保存到 PPTX”。
- 支持普通文本框、组合中的文本框及表格单元格；按原段落编辑，可添加段内换行。自动字段、母版内容和 SmartArt/图表内部对象不属于此次编辑范围。
- 支持替换图片对象，保留位置、尺寸、裁剪；替换共用图片时只影响选中的对象。支持 PNG/JPEG/WebP，最大 10 MB、2500 万像素。
- 直接修改 PPTX 内选中对象的 XML；不使用 python-pptx 重存整个包。未修改包成员保持原始字节，原件不变，每次保存产生独立 `review` 版本。
- 发布校对版时直接复制已保存的 PPTX，不再从原件重建，保证人工文字和图片修改进入导出。已有 QA 发布规则仍执行。
- Word/PPT 均提供“查找并替换（仅当前文件）”，按当前文档文字匹配，支持区分大小写及跨字体片段匹配；先核对命中数量和修改前后对照，再确认生成一版。图片文字和图表数据不在该替换范围。预览和取消不增加历史版本，文档变化后必须重新预览。
- “确认并写入翻译记忆”和“同源文本应用”不再显示；经老师明确确认的词对可加入全局术语库，供后续翻译使用。当前文件替换不会改配套文件或术语表。
- 保存不等待预览渲染。修改页面使用独立版本缓存，未修改页面复用已有缓存。本机 PowerPoint 只导出请求页；Ubuntu 的 LibreOffice 路径在新版本首次预览时仍需要文档转 PDF，因此需在 VPS 上单独测量性能。
- 已有原位校对版本时阻止重新翻译或旧逐条接口覆盖修改。重新翻译请另行上传；已发布文件只读，点击“继续校对”创建可编辑副本，修改后可再次发布。

回归测试：`tests/test_ppt_review.py` 验证文本样式、合并单元格、组合对象、图片共用关系、裁剪、版本冲突、缓存隔离、原件不变及导出字节一致。Windows 原生渲染测试需要安装 Microsoft PowerPoint。

完整回归命令及原生 Office 验证要求见 [开发说明](docs/DEVELOPMENT.md#回归测试)。

上游 Office 回归套件也应继续运行，例如 `tests/test_corpus_pptx.py`、`tests/test_corpus_docx.py` 和 `tests/test_corpus_xlsx.py`。
