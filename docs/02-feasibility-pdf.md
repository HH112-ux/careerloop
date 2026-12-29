# 归档说明

> 历史调研稿，5 MB 上限已于 2026-12-29 确认为二进制 5,242,880 字节（5 MiB）。原始复现证据位于 `/tmp/careerloop-research.D7lt6atb/pdf/`。

# CL-F02｜中文 PDF 导入与终审导出选型

2026-12-29 · CareerLoop 首版技术调研 · 全部样本为合成材料

## 结论

- **导入首选 pypdf 做页数和加密预检，pdfplumber 做正文及坐标提取。** 三个候选均能读取常规中英混排。在两个双栏样本上，七种提取模式均未恢复预设的先左后右顺序。另有错误字形映射能让三种引擎一致读错。首版需要并排核对原稿和可编辑草稿，失败时可粘贴或重试。Poppler 可用于离线交叉验证。
- **导出首选固定浏览器和嵌入字体的 Chromium，需在目标环境复验。** 同一中文单栏终审样稿自然续为 6 页。原字体版视觉正常，但 pypdf、pdfplumber 各提取错 444 处部首码位。改造字体版 5 组提取均恢复全部 8,147 个非空白字符及原顺序，两套渲染逐页核查无可见丢字、截断或溢出。ReportLab 更轻且本轮文字也完整，可作备选，现模板有首页过早换页和逗号落到行首的问题。
- **Owner 待定单位和最终样式。** 建议 5 MB 采用 5,000,000 字节，若选 5,242,880 字节宜标 5 MiB 或明示字节。保留最多 5 页，两个上限均含边界且只用于文件上传。已有证据支持候选选择，产品验收及后续实现仍待授权。

推荐 PDF 样稿（原始复现证据位于 `/tmp/careerloop-research.D7lt6atb/pdf/`） · Poppler 六页总览（原始复现证据位于 `/tmp/careerloop-research.D7lt6atb/pdf/`） · PDFium 六页总览（原始复现证据位于 `/tmp/careerloop-research.D7lt6atb/pdf/`） · 终审原文（原始复现证据位于 `/tmp/careerloop-research.D7lt6atb/pdf/`）

## 基线及需求对应

工作区为 <repo-root>。分支 main，HEAD 无提交，索引为空，未跟踪 docs/PRD-MVP.md 及 .DS_Store。内部 checkpoint refs 存在，main 仍无提交基线。已报告协调人并保留现场。仓库及直接父级链未见补充 AGENTS.md，遵循给定 RTK 约定及 pdf 技能的视觉和提取检查。实验前后状态、PRD 及 .DS_Store 哈希一致。前置快照（原始复现证据位于 `/tmp/careerloop-research.D7lt6atb/pdf/`） · 结束快照（原始复现证据位于 `/tmp/careerloop-research.D7lt6atb/pdf/`）

已直接读取工作区 PRD 全文。v0.1，2026-12-28，149 行、28,805 字节，SHA-256 为 **c936a5594300e82691586712f2f9ec0918b620beeb95512096a6e11fc673a740**，与已验收快照相同。基于 14 项 P0（R01–R12、R14、R15）、19 条验收，R13 按 D04 延后，面向已有初稿的实习及全职用户。

- **R01–R02、R15 / AC01、AC02 / D02** 对应文本型 PDF、边界、解析草稿及异常；保存前后状态、旧稿保留及用户事实确认仍需产品验收。纯图及失败可粘贴，无 OCR 或 DOCX。
- **R10–R11 / AC10 / D02** 对应终审快照与单栏自然分页的正文一致性。6 页导出验证未套页数上限，未实测大于 5 MB 的导出。
- **R11–R12 / AC11、AC16** 的实际审批绑定、旧审批阻断及导出失败重试没有产品环境可验。D01、D03 未纳入本次 PDF 实验。

## 导入实测与规则模拟

同批 16 个 PDF 由 pypdf、pdfplumber 和 Poppler 处理。混排样本含 SQL、API / CSV、C++、中文标点和 New York，三者均提取核心原句。样本尺寸按实测字节计，增加 PDF 注释配平大小。

| 合成文件 | 三个引擎实测页数 | 十进制期望／模拟 | 二进制期望／模拟 |
| --- | ---: | --- | --- |
| 19,192 字节，5 页 | 5 | 接收 | 接收 |
| 19,788 字节，6 页 | 6 | 超页数 | 超页数 |
| 5,000,000 字节，5 页 | 5 | 接收，含边界 | 接收 |
| 5,000,001 字节，5 页及单页各一份 | 5、1 | 超大小 1 字节 | 接收 |
| 5,242,880 字节，5 页 | 5 | 超大小 242,880 字节 | 接收，含边界 |
| 5,242,881 字节，5 页及单页各一份 | 5、1 | 超大小 242,881 字节 | 超大小 1 字节 |
| 5,242,881 字节，6 页 | 6 | 同时超大小及页数 | 同时超大小及页数 |

接收指有可核对文本草稿。表中页数是工具行为，阈值和双超提示是自写规则，16 个样本均符合独立预期。双超页数通过离线完整文件读取，实际上传需验证如何在有界接收条件下得出页数。初版配平脚本的 startxref 偏移差 2 字节，严格 pypdf 报 Broken xref table，Poppler 和 pdfplumber 能容错。修正偏移后才计入边界结果。最终记录（原始复现证据位于 `/tmp/careerloop-research.D7lt6atb/pdf/`） · 初版反例（原始复现证据位于 `/tmp/careerloop-research.D7lt6atb/pdf/`）

| 样本 | 期望及实际 |
| --- | --- |
| 宽及窄双栏 | 期望 L1 L2 L3 R1 R2 R3。Poppler 默认和 layout、pypdf layout、pdfplumber 默认均按行交错。Poppler raw、pypdf plain、pdfplumber flow 均先右后左。使用 **已知** 栏边界的自写裁框才恢复预设顺序，未验证自动分栏。 |
| 纯图、空白 | 三者都打开 1 页且提取 0 字；pdfplumber 分别识别 1 张图及 0 张图。图像数量可辅助失败提示，识别不到可用文本时可粘贴。 |
| 加密、截断 | 加密时 pypdf 给出 is_encrypted，Poppler 提示密码错误，pdfplumber 返回异常。截断三者均失败。产品需区分未接收与已保存但解析失败，并提供粘贴或重试。 |
| 错误 ToUnicode | 原稿渲染仍为“使用 SQL”，与正常 PDF 像素完全相同，三者却均抽出“错用 SQL”，构成必须核对原稿的反例。 |
| 空粘贴及 5,600,000 字节长粘贴 | 自写规则分别判空和接收，验证粘贴没有复用两个文件上限；未测实际 UI 或请求链。 |

双栏渲染（原始复现证据位于 `/tmp/careerloop-research.D7lt6atb/pdf/`） · 纯图渲染（原始复现证据位于 `/tmp/careerloop-research.D7lt6atb/pdf/`） · 错误映射的可见原稿（原始复现证据位于 `/tmp/careerloop-research.D7lt6atb/pdf/`） · 错误映射提取（原始复现证据位于 `/tmp/careerloop-research.D7lt6atb/pdf/`） · 粘贴模拟（原始复现证据位于 `/tmp/careerloop-research.D7lt6atb/pdf/`）

## 导出实测与视觉核查

同一份固定的 64 段终审原文驱动三个方案。两份 Chrome HTML 的正文和顺序均逐段精确等于输入。PDF 仅忽略排版空白，保留 Unicode 原值及标点。额外核对 Q2 2026、New York、Field Mapping、API / CSV 的词间空白及段落序号。长英文 token 可折行，无额外连字符，去除换行后原 token 完整。

| 样稿 | 提取结果 | 分页与版式 |
| --- | --- | --- |
| Chrome 原字体（原始复现证据位于 `/tmp/careerloop-research.D7lt6atb/pdf/`），68,016 字节 | Poppler 默认及 layout、PDFium 一致。pypdf 和 pdfplumber 各有 444 处替换，涉及 12 对字符。如 目→⽬ 63 次、页→⻚ 2 次。 | 6 页，视觉正常。 |
| Chrome 别名改造（原始复现证据位于 `/tmp/careerloop-research.D7lt6atb/pdf/`），66,935 字节 | 同一字体仅移除与合成稿正文汉字共用字形、正文未直接使用的 12 个 CJK 部首别名并另命名字体。5 组提取均与原文匹配。 | 6 页。Poppler 120 dpi 与 Chrome 原字体版逐页像素相同，另完成 PDFium 逐页核查。 |
| ReportLab（原始复现证据位于 `/tmp/careerloop-research.D7lt6atb/pdf/`），50,161 字节 | 5 组提取均与原文匹配。 | 6 页。第 1 页只有 9 行，H01 与长段移至第 2 页，第 2–3 页共 6 行行首逗号。 |

人工逐页查看三组 Poppler 总览、改造版 PDFium 总览，并放大检查首屏混排、英文长 token、跨页和标点反例。改造版第 1 页写到 S13，第 2 页承接并完成长段，后续三处跨页保持前段续文，第 6 页到 END99。几何检查标出的唯一边缘差异是标题提取 bbox 与名义框相差约 0.67 pt，视觉和像素边界留白正常。未发现正文重复、丢字、缺字符号、截断、重叠或溢出。去空白一致性不能证明任意空格及任意剪贴板的结果。字体缺字负例 U+1F9EA 被自写字库预检挡住。别名改造属于本样稿实测修正，需要扩字集复验。完整原始差异及几何（原始复现证据位于 `/tmp/careerloop-research.D7lt6atb/pdf/`） · 跨引擎核对（原始复现证据位于 `/tmp/careerloop-research.D7lt6atb/pdf/`） · ReportLab 六页图（原始复现证据位于 `/tmp/careerloop-research.D7lt6atb/pdf/`）

## 官方依据、部署和复现

资料于 2026-12-29 核验。环境为 macOS 27.2.1 arm64，Python 3.12.15，Poppler 26.10.0，Chrome 159.0.8154.113，PDFium 161.0.8216.0。已安装体积只用于本机比量，不等于部署镜像或下载体积。

- **pypdf 6.21.2**，BSD-3-Clause，纯 Python 约 1.77 MB，预检无需系统字体。**pdfplumber 0.11.10**，MIT，含 pdfminer.six、Pillow、PDFium 等依赖约 42.80 MB，能保留字级坐标。二者读取依赖源 PDF 的文字映射。 [pypdf 项目元数据](https://pypi.org/project/pypdf/6.21.2/) · [pypdf 提取文档](https://pypdf.readthedocs.io/en/stable/user/extract-text.html) · [pdfplumber 仓库](https://github.com/jsvine/pdfplumber) · [MIT 文本](https://raw.githubusercontent.com/jsvine/pdfplumber/stable/LICENSE.txt)
- **Poppler**，GPL，Homebrew 本体 34,544 KiB，另有原生动态依赖及字体系统。命令参数和本机包 README 已对照，分发集成的许可义务待评估。 [上游](https://poppler.freedesktop.org/) · [README 镜像](https://raw.githubusercontent.com/tsdgeos/poppler_mirror/master/README.md) · [命令手册](https://manpages.debian.org/trixie/poppler-utils/pdftotext.1.en.html)
- **Chromium** 源码主许可为 BSD 类条款，另有第三方许可。实测完整 Google Chrome macOS 应用占用 1,541,300 KiB，Linux 构建及其沙箱需另测。**ReportLab 4.5.0** 为 BSD 许可证，核心及本地依赖约 17.88 MB。两路均固定本地 Noto Sans SC，400 字重实例约 10.60 MB，输出均嵌入子集。保留版权及 OFL 1.1。 [Chromium LICENSE](https://chromium.googlesource.com/chromium/src/+/main/LICENSE) · [Chrome Headless 打印文档](https://developer.chrome.com/docs/automation-and-testing/headless-cli) · [CSS 分页](https://www.w3.org/TR/css-break-3/) · [ReportLab 发布](https://pypi.org/project/reportlab/4.5.0/) · [ReportLab 字体文档](https://docs.reportlab.com/reportlab/userguide/ch3_fonts/) · [固定提交的字体许可证](https://raw.githubusercontent.com/google/fonts/2894aab31764f10f29c421bdfd2340d3b382d384/ofl/notosanssc/OFL.txt)

在现有隔离目录使用已安装依赖重跑，脚本路径固定为当前目录。依赖精确版本见 requirements.txt，公开字体源 commit 及哈希见下方链接与环境记录。浏览器执行参数见 raw/chrome-aliases-argv.json。Chrome 生成时间元数据可能改变文件哈希。

```sh
cd /tmp/careerloop-research.D7lt6atb/pdf
export PYTHONPATH="$PWD/deps" PYTHONDONTWRITEBYTECODE=1
python3.12 generate.py
python3.12 verify.py
python3.12 crosscheck.py
python3.12 -c "from verify import make_contact_sheet; make_contact_sheet('pdfium-approved-chrome-aliases')"
wc -c fixtures/pages-5-bytes-*.pdf
pdftotext -enc UTF-8 -layout fixtures/columns-wide.pdf -
pdffonts evidence/approved-chrome-aliases.pdf
```

默认 Python 3.15 无法加载现场的 CPython 3.12 Pillow 扩展，已用现成 3.12 和已校验的 17,772,300 字节字体复跑。首次失败日志保留。可替换 CHROME_BIN 复验目标二进制，本次未安装全局依赖。依赖固定版本（原始复现证据位于 `/tmp/careerloop-research.D7lt6atb/pdf/`） · [字体源文件](https://raw.githubusercontent.com/google/fonts/2894aab31764f10f29c421bdfd2340d3b382d384/ofl/notosanssc/NotoSansSC%5Bwght%5D.ttf) · 环境及哈希（原始复现证据位于 `/tmp/careerloop-research.D7lt6atb/pdf/`） · 包尺寸明细（原始复现证据位于 `/tmp/careerloop-research.D7lt6atb/pdf/`）

**未测** 真实上传与保存流程、审批绑定及重试、任意自动分栏、竖排及复杂表格、较广汉字字集、不同浏览器和 PDF 阅读器复制结果、Linux 沙箱和容器体积。主工作区前后一致，所有产物留在指定临时目录。
