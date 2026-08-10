# PaperLearning Workflow

一个面向 Codex 的 Zotero → 飞书 → Obsidian 论文学习工作流。

目标是：把论文保存进 Zotero 后，自动按 Zotero 文库放入 Obsidian，对 arXiv 论文下载 PDF/TeX，生成飞书精读草稿与公开文档，再生成一个自包含的 HTML Poster，并在三端之间建立回链。

## 给 Codex 的部署方式

把本仓库链接发给 Codex，并告诉它：

> 请阅读这个仓库的 README、AGENTS.md 和 `docs/DEPLOYMENT.md`，把 PaperLearning Workflow 部署到我的 Obsidian Vault。先检查环境和现有文件，不要覆盖已有论文；需要授权时停下来提示我。

Codex 会使用 `scripts/install.py` 完成安全初始化。它不会上传你的论文、Zotero 数据库或飞书内容。

## 三端职责

- Zotero：网页收藏、元数据和文库入口。
- 飞书：第一次学习、完整解释、证据账本和 URL 分享。
- Obsidian：按文库组织论文，并以单文件 HTML Poster 快速查阅。

## 手动快速开始

```bash
python3 scripts/install.py --vault "/path/to/PaperLearning-Vault"
```

安装后，在 Zotero 中开启本地 API，并运行：

```bash
python3 "/path/to/PaperLearning-Vault/99_System/Scripts/zotero_bridge.py" init
python3 "/path/to/PaperLearning-Vault/99_System/Scripts/zotero_bridge.py" watch --run-codex
```

macOS 后台服务安装与权限配置见 [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md)。

## 安全边界

- 配置模板不包含任何个人 token、论文内容或绝对路径。
- 飞书公开编辑权限默认关闭，必须由用户明确选择后再配置。
- Zotero bridge 只使用 Zotero 官方本地 API，不读取 SQLite 数据库。
- 论文包以 arXiv ID/DOI 去重，不静默覆盖重名目录。

## 目录

- `scripts/`：通用 Paperflow、Zotero bridge 和安装器。
- `templates/`：输出协议、飞书笔记协议和 Codex 自动化提示词。
- `templates/Feishu Paper Note Template.md`：飞书精读笔记模板；按论文实际结构裁剪，不强制固定章节数量。
- `templates/Paper Poster.html`：Obsidian 单文件 HTML Poster 模板，含三端回链、证据区和内联图占位。
- `templates/FEISHU_FORMULA_GUIDE.md`：飞书公式写法与审计规则。
- `docs/DEPLOYMENT.md`：部署、授权、故障排查和升级说明。
