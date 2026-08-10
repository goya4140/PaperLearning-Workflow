# 部署指南

## 1. 前置条件

- macOS、Python 3.9+、Zotero 7+、Obsidian。
- Codex CLI 已安装并能运行 `codex exec`。
- `lark-cli` 仅在需要自动创建飞书文档时安装。

在 Zotero 中打开：Preferences → Advanced → Allow other applications on this computer to communicate with Zotero。

## 2. 初始化 Vault

```bash
python3 scripts/install.py --vault "/绝对路径/PaperLearning-Vault"
```

安装器会创建 `00_Home/`、`01_Inbox/`、`03_Daily_Digests/`、`90_Templates/`、`99_System/`，并安装飞书笔记模板、Poster HTML 模板和公式指南。只在目标不存在时创建配置；已有文件会备份为 `.bak`，不会静默覆盖。

## 3. 配置 Zotero 文库映射

编辑 Vault 的 `99_System/config.json`：

```json
{
  "integrations": {
    "zotero": {
      "local_api": "http://127.0.0.1:23119/api",
      "collection_to_obsidian": {
        "My Collection": "my_collection"
      }
    }
  }
}
```

## 4. 配置飞书

```bash
lark-cli auth login --scope "drive:drive:readonly docx:document"
```

把 `integrations.feishu.enabled` 改为 `true`。创建文档后，按需要配置公开访问；默认不开放“任何人可编辑”。

## 5. 注册 macOS 后台服务

```bash
python3 "/绝对路径/PaperLearning-Vault/99_System/Scripts/zotero_bridge.py" init
python3 scripts/install.py --vault "/绝对路径/PaperLearning-Vault" --launch-agent
```

验证：

```bash
launchctl print gui/$(id -u)/com.paperlearning.zotero-bridge
```

## 6. 测试

```bash
python3 "/绝对路径/PaperLearning-Vault/99_System/Scripts/paperflow.py" prepare 2605.17969
python3 "/绝对路径/PaperLearning-Vault/99_System/Scripts/paperflow.py" doctor --strict
```

随后在 Zotero 收藏一篇新的 arXiv 论文，观察 `99_System/state/zotero-bridge/jobs/`。生成完成必须同时具备飞书草稿、飞书 URL 和无占位符 Poster。

## 故障排查

- `automation_incomplete`：先查看 job JSON 的 `error`，不要重复启动多个 watcher；修复后使用 `retry <item-key> --run-codex`。
- 飞书权限错误：确认 user 身份已授权所需 scope；不要把 app secret 写入仓库。
- Poster 图片破损：运行 `inline-poster-assets <package>`，确保图片变成 data URI。
- 论文重复：按 arXiv ID/DOI 查找已有包，不要手工建立第二份。
