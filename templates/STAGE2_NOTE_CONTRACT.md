# 第 2 阶段协议：飞书精读与 Obsidian Poster

文件名为兼容旧流程保留；新流程不再生成论文包内 Markdown 知识详解。

## 1. 一次精读，两种呈现

生成前必须读取 `source/metadata.json`、`source/paper.pdf`、`source/latex/`，并运行 `stage2-context`。一次主张—证据—边界分析同时供给：

- **飞书文档**：完整学习叙事、数学、实验、判断和研究启发；
- **Obsidian Poster**：30–60 秒可扫读的视觉论证。

不能先写一份 Obsidian 长文再改写飞书；这样会重复耗时。飞书本地审计稿直接写入 `99_System/state/zotero-bridge/jobs/<id>-feishu.md`。

## 2. 精读范围

至少覆盖摘要、引言、相关工作、方法、主实验、关键消融、局限与结论；必要时读取附录。数字必须落到 Table/Figure/Section/Appendix，不能根据摘要补全实验。

主张—证据—边界清单至少包含：信息类型、claim、原文定位、设置、结果、能支持什么、不能支持什么。严格区分：

- 论文原文；
- 相关文献；
- 合理推断；
- 不确定猜测。

## 3. 飞书职责

完整执行 `FEISHU_NOTE_CONTRACT.md`。本地稿通常不少于 3,500 字符，至少两个原文定位，并包含一句话结论、问题、方法、实验、局限和研究启发。飞书创建后把 URL、doc token 与本地 draft path 写回 metadata。

## 4. Poster 职责

创建或更新 Poster 时调用 `paper2poster-poster` skill，并执行 `POSTER_GENERATION_PROMPT.md`：

- 横向三栏，问题/机制、主视觉、证据/边界；
- 顶部 3–4 个带设置的关键数字；
- 至少一个论文原图或忠实内联 SVG；
- 只保留影响核心判断的内容；
- 顶部只链接飞书笔记、幻觉翻译中文版 PDF 与 arXiv 原文页；
- 不再链接 Obsidian Markdown。

所有位图在最终审计前运行 `inline-poster-assets`，确保 HTML 单文件可显示。

## 5. 完成顺序

1. `stage2-context` 与原文精读；
2. 生成飞书本地稿；
3. 创建飞书文档、设置分享权限；
4. 使用同一证据清单生成 Poster；
5. `paperflow.py link ... --feishu-draft <draft>` 写回链接；
6. `poster-figure` 转换需要的图；
7. `inline-poster-assets` 内嵌图片；
8. 浏览器完成 1600×1200 和窄屏 QA；
9. `stage2-audit`、`mark-explained`、`organize`、`index`。

## 6. 质量优先级

结论准确 > 证据可定位 > 边界清楚 > 主图可读 > 响应速度 > 视觉装饰。快速响应来自消除重复写作，不来自跳过原文或审计。
