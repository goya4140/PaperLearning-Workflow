# PaperLearning Workflow — Codex Deployment Rules

这是一个只服务于 AI 论文学习的部署仓库。部署到用户指定的 Obsidian Vault 时：

1. 先读取 `README.md` 和 `docs/DEPLOYMENT.md`。
2. 不删除或覆盖已有论文、已有配置或外部原始输入。
3. 把 `templates/` 中的协议复制到 Vault 的 `99_System/`，把 `scripts/` 复制到 `99_System/Scripts/`。
4. 生成配置时使用用户选择的 Vault 路径、Zotero 文库映射和飞书设置；不写入密钥。
5. 飞书公开编辑权限必须先向用户说明风险并获得明确确认；默认保持关闭。
6. 启动 watcher 前，先运行 `py_compile`、`paperflow.py doctor --strict`，并确认没有重复的 bridge 进程。
7. 论文生成不完整时，读取 job 状态、检查 `PAPERFLOW_TODO` 和 Feishu 草稿，再执行单条 retry；禁止并发重复生成。
