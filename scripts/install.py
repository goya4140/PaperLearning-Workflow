#!/usr/bin/env python3
"""Install the PaperLearning workflow into an existing or new Obsidian Vault."""
from __future__ import annotations

import argparse
import json
import os
import plistlib
import shutil
from datetime import datetime
from pathlib import Path


REPO = Path(__file__).resolve().parents[1]
FILES = {
    "scripts/paperflow.py": "99_System/Scripts/paperflow.py",
    "scripts/zotero_bridge.py": "99_System/Scripts/zotero_bridge.py",
    "templates/OUTPUT_CONTRACT.md": "99_System/OUTPUT_CONTRACT.md",
    "templates/FEISHU_NOTE_CONTRACT.md": "99_System/FEISHU_NOTE_CONTRACT.md",
    "templates/STAGE2_NOTE_CONTRACT.md": "99_System/STAGE2_NOTE_CONTRACT.md",
    "templates/STAGE2_AUTOMATION_PROMPT.md": "99_System/STAGE2_AUTOMATION_PROMPT.md",
    "templates/ZOTERO_AUTOMATION_PROMPT.md": "99_System/ZOTERO_AUTOMATION_PROMPT.md",
    "templates/POSTER_GENERATION_PROMPT.md": "99_System/POSTER_GENERATION_PROMPT.md",
    "templates/FEISHU_FORMULA_GUIDE.md": "99_System/FEISHU_FORMULA_GUIDE.md",
    "templates/Feishu Paper Note Template.md": "90_Templates/Feishu Paper Note Template.md",
    "templates/Paper Poster.html": "90_Templates/Paper Poster.html",
}


def copy_if_safe(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        stamp = datetime.now().strftime("%Y%m%d%H%M%S")
        backup = dst.with_name(dst.name + f".{stamp}.bak")
        shutil.copy2(dst, backup)
        print(f"Backed up {dst} -> {backup}")
    shutil.copy2(src, dst)
    print(f"Installed {dst}")


def install_config(vault: Path) -> None:
    target = vault / "99_System/config.json"
    if target.exists():
        print(f"Kept existing config: {target}")
        return
    example = json.loads((REPO / "templates/config.example.json").read_text())
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(example, ensure_ascii=False, indent=2) + "\n")
    print(f"Created {target}; edit collection_to_obsidian before starting the watcher.")


def install_launch_agent(vault: Path) -> None:
    agents = Path.home() / "Library/LaunchAgents"
    agents.mkdir(parents=True, exist_ok=True)
    plist_path = agents / "com.paperlearning.zotero-bridge.plist"
    bridge = vault / "99_System/Scripts/zotero_bridge.py"
    log_dir = vault / "99_System/state/zotero-bridge"
    log_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "Label": "com.paperlearning.zotero-bridge",
        "ProgramArguments": ["/usr/bin/python3", str(bridge), "watch", "--run-codex", "--interval", "15"],
        "WorkingDirectory": str(vault),
        "RunAtLoad": True,
        "KeepAlive": True,
        "EnvironmentVariables": {
            "PATH": f"{Path.home() / '.local/bin'}:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            "PYTHONUNBUFFERED": "1",
        },
        "StandardOutPath": str(log_dir / "launchd.stdout.log"),
        "StandardErrorPath": str(log_dir / "launchd.stderr.log"),
    }
    if plist_path.exists():
        stamp = datetime.now().strftime("%Y%m%d%H%M%S")
        shutil.copy2(plist_path, plist_path.with_name(plist_path.name + f".{stamp}.bak"))
    with plist_path.open("wb") as handle:
        plistlib.dump(payload, handle)
    print(f"Wrote {plist_path}")
    print("Load it with: launchctl bootstrap gui/$(id -u)", plist_path)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--vault", required=True, help="absolute path to an Obsidian Vault")
    parser.add_argument("--launch-agent", action="store_true", help="write the macOS LaunchAgent plist")
    args = parser.parse_args()
    vault = Path(args.vault).expanduser().resolve()
    vault.mkdir(parents=True, exist_ok=True)
    for directory in ("00_Home", "01_Inbox", "03_Daily_Digests", "90_Templates", "99_System"):
        (vault / directory).mkdir(parents=True, exist_ok=True)
    install_config(vault)
    for source, relative in FILES.items():
        copy_if_safe(REPO / source, vault / relative)
    if args.launch_agent:
        install_launch_agent(vault)
    print("Installation complete. Run zotero_bridge.py init before watch.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
