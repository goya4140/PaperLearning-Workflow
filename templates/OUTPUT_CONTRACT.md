# 统一论文包输出协议

## 目录与平台职责

```text
01_Inbox/<Zotero 映射文库>/<arxiv-id>_<slug>/
├── source/
│   ├── latex/                # TeX、BibTeX、论文原图等
│   ├── metadata.json         # 身份、来源、状态、分类、回链与索引维度
│   ├── paper.pdf
│   └── poster-assets/        # 可选：Poster 编辑时使用的浏览器友好图片
└── <slug>_poster.html        # Obsidian 中唯一学习产物
```

- **Zotero**：采集入口，并决定论文的物理文库。
- **飞书**：完整精读、证据讲解和可分享学习笔记。
- **Obsidian**：保存来源、元数据、HTML Poster 与总索引；新论文不再生成 Markdown 详解。

旧包中的 Markdown 笔记属于历史资产，保留但不再作为新流程的必需产物。

## Zotero 文库映射

1. `integrations.zotero.collection_to_obsidian` 显式映射优先。
2. 未配置显式映射时，Zotero 文库名与 `01_Inbox/` 目录名按大小写不敏感、分隔符归一化后自动匹配。
3. 一个条目属于多个已映射文库时，按 `collection_priority` 选择唯一主目录。
4. 没有可映射 Zotero 文库时，才回退到 Topic 分类。
5. `metadata.json.placement.source=zotero_collection` 后，Topic 整理不得把论文移出该目录。

## 三阶段完成标准

### 第 1 阶段 · 获取（`acquired`）

1. 根据 Zotero 文库建立论文包；进入日期只写入 metadata。
2. `source/latex/`、`source/metadata.json`、`source/paper.pdf` 存在且可读。
3. metadata 保存 arXiv 版本、来源 URL、PDF/e-print 字节数、SHA-256、TeX 树指纹与 Zotero collection key/name。
4. 创建 Poster 骨架，不创建 Obsidian Markdown。
5. `stage1-audit` 通过。

### 第 2 阶段 · 解读（`explained`）

1. 实际精读 PDF/TeX，先建立主张—证据—边界清单。
2. 飞书学习笔记满足 `FEISHU_NOTE_CONTRACT.md`，本地审计稿保存在 `99_System/state/zotero-bridge/jobs/`。
3. 飞书文档已发布，并按配置设置公开权限。
4. HTML Poster 完成一屏三栏视觉论证，包含问题、方法、证据、边界和 Takeaway。
5. Poster 顶部只保留三个跳转：飞书笔记、`https://hjfy.top/arxiv/<arxiv-id>` 中文版 PDF、arXiv 原文页。
6. Poster 不包含占位文字、外部脚本、外部样式或远程图片。
7. 位图最终通过 `inline-poster-assets` 内嵌为 data URI；目录移动后仍能显示。
8. `stage2-audit` 与 `mark-explained` 通过。

### 第 3 阶段 · 索引（`indexed`）

1. 根据原文填写 institutions/topics/benchmarks/methods/tasks 与 `index_summary`。
2. `organize` 只推进状态和索引，不覆盖 Zotero 决定的物理目录。
3. `00_Home/Paper Index.md` 中论文标题直接打开 Poster，飞书列打开完整精读。
4. `index` 与当前论文校验通过；全库历史问题单独报告。

## Poster 图片与自包含

- 优先使用论文原图；PDF/EPS 先用 `poster-figure` 转换到当前包的 `source/poster-assets/`。
- HTML 完成后运行：

  ```bash
  python3 99_System/Scripts/paperflow.py inline-poster-assets <package>
  ```

- `poster_feishu` 模式下，每个 `<img>` 必须使用 `data:image/...;base64,...`；禁止 `file://`、绝对路径、远程 URL、PDF/EPS 直接作为图片源。
- 图片必须有准确 `alt`，使用 `object-fit: contain`，在 1600×1200 与窄屏下验证自然尺寸、溢出和可读性。
- HTML 仍保留 `source/poster-assets/` 作为可编辑源，但浏览时不依赖这些文件。

## 状态

- `acquired`：来源与 Poster 骨架已建立。
- `explained`：飞书精读与 Obsidian Poster 均完成并通过审计。
- `indexed`：维度和索引完成。
- `failed`：任一必需环节失败，保留原因，不伪装完成。
