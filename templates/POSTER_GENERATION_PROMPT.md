# Obsidian 论文 Poster 生成提示词

这份提示词只在创建或更新论文包内的 `<slug>_poster.html` 时使用。完整讲解写入飞书；Poster 使用同一次原文精读产生的主张—证据—边界清单。

## 1. 执行入口

开始 Poster 工作前：

1. 调用已安装的 `paper2poster-poster` skill，使用它完成内容选择、压缩、视觉层级和质量检查。
2. 完整读取本提示词。
3. 读取当前论文包的 `source/metadata.json`、`source/paper.pdf`、`source/latex/`、飞书本地审计稿及其主张—证据—边界清单。
4. 实际渲染并检查 PDF 中准备使用的图、表和页面。若 PDF 与 TeX 的图号或内容不同，以当前 `paper.pdf` 为准。

`paper2poster-poster` 是执行时的方法依赖，不要把它的完整内容复制进 Vault 提示词。它默认建议的 brief、copy、layout、runbook 和 `poster.yaml` 只在内部完成；除非用户明确要求，不在论文包中创建这些中间文件。

## 2. 最终产物

论文包内只允许新增或更新：

- `<slug>_poster.html`
- `source/poster-assets/` 中被最终 Poster 实际引用的浏览器友好图片

不得把临时截图、选图草稿、Poster brief、重复图像或未使用的转换文件留在论文包中。HTML 顶部只能有三个跳转：飞书笔记、按 `https://hjfy.top/arxiv/<arxiv-id>` 生成的中文版 PDF、arXiv 原文页；不得显示本地 PDF、metadata、Zotero 或 Obsidian Markdown 入口。

## 3. Poster 的阅读目标

Poster 面向已经具备基本技术背景、但尚未读过论文的读者。读者应能在 30–60 秒内回答：

1. 论文解决什么具体问题？
2. 核心 idea 的本质是什么？
3. 方法从输入到输出如何运行？
4. 哪个实验最有力地支持主要 claim？
5. 这个结论最重要的边界是什么？

Poster 是论文的视觉论证，不是飞书长文的排版版本。删除不影响上述五个问题的背景、数学细节、次要实验和修饰性文字。

## 4. 动笔前的内部设计

先在内部完成一个不落盘的 Poster brief：

- 一句话核心 claim
- 目标读者与阅读场景
- 3–4 个最值得放在顶部的关键数字
- 一个主视觉及其原文定位
- 一个可选的次级方法图或数据图
- 一个最强结果表、消融链或对比图
- 论文最重要的证据边界
- 最终 Takeaway

每个数字必须能回到 Table、Figure、Section 或 Appendix。每个结果都要同时写清比较对象、实验设置和可支持的结论，不能只展示一个脱离语境的最好分数。

## 5. 默认内容结构

默认使用最多 6 个主要信息区，允许根据论文类型调整，但必须保留问题、方法、证据、边界和 Takeaway。

### 左栏：问题与机制入口

- 研究问题与具体失败模式
- 一句话核心 intuition
- 任务或系统的输入、处理、输出边界
- 4 步左右的真实 pipeline，或最关键的训练过程

### 中栏：视觉主轴

- 把最能解释论文贡献的原图放在中栏或中间偏左，作为全页最醒目的视觉对象
- 必要时加入一张较小的方法图、数据构造图或真实案例
- 图注必须独立可读，说明 Figure/Section、读图顺序以及该图不能证明什么

### 右栏：证据与判断

- 最强主结果，保留必要 baseline
- 最有解释力的消融、迁移或误差分析
- Boundary：内部有效性、外部有效性、评测、成本或复现限制
- Takeaway：贡献 + 最强证据 + 最重要边界

顶部只放标题、一句话 claim 和 3–4 个有设置含义的数字。主要信息区通常不超过 6 个。正文以一屏可扫读为准，中文可见正文通常控制在约 500–900 字，表格和短图注另计；不要机械凑字数。

## 6. 视觉与布局默认值

- 画布：48 × 36 英寸，横向，4:3；屏幕基准为 1600 × 1200 px
- 布局：三栏，中栏最宽；建议比例约为 `0.88fr 1.30fr 0.92fr`
- 层级：标题 > 一句话 claim > 主视觉 > 关键结果 > 正文
- 图像：一个 hero figure、一个可选次级图、一个紧凑结果表或图已经足够
- 文本：短标题、短段落、一条 bullet 只表达一个判断
- 留白：保持呼吸感，但不能出现某一栏大面积无意义空白
- 配色：高对比、少量强调色；不同论文可以换主题色，不要牺牲可读性
- 打印：使用 `@page { size: 48in 36in; margin: 0; }`
- 窄屏：`max-width: 900px` 时降级为单栏，不能产生横向滚动

不要依赖 CDN、外部字体、外部脚本或构建命令。核心内容在 JavaScript 禁用时仍需完整可读。允许引用当前论文包 `source/poster-assets/` 中的本地图片。

## 7. 原图与可视化规则

1. 优先使用论文原始 Figure，而不是为了好看重新发明结构。
2. PDF/EPS 图运行：

   ```bash
   python3 99_System/Scripts/paperflow.py poster-figure <package> <相对 source/latex 的图片路径>
   ```

3. 转换后检查图片实际边界；若 PDF art box 带来大块白边，裁切展示区域或通过受控容器放大，不能让 hero figure 缩成缩略图。
4. 多面板图只有在最终尺寸下仍可读时才能使用；否则选择最关键面板或改用精简结果表。
5. 内联 SVG 只能用于忠实的流程重绘，并在图注中说明是重绘；不得虚构模块、箭头、数值或因果关系。
6. 完成 HTML 后运行 `paperflow.py inline-poster-assets <package>`；最终 `<img>` 必须是 `data:image/...;base64,...`，转换图仅作为后续编辑源保留。

## 8. 证据表达

- 论文报告的 claim、基于证据的解释和仍不确定的判断必须在语言上可区分。
- 表格只保留支持核心判断的行和列；数字必须与飞书精读稿和当前 PDF 一致。
- 对提升结果写出 `baseline → method`，必要时补充绝对增量。
- 对消融写清被移除的组件、比较设置和结论边界。
- 定性案例必须标记为案例，不能代替总体评测。
- 没有人类评测、成本、时延、随机种子、等预算对照或分布外实验时，明确写入 Boundary。
- Figure/Table 编号必须通过当前 PDF 页面视觉核对，不能只相信 TeX label 或旧版笔记。

## 9. HTML 实现要求

- `<body>` 保留 `data-paper-poster-schema="1"`
- 必须存在：`poster-problem`、`poster-method`、`poster-evidence`、`poster-boundary`
- 使用语义化的 header、nav、section、article、table 和 figure/figcaption
- 图片必须有准确的 `alt`
- 禁止远程图片、绝对路径和 `file://`；位图必须内嵌为 data URI
- 采用 CSS Grid/Flex 构建布局，不用绝对定位堆叠正文
- CSS 选择器必须限制作用范围。步骤编号使用 `.step > b:first-child` 一类直属选择器，不能用 `.step b:first-child` 误伤步骤内的粗体标题
- 禁止保留 `PAPERFLOW_TODO`、待填写、待精读或不可见占位内容

`90_Templates/Paper Poster.html` 只提供 schema、链接和占位结构，可以为具体论文重构视觉设计；不要受旧模板排版限制。

## 10. 必须完成的视觉 QA

写完 HTML 后不得直接交付。必须：

1. 用真实浏览器以 1600 × 1200 viewport 打开本地 HTML，并保存整页截图到临时目录或 Codex visualization 目录。
2. 验证 `.poster` 为 4:3，页面无横向滚动，所有图片 `complete=true` 且 `naturalWidth>0`；检查 `<img src>` 均以 `data:image/` 开头。
3. 检查所有 card/section 的 `scrollWidth`、`scrollHeight`，不得发生裁切或内容溢出。
4. 以不超过 900 px 的窄屏复查单栏布局。
5. 视觉检查标题、图注、表格、公式、关键数字、留白与字体大小；主图必须在实际尺寸下可辨认。
6. 对步骤编号、标签、强调文字等复用样式检查 computed style，避免选择器误命中。
7. 对照 PDF 再核验图号、表号和关键数字。
8. 运行：

   ```bash
   python3 99_System/Scripts/paperflow.py stage2-audit <package>
   ```

若 QA 发现问题，修改后重新截图和审计。只有最后一次渲染没有图片缺失、溢出、异常样式或不可读内容，Poster 才算完成。

## 11. 禁止事项

- 根据摘要直接制作完整 Poster
- 把飞书全文压缩后逐段搬进三栏
- 虚构结果、图示、作者机构或评测含义
- 只放最佳数字而隐藏 baseline、设置或反例
- 用十几个小卡片平均分配视觉权重
- 为填满空间堆入次要实验
- 把临时中间文件写入论文包
- 只做 HTML 语法检查，不做实际浏览器截图检查
