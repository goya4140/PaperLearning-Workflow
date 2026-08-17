# Zotero 新论文快速学习任务

处理论文包：`{{PACKAGE}}`  
来源 Zotero item key：`{{ZOTERO_ITEM_KEY}}`

1. 读取 `AGENTS.md`、`OUTPUT_CONTRACT.md`、`STAGE2_NOTE_CONTRACT.md`、`STAGE2_AUTOMATION_PROMPT.md`、`FEISHU_NOTE_CONTRACT.md` 和 `POSTER_GENERATION_PROMPT.md`。
2. 确认 `metadata.placement.source`：若为 `zotero_collection`，不得按 Topic 移动目录。
3. 运行 `stage2-context {{PACKAGE}}`，精读 PDF/TeX，一次性建立主张—证据—边界清单。若论文没有 TeX source，切换为 PDF-only 模式，只读取 `source/paper.pdf`，不要因为缺少 TeX 中止流程。
4. 直接依据 `FEISHU_NOTE_CONTRACT.md` 和 `90_Templates/Feishu Paper Note Template.md` 生成 `99_System/state/zotero-bridge/jobs/<arxiv-id>-feishu.md`；不要生成或补写 Obsidian Markdown。
5. `integrations.feishu.enabled=true` 时用 `lark-cli docs +create` 创建飞书文档；按 `public_sharing` 增量设置权限并 GET 回读。失败时保留草稿和真实错误。
6. 运行：

   ```bash
   python3 99_System/Scripts/paperflow.py link {{PACKAGE}} \
     --feishu-url <url> \
     --feishu-doc-token <token> \
     --feishu-draft 99_System/state/zotero-bridge/jobs/<arxiv-id>-feishu.md
   ```

7. 调用 `paper2poster-poster` skill，使用相同证据清单完成单文件 HTML Poster。顶部只保留飞书笔记、`https://hjfy.top/arxiv/<arxiv-id>` 中文版 PDF、arXiv 原文页三个链接。
8. 原图需要转换时运行 `poster-figure`；完成 HTML 后必须运行 `inline-poster-assets {{PACKAGE}}`，保证所有位图成为 data URI。
9. 浏览器完成 1600×1200 与窄屏视觉 QA；不得有破图、溢出或不可读图注。
10. 根据原文填写 dimensions 与 index_summary，依次运行 `stage2-audit`、`mark-explained`、`organize`、`index`。全库历史 doctor 问题单独报告，不把无关旧包问题写成本论文失败。

飞书版式原则：以顶部结论和清晰叙事为起点，依次考虑问题与动机、与之前方法的对比、方法、评测和证据；每一层按论文实际结构选择信息卡、Grid、对比表、pipeline、方法图、结果表、结果图、局限表或研究启发模块。任何数量、列数和具体载体都不是硬编码；所有图片和表格必须紧跟其解释的论点，并保留原文定位。

公式规则：所有数学内容使用完整 `<equation>...</equation>` 标签写入飞书；禁止 `$...$`、`$$...$$`、`\(...\)`、`\[...\]` 和裸 LaTeX 命令。公式后必须解释符号与直觉，创建后回读检查“无效公式”。
