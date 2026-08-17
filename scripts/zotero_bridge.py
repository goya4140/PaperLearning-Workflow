#!/usr/bin/env python3
"""Incrementally turn newly saved Zotero papers into PaperLearning jobs.

The bridge reads Zotero's official local, read-only API. It never reads the
Zotero SQLite database and it never imports the existing library implicitly.
Run ``init`` once to establish a baseline, then ``scan`` or ``watch``.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import fcntl
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


VAULT = Path(__file__).resolve().parents[2]
SYSTEM = VAULT / "99_System"
CONFIG_PATH = SYSTEM / "config.json"
PAPERFLOW = Path(__file__).with_name("paperflow.py")
STATE_ROOT = SYSTEM / "state/zotero-bridge"
STATE_PATH = STATE_ROOT / "state.json"
JOBS_DIR = STATE_ROOT / "jobs"
LOCKS_DIR = STATE_ROOT / "locks"
AUTOMATION_PROMPT = SYSTEM / "ZOTERO_AUTOMATION_PROMPT.md"
ARXIV_PATTERN = re.compile(r"(?<!\d)(\d{4}\.\d{4,5})(?:v\d+)?(?!\d)", re.IGNORECASE)


class ItemBusy(RuntimeError):
    """Another bridge process is already handling this Zotero item."""


@contextlib.contextmanager
def item_lock(key: str):
    """Serialize scan/retry/automation work for one top-level Zotero item."""
    LOCKS_DIR.mkdir(parents=True, exist_ok=True)
    path = LOCKS_DIR / f"{key}.lock"
    with path.open("a+", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ItemBusy(f"Zotero item {key} is already being processed") from exc
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def config() -> Dict[str, Any]:
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def bridge_settings() -> Dict[str, Any]:
    return config().get("integrations", {}).get("zotero", {})


def api_base() -> str:
    return str(bridge_settings().get("local_api", "http://127.0.0.1:23119/api")).rstrip("/")


def request(path: str, *, json_response: bool = True) -> Tuple[Any, Dict[str, str]]:
    url = api_base() + "/" + path.lstrip("/")
    req = urllib.request.Request(url, headers={"Zotero-API-Version": "3"})
    try:
        with urllib.request.urlopen(req, timeout=8) as response:
            payload = response.read()
            headers = {key.casefold(): value for key, value in response.headers.items()}
    except urllib.error.HTTPError as exc:
        if exc.code == 403:
            raise RuntimeError(
                "Zotero local API is disabled. Enable Settings → Advanced → "
                "Allow other applications on this computer to communicate with Zotero."
            ) from exc
        raise RuntimeError(f"Zotero API returned HTTP {exc.code} for {url}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError("Zotero is not running or its local API is unavailable") from exc
    if not json_response:
        return payload.decode("utf-8", errors="replace").strip(), headers
    if not payload:
        return None, headers
    return json.loads(payload.decode("utf-8")), headers


def atomic_json(path: Path, value: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Use a per-process temporary file. A fixed ``state.json.tmp`` allowed a
    # stale/duplicate LaunchAgent instance to collide with the active watcher
    # on macOS, causing repeated EPERM failures and freezing the Zotero
    # library version.
    temp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    payload = json.dumps(value, ensure_ascii=False, indent=2) + "\n"
    temp.write_text(payload, encoding="utf-8")
    try:
        temp.replace(path)
    except PermissionError:
        # Some macOS-protected folders reject rename while still permitting a
        # direct write. Keep the bridge progressing rather than losing scans.
        path.write_text(payload, encoding="utf-8")
        temp.unlink(missing_ok=True)


def load_state() -> Dict[str, Any]:
    if not STATE_PATH.is_file():
        return {"version": 1, "library_version": None, "processed": {}}
    return json.loads(STATE_PATH.read_text(encoding="utf-8"))


def header_version(headers: Dict[str, str], fallback: int = 0) -> int:
    return int(headers.get("last-modified-version", fallback))


def item_data(item: Dict[str, Any]) -> Dict[str, Any]:
    data = item.get("data", item)
    return data if isinstance(data, dict) else {}


def item_key(item: Dict[str, Any]) -> str:
    data = item_data(item)
    return str(data.get("key") or item.get("key") or "")


def extract_arxiv_id(item: Dict[str, Any]) -> Optional[str]:
    data = item_data(item)
    candidates = [
        data.get("url", ""),
        data.get("DOI", ""),
        data.get("extra", ""),
        data.get("archiveLocation", ""),
        data.get("title", ""),
    ]
    combined = "\n".join(str(value) for value in candidates if value)
    match = ARXIV_PATTERN.search(combined)
    return match.group(1) if match else None


def local_pdf(parent_key: str) -> Optional[Path]:
    children, _ = request(f"users/0/items/{parent_key}/children?format=json&include=data")
    for child in children or []:
        data = item_data(child)
        if data.get("itemType") != "attachment":
            continue
        filename = str(data.get("filename", ""))
        content_type = str(data.get("contentType", ""))
        if content_type != "application/pdf" and not filename.casefold().endswith(".pdf"):
            continue
        key = item_key(child)
        if not key:
            continue
        try:
            file_url, _ = request(
                f"users/0/items/{key}/file/view/url", json_response=False
            )
        except RuntimeError:
            continue
        parsed = urllib.parse.urlparse(str(file_url))
        if parsed.scheme != "file":
            continue
        path = Path(urllib.parse.unquote(parsed.path)).resolve()
        if path.is_file() and path.suffix.casefold() == ".pdf":
            return path
    return None


def zotero_url(key: str) -> str:
    return f"zotero://select/library/items/{key}"


def zotero_web_url(item: Dict[str, Any]) -> str:
    links = item.get("links", {})
    if not isinstance(links, dict):
        return ""
    alternate = links.get("alternate", {})
    if not isinstance(alternate, dict):
        return ""
    href = str(alternate.get("href", "")).strip()
    return href if href.startswith(("https://", "http://")) else ""


def collection_catalog() -> Dict[str, str]:
    rows, _ = request("users/0/collections?format=json&include=data&limit=100")
    catalog: Dict[str, str] = {}
    for row in rows or []:
        data = item_data(row)
        key = str(data.get("key") or row.get("key") or "").strip()
        name = str(data.get("name", "")).strip()
        if key and name:
            catalog[key] = name
    return catalog


def normalize_collection_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", value.casefold()).strip("_")


def zotero_placement(item: Dict[str, Any]) -> Tuple[Optional[str], List[Dict[str, str]]]:
    data = item_data(item)
    keys = [str(key) for key in data.get("collections", []) if str(key).strip()]
    catalog = collection_catalog()
    records = [{"key": key, "name": catalog.get(key, "")} for key in keys]
    records = [record for record in records if record["name"]]
    settings = bridge_settings()
    explicit = settings.get("collection_to_obsidian", {})
    explicit = explicit if isinstance(explicit, dict) else {}
    inbox = VAULT / "01_Inbox"
    folders = [path.name for path in inbox.iterdir() if path.is_dir()]
    normalized_folders = {normalize_collection_name(name): name for name in folders}

    candidates: Dict[str, str] = {}
    for record in records:
        name = record["name"]
        target = str(explicit.get(name, "")).strip()
        if not target:
            target = normalized_folders.get(normalize_collection_name(name), "")
        if target:
            candidates[name] = target

    priority = settings.get("collection_priority", [])
    priority = [str(name) for name in priority] if isinstance(priority, list) else []
    ordered_names = priority + [record["name"] for record in records if record["name"] not in priority]
    target = next((candidates[name] for name in ordered_names if name in candidates), None)
    return target, records


def run(command: List[str], *, stdin: Optional[str] = None) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        command,
        cwd=VAULT,
        input=stdin,
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(detail or f"Command failed ({result.returncode}): {' '.join(command)}")
    return result


def package_for(pid: str) -> Optional[Path]:
    for meta_path in (VAULT / "01_Inbox").glob("*/*/source/metadata.json"):
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if str(meta.get("arxiv_id", "")) == pid:
            return meta_path.parent.parent
    return None


def prepare_item(item: Dict[str, Any], topic: Optional[str]) -> Dict[str, Any]:
    data = item_data(item)
    key = item_key(item)
    pid = extract_arxiv_id(item)
    if not key:
        raise RuntimeError("Zotero item has no stable key")
    if not pid:
        raise RuntimeError("No arXiv ID found in Zotero URL, DOI, Extra, archive field, or title")
    pdf = local_pdf(key)
    web_url = zotero_web_url(item)
    target_collection, zotero_collections = zotero_placement(item)
    collections_json = json.dumps(zotero_collections, ensure_ascii=False)
    command = [
        sys.executable,
        str(PAPERFLOW),
        "prepare",
        pid,
        "--zotero-item-key",
        key,
        "--zotero-url",
        zotero_url(key),
    ]
    if web_url:
        command += ["--zotero-web-url", web_url]
    if zotero_collections:
        command += ["--zotero-collections-json", collections_json]
    if target_collection:
        command += ["--collection", target_collection]
    if topic:
        command += ["--topic", topic]
    if pdf:
        command += ["--pdf", str(pdf)]
    added = str(data.get("dateAdded", ""))[:10]
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", added):
        command += ["--date", added]
    prepare = run(command)
    package = package_for(pid)
    if package is None:
        raise RuntimeError(f"paperflow completed but no package was found for {pid}")
    run(
        [
            sys.executable,
            str(PAPERFLOW),
            "link",
            str(package),
            "--zotero-item-key",
            key,
            "--zotero-url",
            zotero_url(key),
        ]
        + (["--zotero-web-url", web_url] if web_url else [])
        + (["--zotero-collections-json", collections_json] if zotero_collections else [])
        + (["--collection", target_collection] if target_collection else [])
    )
    package = package_for(pid)
    if package is None:
        raise RuntimeError(f"paperflow linked the item but no package was found for {pid}")
    return {
        "item_key": key,
        "arxiv_id": pid,
        "title": str(data.get("title", "")),
        "zotero_url": zotero_url(key),
        "zotero_web_url": web_url,
        "zotero_collections": zotero_collections,
        "obsidian_collection": target_collection or "",
        "pdf_path": str(pdf) if pdf else "",
        "package": str(package.relative_to(VAULT)),
        "paperflow_output": prepare.stdout.strip(),
    }


def launch_codex(job: Dict[str, Any]) -> None:
    prompt = AUTOMATION_PROMPT.read_text(encoding="utf-8")
    prompt = prompt.replace("{{PACKAGE}}", job["package"])
    prompt = prompt.replace("{{ZOTERO_ITEM_KEY}}", job["item_key"])
    codex = Path.home() / ".local/bin/codex"
    command = [
        str(codex) if codex.is_file() else "codex",
        "exec",
        "--skip-git-repo-check",
        "--config",
        'approval_policy="never"',
        "--sandbox",
        "danger-full-access",
        "-C",
        str(VAULT),
        "-",
    ]
    run(command, stdin=prompt)


def automation_issues(job: Dict[str, Any]) -> List[str]:
    """Check the artifacts Codex was asked to produce before claiming success."""
    package = VAULT / str(job.get("package", ""))
    metadata_path = package / "source" / "metadata.json"
    if not metadata_path.is_file():
        return ["metadata.json is missing"]
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ["metadata.json is unreadable"]
    poster_name = str(metadata.get("poster_file", ""))
    poster = package / poster_name if poster_name else None
    issues: List[str] = []
    if not poster or not poster.is_file():
        issues.append("poster is missing")
    else:
        html = poster.read_text(encoding="utf-8", errors="replace")
        if "PAPERFLOW_TODO" in html or "待填写" in html or "待精读" in html:
            issues.append("poster still contains template placeholders")
    mode = str(metadata.get("artifact_mode", "poster_feishu"))
    if mode == "poster_feishu":
        feishu = metadata.get("integrations", {}).get("feishu", {})
        draft_path = feishu.get("draft_path")
        if not feishu.get("url"):
            issues.append("Feishu URL is missing")
        if not draft_path or not (VAULT / str(draft_path)).is_file():
            issues.append("Feishu learning draft is missing")
    return issues


def save_job(key: str, job: Dict[str, Any]) -> None:
    path = JOBS_DIR / f"{key}.json"
    existing: Dict[str, Any] = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, json.JSONDecodeError):
            pass
    if job.get("status") != "failed":
        existing.pop("error", None)
    existing.update(job)
    atomic_json(path, existing)


def init_state() -> int:
    _, headers = request("users/0/items/top?limit=1&format=json&include=data")
    state = load_state()
    state["library_version"] = header_version(headers)
    state["initialized_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
    state.setdefault("processed", {})
    atomic_json(STATE_PATH, state)
    print(f"Initialized at Zotero library version {state['library_version']}; existing items were not imported.")
    return 0


def scan_once(topic: Optional[str], run_codex: bool) -> int:
    state = load_state()
    current = state.get("library_version")
    if current is None:
        raise RuntimeError("Bridge is not initialized. Run: zotero_bridge.py init")
    path = (
        "users/0/items/top?format=json&include=data&sort=dateAdded&direction=asc&since="
        + str(int(current))
    )
    items, headers = request(path)
    new_version = header_version(headers, int(current))
    failures = 0
    for item in items or []:
        key = item_key(item)
        if not key:
            continue
        record: Dict[str, Any] = {
            "version": 1,
            "status": "processing",
            "item_key": key,
            "observed_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        }
        try:
            with item_lock(key):
                record.update(prepare_item(item, topic))
                record["status"] = "acquired"
                if run_codex:
                    launch_codex(record)
                    issues = automation_issues(record)
                    if issues:
                        failures += 1
                        record["status"] = "automation_incomplete"
                        record["error"] = "; ".join(issues)
                    else:
                        record["status"] = "automation_finished"
        except ItemBusy as exc:
            print(f"[skip] {exc}")
            continue
        except Exception as exc:
            failures += 1
            record["status"] = "failed"
            record["error"] = str(exc)
        save_job(key, record)
        state.setdefault("processed", {})[key] = {
            "status": record["status"],
            "arxiv_id": record.get("arxiv_id", ""),
            "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        }
        print(f"[{record['status']}] {key}: {record.get('title') or record.get('error', '')}")
    state["library_version"] = new_version
    state["last_scan_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
    atomic_json(STATE_PATH, state)
    print(f"Scan complete: {len(items or [])} changed top-level item(s), {failures} failure(s).")
    return 1 if failures else 0


def retry_item(key: str, topic: Optional[str], run_codex: bool) -> int:
    item, _ = request(f"users/0/items/{key}?format=json&include=data")
    record: Dict[str, Any] = {
        "version": 1,
        "status": "processing",
        "item_key": key,
        "observed_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "retry": True,
    }
    try:
        with item_lock(key):
            record.update(prepare_item(item, topic))
            record["status"] = "acquired"
            if run_codex:
                launch_codex(record)
                issues = automation_issues(record)
                if issues:
                    record["status"] = "automation_incomplete"
                    record["error"] = "; ".join(issues)
                else:
                    record["status"] = "automation_finished"
    except ItemBusy as exc:
        print(f"[skip] {exc}")
        return 0
    except Exception as exc:
        record["status"] = "failed"
        record["error"] = str(exc)
    save_job(key, record)
    state = load_state()
    state.setdefault("processed", {})[key] = {
        "status": record["status"],
        "arxiv_id": record.get("arxiv_id", ""),
        "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
    }
    atomic_json(STATE_PATH, state)
    print(f"[{record['status']}] {key}: {record.get('title') or record.get('error', '')}")
    return 1 if record["status"] == "failed" else 0


def doctor() -> int:
    _, headers = request("", json_response=False)
    print(
        "Zotero local API ready: "
        f"Zotero {headers.get('x-zotero-version', '?')}, "
        f"API {headers.get('zotero-api-version', '?')}"
    )
    return 0


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description="Zotero → PaperLearning incremental bridge")
    sub = root.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor", help="check Zotero local API availability").set_defaults(func=lambda _: doctor())
    sub.add_parser("init", help="record a baseline without importing existing Zotero items").set_defaults(
        func=lambda _: init_state()
    )
    scan = sub.add_parser("scan", help="process changes since the last successful scan")
    scan.add_argument("--topic", help="paperflow topic override")
    scan.add_argument("--run-codex", action="store_true", help="run the full close-reading automation")
    scan.set_defaults(func=lambda args: scan_once(args.topic, args.run_codex))
    retry = sub.add_parser("retry", help="retry one Zotero item after a failed job")
    retry.add_argument("item_key", help="Zotero top-level item key")
    retry.add_argument("--topic", help="paperflow topic override")
    retry.add_argument("--run-codex", action="store_true", help="run the full close-reading automation")
    retry.set_defaults(func=lambda args: retry_item(args.item_key, args.topic, args.run_codex))
    watch = sub.add_parser("watch", help="continuously scan Zotero for new papers")
    watch.add_argument("--topic", help="paperflow topic override")
    watch.add_argument("--run-codex", action="store_true", help="run the full close-reading automation")
    watch.add_argument("--interval", type=int, help="poll interval in seconds")

    def watch_forever(args: argparse.Namespace) -> int:
        interval = args.interval or int(bridge_settings().get("poll_seconds", 15))
        if interval < 5:
            raise ValueError("Poll interval must be at least 5 seconds")
        while True:
            try:
                scan_once(args.topic, args.run_codex)
            except Exception as exc:
                print(f"[warn] {exc}", file=sys.stderr)
            time.sleep(interval)

    watch.set_defaults(func=watch_forever)
    return root


def main() -> int:
    args = parser().parse_args()
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
