# Stage 2 · 飞书精读与 Poster 执行提示

目标：只做一次原文精读，直接生成飞书学习笔记和 Obsidian HTML Poster；不得生成新的论文包 Markdown 详解。

## 执行

1. 读取 `STAGE2_NOTE_CONTRACT.md`、`FEISHU_NOTE_CONTRACT.md` 和 `POSTER_GENERATION_PROMPT.md`。
2. 运行 `stage2-context <package>`，读取 metadata、PDF、TeX 与生成的阅读导航。若 `metadata.latex.status=no_tex` 或 `source/latex` 为空，明确切换为 PDF-only 模式：只依据 `source/paper.pdf`（必要时使用 PDF 文本提取/OCR）精读，不因缺少 TeX 停止；无法从 PDF 确认的内容标记为未知。
3. 覆盖摘要、引言、相关工作、方法、主实验、消融、局限/结论，建立主张—证据—边界清单。
4. 直接生成 `99_System/state/zotero-bridge/jobs/<id>-feishu.md`，严格按 `FEISHU_NOTE_CONTRACT.md` 和 `90_Templates/Feishu Paper Note Template.md` 组织，不要先创建 Obsidian 长文。
5. 创建飞书文档、设置配置中的公开权限，并用 `paperflow link` 写回 URL、token、draft path。飞书使用原生 Callout、Grid、表格、编号列表和图片块，不把 Markdown 符号原样贴入。
6. 调用 `paper2poster-poster` skill，从同一证据清单压缩出 Poster；原图优先，不能根据摘要制作。
7. PDF/EPS 图用 `poster-figure` 转 PNG；HTML 完成后运行 `inline-poster-assets`。
8. 浏览器以 1600×1200 和不超过 900 px 的窄屏 QA，检查图片 naturalWidth、溢出、表格、图注与关键数字。
9. 填写 dimensions 和 index_summary，运行 `stage2-audit`、`mark-explained`、`organize`、`index`。

## 禁止

- 新建 `<slug>.md`；
- 把飞书稿复制一份到论文包；
- 使用远程图片、`file://`、绝对图片路径或 PDF/EPS `<img>`；
- 跳过 baseline、设置或证据边界；
- 为速度牺牲原文核验。

## 公式硬约束

- 读取并遵守 `FEISHU_NOTE_CONTRACT.md` 的“在飞书写公式”部分。
- 公式统一使用完整 `<equation>...</equation>` 标签；不得使用 `$...$`、`$$...$$`、`\(...\)`、`\[...\]` 或裸 LaTeX。
- 每个公式后解释符号和 intuition；创建后回读文档，确认没有“无效公式”提示。

## 飞书版式选择原则

- 方法部分优先采用“机制说明 → pipeline → 方法图 → 方法解释”的叙事，但机制数量、步骤数量和载体按论文决定。
- 在问题与动机之后、方法之前，增加“与之前方法的对比”模块；用方法谱系、对比表、差异列表或证据总结回答本文改变了什么。
- 结果部分选择最能承载证据的表格、图、案例或组合，不强制同时生成结果表和结果图。
- 信息卡、Grid、对比表、局限表都是可选表达方式；只有当论文存在对应结构时才使用。
- 每张图、每张表都必须紧跟对应论点，并带原文定位和一句解释；禁止把图表集中到文末。
