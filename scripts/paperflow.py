#!/usr/bin/env python3
"""PaperLearning deterministic three-stage workflow and generated indexes.

The script uses only Python 3.9's standard library. It intentionally does not
call an LLM; Codex is responsible for selection, close reading, and explanation.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import html
import io
import itertools
import json
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple


VAULT = Path(__file__).resolve().parents[2]
SYSTEM = VAULT / "99_System"
CONFIG_PATH = SYSTEM / "config.json"
STATE_DIR = SYSTEM / "state"
NOTE_TEMPLATE = VAULT / "90_Templates" / "Paper Note.md"
POSTER_TEMPLATE = VAULT / "90_Templates" / "Paper Poster.html"
INDEX_PATH = VAULT / "00_Home" / "Paper Index.md"
METADATA_REL = Path("source/metadata.json")
ARXIV_API = "https://export.arxiv.org/api/query"
ARXIV_SOURCE = "https://export.arxiv.org/e-print"
USER_AGENT = "PaperLearning-Vault/1.0 (personal research workflow)"
MAX_SOURCE_FILES = 10_000
MAX_SOURCE_MEMBER_BYTES = 512 * 1024 * 1024
MAX_SOURCE_TOTAL_BYTES = 2 * 1024 * 1024 * 1024
ATOM = {"atom": "http://www.w3.org/2005/Atom"}
ARXIV = {"arxiv": "http://arxiv.org/schemas/atom"}
OPENSEARCH = {"opensearch": "http://a9.com/-/spec/opensearch/1.1/"}
TODO = "PAPERFLOW_TODO"
STAGE_NUMBER = {"prepared": 1, "acquired": 1, "explained": 2, "complete": 3, "indexed": 3}
_LAST_ARXIV_METADATA_REQUEST = 0.0
DAILY_DIGEST_GENERATOR = '<meta name="generator" content="PaperLearning-Daily-Digest">'
SYNC_BLOCK_START = "<!-- DAILY_DIGEST_SYNC:START -->"
SYNC_BLOCK_END = "<!-- DAILY_DIGEST_SYNC:END -->"


def load_config() -> Dict[str, Any]:
    data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    if data.get("version") != 1:
        raise ValueError("Unsupported config version")
    return data


def clean_text(value: Optional[str]) -> str:
    value = value or ""
    value = re.sub(r"\$([^$]+)\$", r"\1", value)
    value = re.sub(r"\\[A-Za-z]+\{([^{}]*)\}", r"\1", value)
    value = re.sub(r"\\[A-Za-z]+", "", value)
    return re.sub(r"\s+", " ", value).strip()


def parse_time(value: str) -> dt.datetime:
    result = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        result = result.replace(tzinfo=dt.timezone.utc)
    return result.astimezone(dt.timezone.utc)


def arxiv_id(value: str) -> str:
    match = re.search(r"(?<!\d)(\d{4}\.\d{4,5})(?:v\d+)?(?!\d)", value)
    if not match:
        raise ValueError(f"Cannot find a modern arXiv id in: {value}")
    return match.group(1)


def request(url: str) -> bytes:
    global _LAST_ARXIV_METADATA_REQUEST
    is_arxiv_metadata = url.startswith(ARXIV_API) or "/rss/" in url and "arxiv.org" in url
    if is_arxiv_metadata and _LAST_ARXIV_METADATA_REQUEST:
        remaining = 3.1 - (time.monotonic() - _LAST_ARXIV_METADATA_REQUEST)
        if remaining > 0:
            time.sleep(remaining)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    waits = [3, 9, 20]
    for attempt, wait in enumerate(waits):
        try:
            with urllib.request.urlopen(req, timeout=45) as response:
                if is_arxiv_metadata:
                    _LAST_ARXIV_METADATA_REQUEST = time.monotonic()
                return response.read()
        except urllib.error.HTTPError as exc:
            if exc.code not in (429, 500, 502, 503, 504) or attempt == len(waits) - 1:
                raise
        except urllib.error.URLError:
            if attempt == len(waits) - 1:
                raise
        time.sleep(wait)
    raise RuntimeError("request retry exhausted")


def atomic_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(content, encoding="utf-8")
    temp.replace(path)


def digest_payload(report: Dict[str, Any]) -> bytes:
    payload = {key: value for key, value in report.items() if key not in ("content_sha256", "local")}
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def read_sync_resource(root: str, relative: str) -> Tuple[bytes, str]:
    if root.startswith(("https://", "http://")):
        url = urllib.parse.urljoin(root.rstrip("/") + "/", relative)
        return request(url), url
    base = Path(root).expanduser().resolve()
    target = (base / relative).resolve()
    if base != target and base not in target.parents:
        raise ValueError(f"Unsafe digest path: {relative}")
    return target.read_bytes(), str(target)


def digest_source_root(config: Dict[str, Any], override: Optional[str]) -> str:
    if override:
        return override
    settings = config.get("daily_digest", {})
    local = Path(str(settings.get("local_repo", "../PaperLearning-Daily-Digest")))
    if not local.is_absolute():
        local = (VAULT / local).resolve()
    docs = local / "docs"
    if docs.is_dir():
        return str(docs)
    remote = str(settings.get("base_url", "")).strip()
    if not remote:
        raise ValueError("No local Daily-Digest repository or daily_digest.base_url configured")
    return remote


def arxiv_query_date_for_digest(target_date: dt.date, settings: Dict[str, Any]) -> dt.date:
    query_date = target_date - dt.timedelta(days=int(settings.get("submission_lag_days", 1)))
    if settings.get("reuse_latest_on_non_announcement_days", True):
        offsets = {0: 3, 5: 2, 6: 3}
        if target_date.weekday() in offsets:
            query_date = target_date - dt.timedelta(days=offsets[target_date.weekday()])
    return query_date


def parse_feed(payload: bytes) -> List[Dict[str, Any]]:
    root = ET.fromstring(payload)
    papers = []
    for entry in root.findall("atom:entry", ATOM):
        raw_id = clean_text(entry.findtext("atom:id", default="", namespaces=ATOM))
        if not raw_id:
            continue
        pid = re.sub(r"v\d+$", "", raw_id.rsplit("/", 1)[-1])
        links = {}
        for node in entry.findall("atom:link", ATOM):
            if node.attrib.get("rel") == "alternate":
                links["url"] = node.attrib.get("href", "")
            if node.attrib.get("title") == "pdf":
                links["pdf_url"] = node.attrib.get("href", "")
        author_details = []
        for author in entry.findall("atom:author", ATOM):
            name = clean_text(author.findtext("atom:name", default="", namespaces=ATOM))
            affiliation = clean_text(author.findtext("arxiv:affiliation", default="", namespaces=ARXIV))
            author_details.append({"name": name, "affiliation": affiliation})
        affiliations = sorted(
            {item["affiliation"] for item in author_details if item["affiliation"]},
            key=str.casefold,
        )
        primary = entry.find("arxiv:primary_category", ARXIV)
        version_match = re.search(r"v(\d+)$", raw_id)
        papers.append(
            {
                "id": pid,
                "version": int(version_match.group(1)) if version_match else None,
                "title": clean_text(entry.findtext("atom:title", default="", namespaces=ATOM)),
                "abstract": clean_text(entry.findtext("atom:summary", default="", namespaces=ATOM)),
                "authors": [item["name"] for item in author_details],
                "author_details": author_details,
                "affiliations": affiliations,
                "published": clean_text(entry.findtext("atom:published", default="", namespaces=ATOM)),
                "updated_source": clean_text(entry.findtext("atom:updated", default="", namespaces=ATOM)),
                "categories": [node.attrib.get("term", "") for node in entry.findall("atom:category", ATOM)],
                "primary_category": primary.attrib.get("term", "") if primary is not None else "",
                "comment": clean_text(entry.findtext("arxiv:comment", default="", namespaces=ARXIV)),
                "journal_ref": clean_text(entry.findtext("arxiv:journal_ref", default="", namespaces=ARXIV)),
                "doi": clean_text(entry.findtext("arxiv:doi", default="", namespaces=ARXIV)),
                "url": links.get("url", f"https://arxiv.org/abs/{pid}"),
                "pdf_url": links.get("pdf_url", f"https://arxiv.org/pdf/{pid}"),
            }
        )
    return papers


def fetch_one(pid: str) -> Dict[str, Any]:
    params = urllib.parse.urlencode({"id_list": pid, "max_results": 1})
    papers = parse_feed(request(f"{ARXIV_API}?{params}"))
    if not papers:
        raise RuntimeError(f"No arXiv metadata for {pid}")
    return papers[0]


def arxiv_daily_url(config: Dict[str, Any], date: dt.date, start: int = 0) -> str:
    settings = config.get("arxiv", {})
    categories = [str(item).strip() for item in settings.get("categories", []) if str(item).strip()]
    if not categories:
        raise ValueError("config.arxiv.categories must not be empty")
    category_query = " OR ".join(f"cat:{category}" for category in categories)
    day = date.strftime("%Y%m%d")
    params = urllib.parse.urlencode(
        {
            "search_query": f"({category_query}) AND submittedDate:[{day}0000 TO {day}2359]",
            "start": start,
            "max_results": int(settings.get("page_size", 1000)),
            "sortBy": "submittedDate",
            "sortOrder": "descending",
        }
    )
    return f"{settings.get('api_url', ARXIV_API)}?{params}"


def feed_total(payload: bytes) -> int:
    root = ET.fromstring(payload)
    value = root.findtext("opensearch:totalResults", default="0", namespaces=OPENSEARCH)
    return int((value or "0").strip())


def parse_arxiv_rss(payload: bytes, category: str, date: dt.date) -> List[Dict[str, Any]]:
    root = ET.fromstring(payload)
    dc = {"dc": "http://purl.org/dc/elements/1.1/"}
    papers: List[Dict[str, Any]] = []
    for item in root.findall("./channel/item"):
        raw_date = clean_text(item.findtext("pubDate", default=""))
        if not raw_date or parsedate_to_datetime(raw_date).date() != date:
            continue
        announce_type = clean_text(item.findtext("arxiv:announce_type", default="new", namespaces=ARXIV))
        if announce_type not in {"new", "cross"}:
            continue
        url = clean_text(item.findtext("link", default=""))
        try:
            pid = arxiv_id(url)
        except ValueError:
            continue
        description = clean_text(item.findtext("description", default=""))
        description = re.sub(
            rf"^arXiv:{re.escape(pid)}v\d+\s+Announce Type:\s*\w+\s+Abstract:\s*",
            "",
            description,
        )
        creator = clean_text(item.findtext("dc:creator", default="", namespaces=dc))
        published = parsedate_to_datetime(raw_date).astimezone(dt.timezone.utc).isoformat()
        papers.append(
            {
                "id": pid,
                "version": None,
                "title": clean_text(item.findtext("title", default="")),
                "abstract": description,
                "authors": [value.strip() for value in creator.split(",") if value.strip()],
                "author_details": [],
                "affiliations": [],
                "published": published,
                "updated_source": "",
                "categories": [category],
                "primary_category": category,
                "comment": "",
                "journal_ref": "",
                "doi": "",
                "url": f"https://arxiv.org/abs/{pid}",
                "pdf_url": f"https://arxiv.org/pdf/{pid}",
                "announce_type": announce_type,
            }
        )
    return papers


def fetch_arxiv_rss(config: Dict[str, Any], date: dt.date) -> Dict[str, Any]:
    settings = config.get("arxiv", {})
    categories = [str(item).strip() for item in settings.get("categories", []) if str(item).strip()]
    base = str(settings.get("rss_url", "https://arxiv.org/rss")).rstrip("/")
    source_urls: List[str] = []
    by_id: Dict[str, Dict[str, Any]] = {}
    for category in categories:
        url = f"{base}/{urllib.parse.quote(category, safe='.') }"
        source_urls.append(url)
        for paper in parse_arxiv_rss(request(url), category, date):
            existing = by_id.get(paper["id"])
            if existing:
                existing["categories"] = sorted(set(existing["categories"] + paper["categories"]))
            else:
                by_id[paper["id"]] = paper
    papers = sorted(by_id.values(), key=lambda item: item["id"], reverse=True)
    for rank, paper in enumerate(papers, 1):
        paper["rank"] = rank
        paper["metadata_source"] = "arxiv-rss"
    if not papers:
        raise RuntimeError(f"official arXiv RSS has no new/cross items for {date}")
    return {
        "version": 2,
        "metadata_source": "arxiv-rss",
        "source_url": source_urls[0],
        "source_urls": source_urls,
        "requested_date": date.isoformat(),
        "query_window_utc": [f"{date.isoformat()}T00:00:00Z", f"{date.isoformat()}T23:59:59Z"],
        "arxiv_publication_date_utc": sorted(
            {str(item.get("published", ""))[:10] for item in papers if item.get("published")}
        ),
        "categories": categories,
        "fetched_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "total_reported": len(papers),
        "candidate_count": len(papers),
        "papers": papers,
    }


def fetch_arxiv_daily(config: Dict[str, Any], date: dt.date) -> Dict[str, Any]:
    settings = config.get("arxiv", {})
    page_size = int(settings.get("page_size", 1000))
    if not 1 <= page_size <= 2000:
        raise ValueError("config.arxiv.page_size must be between 1 and 2000")
    papers: List[Dict[str, Any]] = []
    source_urls: List[str] = []
    total = 0
    start = 0
    try:
        while start == 0 or start < total:
            url = arxiv_daily_url(config, date, start)
            source_urls.append(url)
            payload = request(url)
            page = parse_feed(payload)
            total = feed_total(payload)
            papers.extend(page)
            if not page or len(papers) >= total:
                break
            start += page_size
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, ET.ParseError) as exc:
        if not settings.get("rss_fallback", True):
            raise
        print(
            f"[warn] arXiv Atom API unavailable ({type(exc).__name__}); using official RSS fallback.",
            file=sys.stderr,
        )
        return fetch_arxiv_rss(config, date)
    unique = {paper["id"]: paper for paper in papers}
    papers = sorted(unique.values(), key=lambda item: (item.get("published", ""), item["id"]), reverse=True)
    for rank, paper in enumerate(papers, 1):
        paper["rank"] = rank
        paper["metadata_source"] = "arxiv-api"
    if total != len(papers):
        raise RuntimeError(f"arXiv API count mismatch: reported={total}, unique={len(papers)}")
    return {
        "version": 2,
        "metadata_source": "arxiv-api",
        "source_url": source_urls[0],
        "source_urls": source_urls,
        "requested_date": date.isoformat(),
        "query_window_utc": [f"{date.isoformat()}T00:00:00Z", f"{date.isoformat()}T23:59:59Z"],
        "arxiv_publication_date_utc": sorted(
            {str(item.get("published", ""))[:10] for item in papers if item.get("published")}
        ),
        "categories": settings.get("categories", ["cs.CL", "cs.LG", "cs.CV", "cs.AI"]),
        "fetched_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "total_reported": total,
        "candidate_count": len(papers),
        "papers": papers,
    }


def topics(config: Dict[str, Any]) -> Iterable[Dict[str, Any]]:
    return (item for item in config["topics"] if item.get("enabled", True))


def normalize_topic(value: str) -> str:
    value = value.strip().strip("/").casefold()
    for prefix in ("02_indexes/topics/", "topics/"):
        if value.startswith(prefix):
            value = value[len(prefix) :]
    return value


def resolve_topic(config: Dict[str, Any], value: str) -> Dict[str, Any]:
    wanted = normalize_topic(value)
    for topic in config["topics"]:
        choices = [topic["id"], topic["label"]] + topic.get("aliases", [])
        if wanted in {normalize_topic(str(choice)) for choice in choices}:
            return topic
    raise ValueError(f"Unknown topic: {value}")


def score(paper: Dict[str, Any], topic: Dict[str, Any]) -> Tuple[int, List[str]]:
    title = paper["title"].casefold()
    abstract = paper["abstract"].casefold()
    combined = f"{title} {abstract}"
    if any(item.casefold() in combined for item in topic.get("exclude_keywords", []) if item):
        return -1, []
    total = 0
    matches = []
    for keyword in topic.get("keywords", []):
        term = keyword.casefold()
        hit = False
        if term in title:
            total += 5
            hit = True
        if term in abstract:
            total += 2
            hit = True
        if hit:
            matches.append(keyword)
    for keyword in topic.get("priority_terms", []):
        term = keyword.casefold()
        if term in title:
            total += 3
        elif term in abstract:
            total += 1
    for rule in topic.get("cooccurrence_rules", []):
        terms = [str(item).casefold() for item in rule.get("all", []) if str(item).strip()]
        matched_rule = bool(terms) and all(term in combined for term in terms)
        blocked_terms = [str(item).casefold() for item in rule.get("none", []) if str(item).strip()]
        if matched_rule and any(term in combined for term in blocked_terms):
            matched_rule = False
        max_distance = rule.get("max_distance")
        if matched_rule and max_distance is not None:
            positions = [
                [match.start() for match in re.finditer(re.escape(term), combined)]
                for term in terms
            ]
            matched_rule = any(
                max(group) - min(group) <= int(max_distance)
                for group in itertools.product(*positions)
            )
        if matched_rule:
            total += int(rule.get("score", 5))
            matches.append(str(rule.get("label") or " + ".join(rule.get("all", []))))
    if set(paper.get("categories", [])) & set(topic.get("categories", [])):
        total += 1
    return total, sorted(set(matches), key=str.casefold)


def inbox_root(config: Dict[str, Any]) -> Path:
    return VAULT / config.get("inbox_root", "01_Inbox")


def stage_number(status: Any) -> int:
    return STAGE_NUMBER.get(str(status or ""), 0)


def dimension_ids(config: Dict[str, Any]) -> List[str]:
    return [str(item["id"]) for item in config.get("index_dimensions", [])]


def meta_files(config: Dict[str, Any]) -> Iterable[Path]:
    return inbox_root(config).glob("*/*/source/metadata.json")


def metadata_path(package: Path) -> Path:
    return package / METADATA_REL


def package_from_metadata(path: Path) -> Path:
    return path.parent.parent


def compact_metadata(meta: Dict[str, Any]) -> Dict[str, Any]:
    """Keep the single per-paper JSON useful for learning and workflow state."""
    selection = meta.get("selection")
    if not isinstance(selection, dict):
        selection = {}
    if "relevance_score" not in selection and meta.get("relevance_score") is not None:
        selection["relevance_score"] = meta.get("relevance_score")
    if "matched_keywords" not in selection and meta.get("matched_keywords"):
        selection["matched_keywords"] = meta.get("matched_keywords")
    # Once Stage 3 has normalized organization names, prefer those over noisy
    # candidates parsed from arbitrary LaTeX author blocks.
    affiliations = meta.get("dimensions", {}).get("organizations", [])
    if not affiliations:
        affiliations = meta.get("affiliations") or meta.get("reported_affiliations")
    result = {
        "version": 3,
        "status": meta.get("status", "acquired"),
        "pipeline_stage": meta.get("pipeline_stage", stage_number(meta.get("status"))),
        "title": meta.get("title", ""),
        "authors": meta.get("authors", []),
        "affiliations": affiliations or [],
        "year": meta.get("year"),
        "venue": meta.get("venue", "arXiv"),
        "arxiv_id": meta.get("arxiv_id", ""),
        "arxiv_version": meta.get("arxiv_version") or meta.get("paper_version") or "",
        "url": meta.get("url", ""),
        "pdf_url": meta.get("pdf_url", ""),
        "abstract": meta.get("abstract", ""),
        "published": meta.get("published", ""),
        "updated_source": meta.get("updated_source", ""),
        "categories": meta.get("categories", []),
        "primary_category": meta.get("primary_category") or next(iter(meta.get("categories", [])), ""),
        "comment": meta.get("comment", ""),
        "journal_ref": meta.get("journal_ref", ""),
        "doi": meta.get("doi", ""),
        "topic_id": meta.get("topic_id", ""),
        "topic_label": meta.get("topic_label", ""),
        "collection": meta.get("collection", ""),
        "placement": meta.get("placement", {}),
        "artifact_mode": meta.get("artifact_mode", "markdown_poster"),
        "dimensions": meta.get("dimensions", {}),
        "index_summary": meta.get("index_summary", ""),
        "selection": selection,
        "discovery_source": meta.get("discovery_source", ""),
        "arxiv_query_date": meta.get("arxiv_query_date", ""),
        "arxiv_query_rank": meta.get("arxiv_query_rank"),
        "arxiv_discovery_url": meta.get("arxiv_discovery_url", ""),
        "daily_digest_date": meta.get("daily_digest_date", ""),
        "daily_digest_lane": meta.get("daily_digest_lane", ""),
        "daily_digest_reason": meta.get("daily_digest_reason", ""),
        "daily_digest_content_sha256": meta.get("daily_digest_content_sha256", ""),
        # Legacy discovery provenance remains readable for packages acquired
        # before the official arXiv API migration.
        "papers_cool_feed_date": meta.get("papers_cool_feed_date", ""),
        "papers_cool_rank": meta.get("papers_cool_rank"),
        "original_pdf_path": meta.get("original_pdf_path", ""),
        "latex": meta.get("latex", {}),
        "acquisition": meta.get("acquisition", {}),
        "inbox_date": meta.get("inbox_date", ""),
        "stage_dates": meta.get("stage_dates", {}),
        "created": meta.get("created", ""),
        "updated": meta.get("updated", ""),
        "note_file": meta.get("note_file", ""),
        "poster_file": meta.get("poster_file", ""),
        "integrations": meta.get("integrations", {}),
    }
    optional = ("code_url", "code_commit_reviewed", "code_reviewed_on")
    for key in optional:
        if meta.get(key):
            result[key] = meta[key]
    return result


def known(config: Dict[str, Any]) -> Dict[str, Path]:
    result = {}
    for path in meta_files(config):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            pid = arxiv_id(str(data.get("arxiv_id") or data.get("arxiv") or ""))
        except (OSError, ValueError):
            continue
        result.setdefault(pid, package_from_metadata(path))
    return result


def choose_topic(config: Dict[str, Any], paper: Dict[str, Any]) -> Dict[str, Any]:
    ranked = sorted(((score(paper, topic)[0], topic) for topic in topics(config)), key=lambda x: (-x[0], x[1]["id"]))
    if not ranked or ranked[0][0] <= 0:
        raise ValueError("No topic matches; pass --topic explicitly")
    return ranked[0][1]


def collection_for_topic(config: Dict[str, Any], topic: Dict[str, Any]) -> str:
    collection = str(topic.get("collection", "")).strip()
    if collection:
        return collection
    return str(config.get("default_collection", "99_other"))


def build_arxiv_queue(config: Dict[str, Any], snapshot: Dict[str, Any]) -> Dict[str, Any]:
    threshold = int(config.get("minimum_relevance_score", 7))
    maximum = int(config.get("daily_max_papers", 3))
    existing = known(config)
    candidates = []
    skipped_existing = []
    enabled_topics = list(topics(config))
    for paper in snapshot["papers"]:
        existing_package = existing.get(paper["id"])
        if existing_package:
            skipped_existing.append(paper["id"])
        evaluations = []
        for topic in enabled_topics:
            points, matches = score(paper, topic)
            if points > 0:
                evaluations.append(
                    {
                        "topic_id": topic["id"],
                        "topic_label": topic["label"],
                        "score": points,
                        "matched_keywords": matches,
                    }
                )
        if not evaluations:
            continue
        evaluations.sort(key=lambda item: (-item["score"], item["topic_id"]))
        best = evaluations[0]
        if best["score"] < threshold:
            continue
        item = dict(paper)
        item.update(
            {
                "suggested_topic": best["topic_id"],
                "suggested_topic_label": best["topic_label"],
                "relevance_score": best["score"],
                "matched_keywords": best["matched_keywords"],
                "topic_evaluations": evaluations,
                "already_in_vault": existing_package is not None,
                "existing_package": str(existing_package.relative_to(VAULT)) if existing_package else "",
            }
        )
        candidates.append(item)
    candidates.sort(
        key=lambda item: (-item["relevance_score"], -parse_time(item["published"]).timestamp(), item["id"])
    )
    shortlist = candidates[:maximum]
    shortlist_ids = {item["id"] for item in shortlist}
    for item in candidates:
        item["shortlisted"] = item["id"] in shortlist_ids
    return {
        "version": 2,
        "pipeline": "official-arxiv-metadata -> topic filter -> arXiv full-text acquisition",
        "initial_source": snapshot["metadata_source"],
        "initial_source_url": snapshot["source_url"],
        "target_date": snapshot.get("digest_date", snapshot["requested_date"]),
        "arxiv_query_date": snapshot["requested_date"],
        "query_window_utc": snapshot["query_window_utc"],
        "arxiv_publication_date_utc": snapshot["arxiv_publication_date_utc"],
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "categories": snapshot["categories"],
        "topic_ids": [item["id"] for item in enabled_topics],
        "minimum_relevance_score": threshold,
        "daily_max_papers": maximum,
        "raw_candidate_count": snapshot["candidate_count"],
        "topic_match_count": len(candidates),
        "shortlist_count": len(shortlist),
        "existing_package_ids_skipped": sorted(skipped_existing),
        "shortlist_ids": [item["id"] for item in shortlist],
        "candidates": candidates,
    }


def write_discovery_state(snapshot: Dict[str, Any], queue: Dict[str, Any]) -> Tuple[Path, Path]:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    date = str(queue["target_date"])
    raw_target = STATE_DIR / f"{date}-arxiv.json"
    queue_target = STATE_DIR / f"{date}.json"
    for target, data in ((raw_target, snapshot), (queue_target, queue)):
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(target)
    return raw_target, queue_target


def cmd_discover(args: argparse.Namespace) -> int:
    config = load_config()
    date = dt.date.fromisoformat(args.date) if args.date else dt.date.today()
    query_date = arxiv_query_date_for_digest(date, config.get("arxiv", {}))
    snapshot = fetch_arxiv_daily(config, query_date)
    snapshot["digest_date"] = date.isoformat()
    queue = build_arxiv_queue(config, snapshot)
    print(
        f"arXiv API: {queue['raw_candidate_count']} raw; "
        f"{queue['topic_match_count']} topic matches; {queue['shortlist_count']} shortlisted"
    )
    for item in queue["candidates"]:
        marker = "*" if item["shortlisted"] else " "
        title = item["title"][:76] + ("…" if len(item["title"]) > 76 else "")
        print(
            f" {marker} {item['relevance_score']:>2}  {item['id']}  "
            f"{item['suggested_topic']:<20} {title}"
        )
    if args.write:
        raw_target, queue_target = write_discovery_state(snapshot, queue)
        print(f"Raw snapshot: {raw_target.relative_to(VAULT)}")
        print(f"Filtered queue: {queue_target.relative_to(VAULT)}")
    return 0


def slugify(value: str) -> str:
    value = re.sub(r"[^0-9A-Za-z_-]+", "_", clean_text(value).strip(" .:-_"))
    return re.sub(r"_+", "_", value).strip("_")[:64] or "Paper"


def suggest_slug(title: str) -> str:
    prefix = clean_text(title).split(":", 1)[0].strip()
    if 2 <= len(prefix) <= 36 and re.search(r"[A-Za-z]", prefix):
        return slugify(prefix)
    stop = {"a", "an", "the", "of", "for", "to", "with", "and", "via", "on", "in"}
    words = [word for word in re.findall(r"[A-Za-z0-9]+", title) if word.casefold() not in stop]
    return slugify("_".join(words[:6]))


def tex_affiliation_candidates(tex_root: Path) -> List[str]:
    candidates = set()
    organization_words = re.compile(
        r"\b(University|Universit[yé]|Institute|Institution|College|Laboratory|Lab\b|Research|Technology|Academy)\b",
        re.IGNORECASE,
    )
    macro_pattern = re.compile(
        r"\\(?:institution|institute|affiliation|affil)(?:\[[^\]]*\])?\s*\{([^{}]+)\}",
        re.IGNORECASE,
    )
    for path in sorted(tex_root.rglob("*.tex")):
        text = path.read_text(encoding="utf-8", errors="replace")
        preamble = text.split("\\begin{abstract}", 1)[0][:20000]
        preamble = "\n".join(line.split("%", 1)[0] for line in preamble.splitlines())
        for raw in macro_pattern.findall(preamble):
            value = clean_text(raw.replace("\\&", "&").replace("\\\\", " "))
            if organization_words.search(value) and 3 < len(value) < 240:
                candidates.add(value.strip(" ,;"))
        for line in preamble.splitlines():
            if not organization_words.search(line) or len(line) > 240:
                continue
            if re.search(r"\\(?:institution|institute|affiliation|affil)\b", line, re.IGNORECASE):
                continue
            value = clean_text(line.replace("\\&", "&").replace("\\\\", " "))
            value = re.sub(r"^(author|affiliation|institution|institute)\s*", "", value, flags=re.IGNORECASE)
            if organization_words.search(value) and 3 < len(value) < 240:
                candidates.add(value.strip(" {},;"))
    return sorted(candidates, key=str.casefold)


def install_arxiv_source(payload: bytes, latex_root: Path, pid: str) -> Dict[str, Any]:
    latex_root.mkdir(parents=True, exist_ok=False)
    status = "unknown"
    try:
        with tarfile.open(fileobj=io.BytesIO(payload), mode="r:*") as archive:
            members = archive.getmembers()
            regular_files = [member for member in members if member.isfile()]
            if len(regular_files) > MAX_SOURCE_FILES:
                raise ValueError(f"arXiv source for {pid} has too many files: {len(regular_files)}")
            total_size = sum(member.size for member in regular_files)
            if total_size > MAX_SOURCE_TOTAL_BYTES:
                raise ValueError(
                    f"arXiv source for {pid} is too large when extracted: {total_size} bytes"
                )
            seen = set()
            for member in members:
                name = member.name.replace("\\", "/")
                parts = [part for part in name.split("/") if part not in ("", ".")]
                if not parts:
                    continue
                if name.startswith("/") or ".." in parts:
                    raise ValueError(f"Unsafe path in arXiv source for {pid}: {member.name}")
                if member.issym() or member.islnk() or member.isdev():
                    raise ValueError(f"Unsafe link/device in arXiv source for {pid}: {member.name}")
                normalized = "/".join(parts)
                if normalized in seen:
                    raise ValueError(f"Duplicate path in arXiv source for {pid}: {member.name}")
                seen.add(normalized)
                target = latex_root.joinpath(*parts)
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                elif member.isfile():
                    if member.size > MAX_SOURCE_MEMBER_BYTES:
                        raise ValueError(
                            f"Oversized file in arXiv source for {pid}: {member.name} ({member.size} bytes)"
                        )
                    target.parent.mkdir(parents=True, exist_ok=True)
                    handle = archive.extractfile(member)
                    if handle is not None:
                        with handle, target.open("wb") as output:
                            shutil.copyfileobj(handle, output)
            status = "extracted"
    except tarfile.ReadError:
        if b"\\documentclass" in payload[:65536] or b"\\begin{document}" in payload[:65536]:
            (latex_root / "main.tex").write_bytes(payload)
            status = "single_tex"
        elif payload.startswith(b"%PDF-"):
            status = "pdf_only_submission"
    files = [path for path in latex_root.rglob("*") if path.is_file()]
    tex_files = [path for path in files if path.suffix.casefold() in (".tex", ".ltx")]
    affiliations = tex_affiliation_candidates(latex_root)
    if status == "extracted" and not tex_files:
        status = "archive_without_tex"
    return {
        "status": status,
        "file_count": len(files),
        "tex_file_count": len(tex_files),
        "affiliations": affiliations,
    }


def payload_record(payload: bytes, source_url: str, local_path: Optional[Path] = None) -> Dict[str, Any]:
    """Return stable provenance without creating a second manifest file."""
    result: Dict[str, Any] = {
        "source_url": source_url,
        "bytes": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
    }
    if local_path is not None:
        result["original_path"] = str(local_path)
    return result


def directory_sha256(root: Path) -> str:
    """Hash relative paths and contents so an extracted source tree is auditable."""
    digest = hashlib.sha256()
    for path in sorted((item for item in root.rglob("*") if item.is_file()), key=lambda p: p.as_posix()):
        relative = path.relative_to(root).as_posix().encode("utf-8")
        digest.update(len(relative).to_bytes(8, "big"))
        digest.update(relative)
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    return digest.hexdigest()


def render_note(meta: Dict[str, Any]) -> str:
    text = NOTE_TEMPLATE.read_text(encoding="utf-8")
    values = {
        "{{title}}": meta["title"],
        "{{title_yaml}}": json.dumps(meta["title"], ensure_ascii=False),
        "{{authors_yaml}}": json.dumps(meta["authors"], ensure_ascii=False),
        "{{year}}": str(meta["year"]),
        "{{venue}}": meta["venue"],
        "{{arxiv}}": meta["arxiv_id"],
        "{{url}}": meta["url"],
        "{{pdf_url}}": meta["pdf_url"],
        "{{topic}}": meta["topic_label"],
        "{{collection}}": meta["collection"],
        "{{inbox_date}}": meta["inbox_date"],
        "{{organizations_yaml}}": json.dumps(meta.get("dimensions", {}).get("organizations", []), ensure_ascii=False),
        "{{topics_yaml}}": json.dumps(meta.get("dimensions", {}).get("topics", []), ensure_ascii=False),
        "{{benchmarks_yaml}}": json.dumps(meta.get("dimensions", {}).get("benchmarks", []), ensure_ascii=False),
        "{{methods_yaml}}": json.dumps(meta.get("dimensions", {}).get("methods", []), ensure_ascii=False),
        "{{tasks_yaml}}": json.dumps(meta.get("dimensions", {}).get("tasks", []), ensure_ascii=False),
        "{{created}}": meta["created"],
        "{{updated}}": meta["updated"],
        "{{poster_file}}": meta["poster_file"],
        "{{integration_links}}": markdown_integration_links(meta),
    }
    for key, value in values.items():
        text = text.replace(key, value)
    return text


def render_poster(meta: Dict[str, Any]) -> str:
    text = POSTER_TEMPLATE.read_text(encoding="utf-8")
    values = {
        "{{TITLE}}": html.escape(meta["title"]),
        "{{ARXIV_ID}}": html.escape(meta["arxiv_id"]),
        "{{AUTHORS}}": html.escape(", ".join(meta["authors"])),
        "{{YEAR}}": str(meta["year"]),
        "{{TOPIC}}": html.escape(meta["topic_label"]),
        "{{NOTE_FILE}}": html.escape(meta["note_file"], quote=True),
        "{{PAPER_URL}}": html.escape(meta["url"], quote=True),
        "{{INTEGRATION_LINKS}}": poster_integration_links(meta),
    }
    for key, value in values.items():
        text = text.replace(key, value)
    return text


INTEGRATION_START = "<!-- PAPERFLOW_INTEGRATIONS:START -->"
INTEGRATION_END = "<!-- PAPERFLOW_INTEGRATIONS:END -->"


def integration_urls(meta: Dict[str, Any]) -> List[Tuple[str, str]]:
    integrations = meta.get("integrations", {})
    result: List[Tuple[str, str]] = []
    zotero = integrations.get("zotero", {}) if isinstance(integrations, dict) else {}
    feishu = integrations.get("feishu", {}) if isinstance(integrations, dict) else {}
    if isinstance(zotero, dict) and str(zotero.get("url", "")).strip():
        result.append(("Zotero", str(zotero["url"]).strip()))
    if isinstance(feishu, dict) and str(feishu.get("url", "")).strip():
        result.append(("飞书学习笔记", str(feishu["url"]).strip()))
    return result


def markdown_integration_links(meta: Dict[str, Any]) -> str:
    links = " · ".join(f"[{label}]({url})" for label, url in integration_urls(meta))
    return f"{INTEGRATION_START}\n{links}\n{INTEGRATION_END}"


def poster_integration_links(meta: Dict[str, Any]) -> str:
    pid = arxiv_id(str(meta.get("arxiv_id", "")))
    integrations = meta.get("integrations", {})
    feishu = integrations.get("feishu", {}) if isinstance(integrations, dict) else {}
    links: List[Tuple[str, str]] = []
    if isinstance(feishu, dict) and str(feishu.get("url", "")).strip():
        links.append(("飞书笔记", str(feishu["url"]).strip()))
    links.extend(
        [
            ("中文版 PDF", f"https://hjfy.top/arxiv/{pid}"),
            ("arXiv", f"https://arxiv.org/abs/{pid}"),
        ]
    )
    links = " · ".join(
        f'<a href="{html.escape(url, quote=True)}">{html.escape(label)}</a>'
        for label, url in links
        if url
    )
    return f"{INTEGRATION_START}{links}{INTEGRATION_END}"


def replace_integration_block(text: str, block: str, *, html_document: bool) -> str:
    if html_document:
        nav_pattern = re.compile(
            r'(?is)<(?:nav|div)\b[^>]*class=["\'][^"\']*\blinks\b[^"\']*["\'][^>]*>.*?</(?:nav|div)>'
        )
        if nav_pattern.search(text):
            return nav_pattern.sub(f'<nav class="links">{block}</nav>', text, count=1)
    pattern = re.compile(
        re.escape(INTEGRATION_START) + r".*?" + re.escape(INTEGRATION_END),
        re.DOTALL,
    )
    if pattern.search(text):
        return pattern.sub(block, text, count=1)
    if html_document:
        marker = '<div class="links">'
        if marker in text:
            return text.replace(marker, marker + block + " · ", 1)
        return text
    lines = text.splitlines()
    heading = next((index for index, line in enumerate(lines) if line.startswith("# ")), None)
    if heading is None:
        return block + "\n" + text
    lines.insert(heading + 1, "\n" + block)
    return "\n".join(lines) + ("\n" if text.endswith("\n") else "")


def cmd_prepare(args: argparse.Namespace) -> int:
    config = load_config()
    pid = arxiv_id(args.paper)
    existing = known(config)
    if pid in existing:
        print(f"Existing: {existing[pid].relative_to(VAULT)}")
        return 0
    requested_collection = str(getattr(args, "collection", "") or "").strip()
    if requested_collection in (".", "..") or "/" in requested_collection or "\\" in requested_collection:
        raise ValueError(f"Unsafe collection name: {requested_collection}")
    paper = fetch_one(pid)
    if args.topic:
        topic = resolve_topic(config, args.topic)
    elif requested_collection:
        # A Zotero collection is already an explicit placement decision. Do not
        # reject a paper merely because its title does not match a configured
        # discovery topic.
        topic = {
            "id": "zotero-collection",
            "label": requested_collection,
            "collection": requested_collection,
        }
    else:
        topic = choose_topic(config, paper)
    slug = slugify(args.slug) if args.slug else suggest_slug(paper["title"])
    inbox_date = dt.date.fromisoformat(args.date) if args.date else dt.date.today()
    collection = requested_collection or collection_for_topic(config, topic)
    output = (inbox_root(config) / collection).resolve()
    package = (output / f"{pid}_{slug}").resolve()
    if output not in package.parents:
        raise ValueError("Unsafe output path")
    if package.exists():
        raise FileExistsError(f"Refusing to overwrite: {package}")

    original_pdf = None
    if getattr(args, "pdf", None):
        original_pdf = Path(args.pdf).expanduser().resolve()
        if not original_pdf.is_file():
            raise FileNotFoundError(f"Local PDF not found: {original_pdf}")
        if original_pdf.suffix.casefold() != ".pdf":
            raise ValueError(f"Expected a PDF file: {original_pdf}")
        with original_pdf.open("rb") as handle:
            pdf_payload = handle.read()
            if b"%PDF-" not in pdf_payload[:1024]:
                raise ValueError(f"Local file does not have a PDF header: {original_pdf}")
    else:
        print(f"Downloading PDF: {paper['pdf_url']}")
        pdf_payload = request(paper["pdf_url"])
        if not pdf_payload.startswith(b"%PDF"):
            raise ValueError("Downloaded file is not a PDF")
    print(f"Downloading TeX source: {ARXIV_SOURCE}/{pid}")
    tex_payload = request(f"{ARXIV_SOURCE}/{pid}")

    today = dt.date.today().isoformat()
    published = parse_time(paper["published"])
    points, matches = score(paper, topic)
    dimensions = {key: [] for key in dimension_ids(config)}
    dimensions.setdefault("topics", []).append(topic["label"])
    meta = {
        "version": 2,
        "status": "acquired",
        "pipeline_stage": 1,
        "title": paper["title"],
        "authors": paper["authors"],
        "author_details": paper.get("author_details", []),
        "reported_affiliations": paper.get("affiliations", []),
        "year": published.year,
        "venue": "arXiv",
        "arxiv_id": pid,
        "arxiv_version": f"v{paper['version']}" if paper.get("version") else "",
        "url": paper["url"],
        "pdf_url": paper["pdf_url"],
        "abstract": paper["abstract"],
        "published": paper["published"],
        "updated_source": paper["updated_source"],
        "categories": paper["categories"],
        "primary_category": paper.get("primary_category", ""),
        "comment": paper.get("comment", ""),
        "journal_ref": paper.get("journal_ref", ""),
        "doi": paper.get("doi", ""),
        "topic_id": topic["id"],
        "topic_label": topic["label"],
        "collection": collection,
        "placement": {
            "source": "zotero_collection" if requested_collection and getattr(args, "zotero_item_key", None) else "topic",
            "zotero_collection": requested_collection if requested_collection else "",
        },
        "artifact_mode": str(config.get("artifact_mode", "markdown_poster")),
        "dimensions": dimensions,
        "index_summary": "",
        "stage_dates": {"acquired": inbox_date.isoformat()},
        "inbox_date": inbox_date.isoformat(),
        "original_pdf_path": str(original_pdf) if original_pdf else "",
        "matched_keywords": matches,
        "relevance_score": points,
        "created": today,
        "updated": today,
        "note_file": "" if config.get("artifact_mode") == "poster_feishu" else f"{slug}.md",
        "poster_file": f"{slug}_poster.html",
        "integrations": {},
        "acquisition": {
            "metadata_source": "arxiv-api",
            "fetched_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "pdf": payload_record(pdf_payload, paper["pdf_url"], original_pdf),
            "tex_source": payload_record(tex_payload, f"{ARXIV_SOURCE}/{pid}"),
        },
    }
    zotero_item_key = getattr(args, "zotero_item_key", None)
    zotero_url_value = getattr(args, "zotero_url", None)
    zotero_web_url_value = getattr(args, "zotero_web_url", None)
    zotero_collections_json = getattr(args, "zotero_collections_json", None)
    if zotero_item_key or zotero_url_value or zotero_web_url_value or zotero_collections_json:
        collections = json.loads(zotero_collections_json) if zotero_collections_json else []
        if not isinstance(collections, list):
            raise ValueError("--zotero-collections-json must encode a list")
        meta["integrations"]["zotero"] = {
            "item_key": zotero_item_key or "",
            "url": zotero_url_value or "",
            "web_url": zotero_web_url_value or "",
            "collections": collections,
            "obsidian_collection": collection if requested_collection else "",
            "linked_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        }
    output.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".paperflow-{pid}-", dir=output))
    try:
        source_dir = staging / "source"
        source_dir.mkdir()
        pdf_target = source_dir / "paper.pdf"
        if original_pdf:
            shutil.copy2(original_pdf, pdf_target)
        else:
            pdf_target.write_bytes(pdf_payload)
        latex = install_arxiv_source(tex_payload, source_dir / "latex", pid)
        if int(latex.get("tex_file_count", 0)) == 0:
            latex["status"] = "no_tex"
        meta["acquisition"]["tex_source"]["extracted_tree_sha256"] = directory_sha256(
            source_dir / "latex"
        )
        meta["latex"] = {key: value for key, value in latex.items() if key != "affiliations"}
        if not meta["reported_affiliations"]:
            meta["reported_affiliations"] = latex.get("affiliations", [])
        if meta["note_file"]:
            note_path = staging / meta["note_file"]
            note_path.write_text(render_note(meta), encoding="utf-8")
        (staging / meta["poster_file"]).write_text(render_poster(meta), encoding="utf-8")
        metadata_path(staging).write_text(
            json.dumps(compact_metadata(meta), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        problems = source_issues(staging, compact_metadata(meta))
        if problems:
            raise RuntimeError("Stage 1 validation failed: " + "; ".join(problems))
        staging.rename(package)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    build_index(config)
    print(f"Acquired: {package.relative_to(VAULT)}")
    return 0


def attach_arxiv_discovery_record(
    package: Path, item: Dict[str, Any], snapshot: Dict[str, Any], queue: Dict[str, Any]
) -> None:
    meta_path = metadata_path(package)
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta.update(
        {
            "discovery_source": snapshot["metadata_source"],
            "arxiv_query_date": snapshot["requested_date"],
            "arxiv_query_rank": item["rank"],
            "arxiv_discovery_url": snapshot["source_url"],
            "selection": {
                "topic_id": item["suggested_topic"],
                "topic_label": item["suggested_topic_label"],
                "relevance_score": item["relevance_score"],
                "minimum_relevance_score": queue["minimum_relevance_score"],
                "matched_keywords": item["matched_keywords"],
                "topic_evaluations": item["topic_evaluations"],
            },
        }
    )
    meta_path.write_text(
        json.dumps(compact_metadata(meta), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def refresh_source_metadata(package: Path) -> List[str]:
    source_dir = package / "source"
    latex_root = source_dir / "latex"
    if not latex_root.is_dir():
        raise FileNotFoundError(f"No LaTeX directory: {latex_root}")
    affiliations = tex_affiliation_candidates(latex_root)
    files = [path for path in latex_root.rglob("*") if path.is_file()]
    tex_files = [path for path in files if path.suffix.casefold() in (".tex", ".ltx")]
    meta_path = metadata_path(package)
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["latex"] = {
        "status": "extracted" if tex_files else "no_tex",
        "file_count": len(files),
        "tex_file_count": len(tex_files),
    }
    normalized = meta.get("dimensions", {}).get("organizations", [])
    reported = set(normalized or meta.get("affiliations", meta.get("reported_affiliations", [])))
    if not normalized:
        reported.update(affiliations)
    meta["reported_affiliations"] = sorted(reported, key=str.casefold)
    meta_path.write_text(
        json.dumps(compact_metadata(meta), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return affiliations


def cmd_refresh_source_metadata(args: argparse.Namespace) -> int:
    config = load_config()
    package = locate(args.package, config)
    affiliations = refresh_source_metadata(package)
    print(f"Source metadata: {package.relative_to(VAULT)}; affiliations: {len(affiliations)}")
    return 0


def cmd_migrate_layout(_: argparse.Namespace) -> int:
    config = load_config()
    packages = sorted(
        path
        for collection_dir in inbox_root(config).iterdir()
        if collection_dir.is_dir()
        for path in collection_dir.iterdir()
        if path.is_dir()
    )
    migrated = 0
    for package in packages:
        legacy_meta = package / "meta.json"
        target_meta = metadata_path(package)
        source_meta = target_meta if target_meta.is_file() else legacy_meta
        if not source_meta.is_file():
            continue
        meta = json.loads(source_meta.read_text(encoding="utf-8"))
        source_dir = package / "source"
        source_dir.mkdir(exist_ok=True)
        legacy_tex = source_dir / "tex"
        latex_root = source_dir / "latex"
        if legacy_tex.is_dir() and not latex_root.exists():
            legacy_tex.rename(latex_root)
        has_tex = latex_root.is_dir() and any(
            path.suffix.casefold() in (".tex", ".ltx") for path in latex_root.rglob("*")
        )
        if not has_tex:
            if latex_root.exists():
                shutil.rmtree(latex_root)
            pid = arxiv_id(str(meta.get("arxiv_id", "")))
            print(f"Downloading missing LaTeX: {pid}")
            payload = request(f"{ARXIV_SOURCE}/{pid}")
            latex = install_arxiv_source(payload, latex_root, pid)
        else:
            files = [path for path in latex_root.rglob("*") if path.is_file()]
            tex_files = [path for path in files if path.suffix.casefold() in (".tex", ".ltx")]
            latex = {
                "status": "extracted",
                "file_count": len(files),
                "tex_file_count": len(tex_files),
                "affiliations": tex_affiliation_candidates(latex_root),
            }
        meta["latex"] = {key: value for key, value in latex.items() if key != "affiliations"}
        normalized = meta.get("dimensions", {}).get("organizations", [])
        reported = set(normalized or meta.get("affiliations", meta.get("reported_affiliations", [])))
        if not normalized:
            reported.update(latex.get("affiliations", []))
        meta["reported_affiliations"] = sorted(reported, key=str.casefold)
        compact = compact_metadata(meta)
        temp_meta = target_meta.with_suffix(".json.tmp")
        temp_meta.write_text(json.dumps(compact, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temp_meta.replace(target_meta)
        allowed = {"latex", "metadata.json", "paper.pdf"}
        for path in list(source_dir.iterdir()):
            if path.name in allowed:
                continue
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
        if legacy_meta.is_file():
            legacy_meta.unlink()
        migrated += 1
        print(f"Simplified: {package.relative_to(VAULT)}")
    build_index(config)
    print(f"Layout migration: {migrated} package(s)")
    return 0


def cmd_acquire_daily(args: argparse.Namespace) -> int:
    config = load_config()
    requested_date = dt.date.fromisoformat(args.date) if args.date else dt.date.today()
    query_date = arxiv_query_date_for_digest(requested_date, config.get("arxiv", {}))
    snapshot = fetch_arxiv_daily(config, query_date)
    snapshot["digest_date"] = requested_date.isoformat()
    queue = build_arxiv_queue(config, snapshot)
    raw_target, queue_target = write_discovery_state(snapshot, queue)
    report_target = STATE_DIR / f"{snapshot['digest_date']}-stage1.json"
    if report_target.is_file() and not args.force:
        previous = json.loads(report_target.read_text(encoding="utf-8"))
        if previous.get("status") == "complete":
            print(f"Stage 1 already complete: {report_target.relative_to(VAULT)} (use --force to rerun)")
            return 0
    maximum = int(args.limit) if args.limit is not None else int(queue["daily_max_papers"])
    selected = queue["candidates"][:maximum]
    outcomes = []
    failures = 0
    acquired = 0
    already_present = 0
    for item in selected:
        try:
            existing_package = known(config).get(item["id"])
            if existing_package:
                attach_arxiv_discovery_record(existing_package, item, snapshot, queue)
                already_present += 1
                outcomes.append(
                    {
                        "arxiv_id": item["id"],
                        "status": "already_acquired",
                        "package": str(existing_package.relative_to(VAULT)),
                        "topic": item["suggested_topic"],
                        "relevance_score": item["relevance_score"],
                    }
                )
                continue
            prepare_args = argparse.Namespace(
                paper=item["id"],
                topic=item["suggested_topic"],
                slug=None,
                date=snapshot["digest_date"],
                pdf=None,
            )
            result = cmd_prepare(prepare_args)
            if result:
                raise RuntimeError(f"prepare returned {result}")
            package = known(config)[item["id"]]
            attach_arxiv_discovery_record(package, item, snapshot, queue)
            acquired += 1
            outcomes.append(
                {
                    "arxiv_id": item["id"],
                    "status": "acquired",
                    "package": str(package.relative_to(VAULT)),
                    "topic": item["suggested_topic"],
                    "relevance_score": item["relevance_score"],
                }
            )
        except Exception as exc:
            failures += 1
            outcomes.append({"arxiv_id": item["id"], "status": "failed", "error": str(exc)})
            print(f"[warn] Failed to acquire {item['id']}: {exc}", file=sys.stderr)
    report = {
        "version": 1,
        "stage": 1,
        "status": "complete" if not failures else "partial",
        "digest_date": snapshot["digest_date"],
        "query_date": snapshot["requested_date"],
        "query_window_utc": snapshot["query_window_utc"],
        "raw_snapshot": str(raw_target.relative_to(VAULT)),
        "filtered_queue": str(queue_target.relative_to(VAULT)),
        "requested_count": len(selected),
        "acquired_count": acquired,
        "already_present_count": already_present,
        "failed_count": failures,
        "outcomes": outcomes,
    }
    report_target.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    build_index(config)
    print(
        f"Stage 1: {acquired} acquired, {already_present} already present, {failures} failed; "
        f"report: {report_target.relative_to(VAULT)}"
    )
    return 1 if failures else 0


def locate(value: str, config: Dict[str, Any]) -> Path:
    path = (VAULT / value).resolve()
    if path.is_dir() and (metadata_path(path).is_file() or (path / "meta.json").is_file()):
        return path
    pid = arxiv_id(value)
    existing = known(config)
    if pid not in existing:
        raise FileNotFoundError(f"No package for {pid}")
    return existing[pid]


def source_issues(package: Path, meta: Dict[str, Any]) -> List[str]:
    source_dir = package / "source"
    result = []
    if not source_dir.is_dir():
        return ["missing source directory"]
    pdf_path = source_dir / "paper.pdf"
    if not pdf_path.is_file():
        result.append("missing source/paper.pdf")
    else:
        try:
            with pdf_path.open("rb") as handle:
                header = handle.read(1024)
            if b"%PDF-" not in header:
                result.append("source/paper.pdf does not have a PDF header")
        except OSError as exc:
            result.append(f"cannot read source/paper.pdf: {exc}")
    if not (source_dir / "metadata.json").is_file():
        result.append("missing source/metadata.json")
    latex_root = source_dir / "latex"
    if not latex_root.is_dir():
        result.append("missing source/latex directory")
    elif not any(path.suffix.casefold() in (".tex", ".ltx") for path in latex_root.rglob("*")):
        # Some arXiv records expose a PDF but no usable e-print source. Keep
        # the package reproducible as PDF-only and let Codex use PDF text/OCR.
        # The metadata latex.status= no_tex makes this limitation explicit.
        if str(meta.get("latex", {}).get("status", "")) != "no_tex":
            result.append("source/latex contains no TeX files")
    allowed = {"latex", "metadata.json", "paper.pdf", "poster-assets"}
    unexpected = sorted(path.name for path in source_dir.iterdir() if path.name not in allowed)
    if unexpected:
        result.append(f"unexpected source items: {', '.join(unexpected)}")
    return result


def acquisition_issues(package: Path, meta: Dict[str, Any]) -> List[str]:
    """Validate reproducibility records when a package contains them."""
    result = source_issues(package, meta)
    acquisition = meta.get("acquisition")
    if not isinstance(acquisition, dict) or not acquisition:
        result.append("metadata.acquisition is missing (legacy package)")
        return result
    for key, path in (("pdf", package / "source/paper.pdf"), ("tex_source", None)):
        record = acquisition.get(key)
        if not isinstance(record, dict):
            result.append(f"metadata.acquisition.{key} is missing")
            continue
        if not re.fullmatch(r"[0-9a-f]{64}", str(record.get("sha256", ""))):
            result.append(f"metadata.acquisition.{key}.sha256 is invalid")
        if not isinstance(record.get("bytes"), int) or record["bytes"] <= 0:
            result.append(f"metadata.acquisition.{key}.bytes is invalid")
        if not record.get("source_url"):
            result.append(f"metadata.acquisition.{key}.source_url is missing")
        if path is not None and path.is_file():
            payload = path.read_bytes()
            if len(payload) != record.get("bytes"):
                result.append(f"{path.relative_to(package)} size differs from acquisition record")
            if hashlib.sha256(payload).hexdigest() != record.get("sha256"):
                result.append(f"{path.relative_to(package)} checksum differs from acquisition record")
    tex_record = acquisition.get("tex_source", {})
    expected_tree = tex_record.get("extracted_tree_sha256") if isinstance(tex_record, dict) else ""
    if not re.fullmatch(r"[0-9a-f]{64}", str(expected_tree)):
        result.append("metadata.acquisition.tex_source.extracted_tree_sha256 is invalid")
    elif (package / "source/latex").is_dir() and directory_sha256(package / "source/latex") != expected_tree:
        result.append("source/latex tree checksum differs from acquisition record")
    if not meta.get("arxiv_version"):
        result.append("metadata.arxiv_version is missing")
    return result


def cmd_stage1_audit(args: argparse.Namespace) -> int:
    config = load_config()
    package = locate(args.package, config)
    meta = json.loads(metadata_path(package).read_text(encoding="utf-8"))
    problems = acquisition_issues(package, meta)
    if problems:
        print(f"Stage 1 audit failed: {package.relative_to(VAULT)}")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    print(f"Stage 1 audit passed: {package.relative_to(VAULT)}")
    return 0


def markdown_section(text: str, heading: str) -> str:
    match = re.search(
        rf"(?ms)^##\s+{re.escape(heading)}\s*$\n(.*?)(?=^##\s+|\Z)", text
    )
    return match.group(1) if match else ""


def markdown_subsection(text: str, heading: str) -> str:
    match = re.search(
        rf"(?ms)^###\s+{re.escape(heading)}\s*$\n(.*?)(?=^##{{1,3}}\s+|\Z)", text
    )
    return match.group(1) if match else ""


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def tex_stage2_inventory(latex_root: Path) -> Dict[str, Any]:
    tex_files = sorted(
        path for path in latex_root.rglob("*") if path.is_file() and path.suffix.casefold() in (".tex", ".ltx")
    )
    candidates = []
    sections = []
    labels = []
    for path in tex_files:
        text = path.read_text(encoding="utf-8", errors="replace")
        score = 4 * len(re.findall(r"\\documentclass\b", text)) + 2 * len(re.findall(r"\\begin\{document\}", text))
        score += min(len(text) // 10_000, 5)
        candidates.append((score, len(text), path))
        relative = path.relative_to(latex_root).as_posix()
        for match in re.finditer(r"\\(?:sub)*section\*?\{([^{}]{1,180})\}", text):
            sections.append({"file": relative, "title": clean_text(match.group(1))})
        for match in re.finditer(r"\\label\{([^{}]{1,160})\}", text):
            labels.append({"file": relative, "label": match.group(1).strip()})
    main = max(candidates, default=None)
    image_suffixes = {".png", ".jpg", ".jpeg", ".webp", ".svg", ".pdf", ".eps"}
    figures = []
    for path in sorted(latex_root.rglob("*")):
        if path.is_file() and path.suffix.casefold() in image_suffixes:
            figures.append({
                "path": path.relative_to(latex_root).as_posix(),
                "bytes": path.stat().st_size,
                "sha256": file_sha256(path),
            })
    return {
        "main_tex": main[2].relative_to(latex_root).as_posix() if main else None,
        "tex_files": [path.relative_to(latex_root).as_posix() for path in tex_files],
        "sections": sections,
        "labels": labels,
        "figures": figures,
    }


def cmd_stage2_context(args: argparse.Namespace) -> int:
    """Build deterministic close-reading context without adding files to a paper package."""
    config = load_config()
    package = locate(args.package, config)
    meta_file = metadata_path(package)
    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    source_problems = source_issues(package, meta)
    if source_problems:
        print(f"Cannot build Stage 2 context: {package.relative_to(VAULT)}", file=sys.stderr)
        for problem in source_problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    pdf_path = package / "source/paper.pdf"
    latex_root = package / "source/latex"
    inventory = tex_stage2_inventory(latex_root)
    latex_parts = []
    for relative in inventory["tex_files"]:
        tex_path = latex_root / relative
        latex_parts.append(f"\n% ===== FILE: {relative} =====\n")
        latex_parts.append(tex_path.read_text(encoding="utf-8", errors="replace"))
    latex_text = "".join(latex_parts)
    text = ""
    extraction = {"tool": None, "status": "unavailable", "chars": 0}
    pdftotext = shutil.which("pdftotext")
    if pdftotext:
        run = subprocess.run(
            [pdftotext, "-layout", str(pdf_path), "-"],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        text = run.stdout.decode("utf-8", errors="replace").replace("\x00", "")
        extraction = {
            "tool": "pdftotext -layout",
            "status": "ok" if run.returncode == 0 and text.strip() else "failed",
            "chars": len(text),
            "stderr": run.stderr.decode("utf-8", errors="replace").strip()[:1000],
        }
    pid = str(meta.get("arxiv_id") or meta.get("id") or arxiv_id(str(package)))
    output = STATE_DIR / "stage2" / f"{pid}.json"
    payload = {
        "schema_version": 1,
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "package": package.relative_to(VAULT).as_posix(),
        "paper": {
            "id": pid,
            "title": meta.get("title"),
            "url": meta.get("url"),
            "version": meta.get("version"),
        },
        "source_fingerprints": {
            "metadata_sha256": file_sha256(meta_file),
            "pdf_sha256": file_sha256(pdf_path),
        },
        "pdf_text_extraction": extraction,
        "latex_inventory": inventory,
        "latex_text": latex_text,
        "reading_protocol": {
            "required_passes": ["abstract+introduction", "method", "main experiments", "ablation", "limitations+conclusion"],
            "evidence_fields": ["claim_type", "claim", "location", "setup", "result", "supports", "does_not_support"],
            "claim_types": ["AUTHOR", "EVIDENCE", "INFERENCE"],
        },
        "pdf_text": text,
    }
    atomic_text(output, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    print(f"Stage 2 context: {output.relative_to(VAULT)}")
    print(
        f"  PDF text: {extraction['status']} ({extraction['chars']} chars); "
        f"TeX: {len(inventory['tex_files'])} ({len(latex_text)} chars); "
        f"figures: {len(inventory['figures'])}; labels: {len(inventory['labels'])}"
    )
    return 0


def cmd_poster_figure(args: argparse.Namespace) -> int:
    """Render one paper figure to a browser-safe PNG without mutating LaTeX source."""
    config = load_config()
    package = locate(args.package, config)
    meta = json.loads(metadata_path(package).read_text(encoding="utf-8"))
    latex_root = (package / "source/latex").resolve()
    source = (latex_root / args.figure).resolve()
    if latex_root != source and latex_root not in source.parents:
        raise ValueError(f"Figure is outside source/latex: {args.figure}")
    if not source.is_file():
        raise FileNotFoundError(f"Figure not found: {source}")
    pid = str(meta.get("arxiv_id") or arxiv_id(str(package)))
    target_dir = package / "source/poster-assets"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{source.stem}.png"
    suffix = source.suffix.casefold()
    if suffix == ".png":
        shutil.copy2(source, target)
    elif suffix == ".pdf":
        pdftoppm = shutil.which("pdftoppm")
        if pdftoppm:
            prefix = target.with_suffix("")
            run = subprocess.run(
                [pdftoppm, "-f", "1", "-singlefile", "-png", "-r", str(args.dpi), str(source), str(prefix)],
                check=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            if run.returncode != 0 or not target.is_file():
                raise RuntimeError(run.stderr.decode("utf-8", errors="replace").strip())
        else:
            sips = shutil.which("sips")
            if not sips:
                raise RuntimeError("Neither pdftoppm nor sips is available for PDF rendering")
            run = subprocess.run(
                [sips, "-s", "format", "png", str(source), "--out", str(target)],
                check=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            if run.returncode != 0 or not target.is_file():
                raise RuntimeError(run.stderr.decode("utf-8", errors="replace").strip())
    else:
        sips = shutil.which("sips")
        if not sips:
            raise RuntimeError(f"Cannot convert {suffix}; install a renderer or use PNG")
        run = subprocess.run(
            [sips, "-s", "format", "png", str(source), "--out", str(target)],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if run.returncode != 0 or not target.is_file():
            raise RuntimeError(run.stderr.decode("utf-8", errors="replace").strip())
    print(f"Poster figure: {target.relative_to(VAULT)} ({target.stat().st_size} bytes)")
    return 0


def cmd_inline_poster_assets(args: argparse.Namespace) -> int:
    """Embed every local Poster image as a data URI so folder moves cannot break it."""
    config = load_config()
    package = locate(args.package, config)
    meta = json.loads(metadata_path(package).read_text(encoding="utf-8"))
    poster_name = str(meta.get("poster_file", "")).strip()
    poster_path = package / poster_name
    if not poster_name or not poster_path.is_file():
        raise FileNotFoundError(f"Poster not found for {package.relative_to(VAULT)}")
    poster = poster_path.read_text(encoding="utf-8")
    mime_types = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".gif": "image/gif",
        ".svg": "image/svg+xml",
    }
    embedded = 0

    def replace(match: re.Match[str]) -> str:
        nonlocal embedded
        prefix, quote, src = match.group(1), match.group(2), match.group(3)
        if src.startswith("data:image/"):
            return match.group(0)
        if src.startswith(("http://", "https://")):
            raise ValueError(f"Refusing to inline a remote Poster image: {src}")
        decoded = urllib.parse.unquote(src.split("?", 1)[0].split("#", 1)[0])
        image_path = (poster_path.parent / decoded).resolve()
        if package != image_path and package not in image_path.parents:
            raise ValueError(f"Poster image is outside the paper package: {src}")
        if not image_path.is_file():
            raise FileNotFoundError(f"Poster image not found: {src}")
        mime = mime_types.get(image_path.suffix.casefold())
        if not mime:
            raise ValueError(f"Unsupported browser image format: {image_path.suffix}")
        payload = base64.b64encode(image_path.read_bytes()).decode("ascii")
        embedded += 1
        return f"{prefix}{quote}data:{mime};base64,{payload}{quote}"

    pattern = re.compile(r"(?is)(<img\b[^>]*?\bsrc\s*=\s*)([\"'])([^\"']+)\2")
    poster = pattern.sub(replace, poster)
    poster_path.write_text(poster, encoding="utf-8")
    print(f"Inlined Poster images: {embedded} in {poster_path.relative_to(VAULT)}")
    return 0


def artifact_mode(meta: Dict[str, Any]) -> str:
    return str(meta.get("artifact_mode", "markdown_poster"))


def learning_text(package: Path, meta: Dict[str, Any]) -> Tuple[str, str]:
    integrations = meta.get("integrations", {})
    feishu = integrations.get("feishu", {}) if isinstance(integrations, dict) else {}
    draft_name = str(feishu.get("draft_path", "")).strip() if isinstance(feishu, dict) else ""
    draft_path = (VAULT / draft_name).resolve() if draft_name else None
    if artifact_mode(meta) == "poster_feishu" and draft_path is not None and draft_path.is_file() and VAULT in draft_path.parents:
        return draft_path.read_text(encoding="utf-8", errors="replace"), "Feishu draft"
    note_name = str(meta.get("note_file", "")).strip()
    note_path = package / note_name if note_name else None
    if note_path is not None and note_path.is_file():
        return note_path.read_text(encoding="utf-8", errors="replace"), "Markdown"
    if draft_path is not None and draft_path.is_file() and VAULT in draft_path.parents:
        return draft_path.read_text(encoding="utf-8", errors="replace"), "Feishu draft"
    return "", "Feishu draft" if artifact_mode(meta) == "poster_feishu" else "Markdown"


def stage2_metrics(package: Path, meta: Dict[str, Any]) -> Dict[str, Any]:
    note, source_label = learning_text(package, meta)
    evidence = (
        markdown_section(note, "证据账本")
        or markdown_subsection(note, "证据账本")
        or markdown_section(note, "关键证据")
    )
    evidence_rows = 0
    for line in evidence.splitlines():
        stripped = line.strip()
        if not (stripped.startswith("|") and stripped.endswith("|")):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if cells and all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells):
            continue
        if any(
            cell.casefold() in ("证据", "主张", "claim", "信息类型", "原文定位", "实验设置")
            for cell in cells
        ):
            continue
        if any(cells):
            evidence_rows += 1
    location_pattern = re.compile(
        r"\b(?:Table|Fig(?:ure)?|Section|Appendix|Algorithm)\s*[A-Z0-9][A-Z0-9.\-]*"
        r"|(?:表|图)\s*[0-9]+|附录\s*[A-Z0-9][A-Z0-9.\-]*|第\s*[0-9]+\s*节",
        re.IGNORECASE,
    )
    locations = {match.group(0).casefold() for match in location_pattern.finditer(note)}
    numbered_sections = sum(
        1 for number in range(1, 9) if re.search(rf"(?m)^##\s+{number}\.\s+", note)
    )
    boundary_labels = sum(
        1 for label in ("论文原文", "相关文献", "合理推断", "不确定猜测") if label in note
    )
    return {
        "markdown_chars": len(note),
        "evidence_rows": evidence_rows,
        "source_locations": len(locations),
        "numbered_sections": numbered_sections,
        "boundary_labels": boundary_labels,
        "note_schema": int((re.search(r"(?m)^note_schema:\s*(\d+)\s*$", note) or [None, 1])[1]),
        "source_label": source_label,
    }


def formula_issues(text: str) -> List[str]:
    """Validate the Lark equation syntax used by Feishu learning drafts."""
    issues: List[str] = []
    opening = len(re.findall(r"<equation\b[^>]*>", text, re.IGNORECASE))
    closing = len(re.findall(r"</equation>", text, re.IGNORECASE))
    if opening != closing:
        issues.append("Feishu formulas have unmatched <equation> tags")
    bodies = re.findall(r"<equation\b[^>]*>(.*?)</equation>", text, re.IGNORECASE | re.DOTALL)
    for body in bodies:
        if not body.strip():
            issues.append("Feishu equation block is empty")
        if re.search(r"(?:\\\\\(|\\\\\)|\\\\\[|\\\\\]|\$\$)", body):
            issues.append("Feishu equation must not nest Markdown/LaTeX delimiters inside <equation>")
    outside = re.sub(r"<equation\b[^>]*>.*?</equation>", " ", text, flags=re.IGNORECASE | re.DOTALL)
    if re.search(r"(?:\\\\\(|\\\\\)|\\\\\[|\\\\\]|\$\$)", outside):
        issues.append("raw LaTeX delimiters found outside <equation> blocks")
    if re.search(r"(?<![\\w])\$(?:[^$\n]{1,160})\$", outside):
        issues.append("inline $...$ math found outside <equation>; use <equation>...</equation>")
    latex_commands = r"\\(?:mathrm|mathcal|mathbb|mathbf|frac|sum|int|theta|alpha|beta|gamma|cdot|leq|geq|mid|left|right)\b"
    if re.search(latex_commands, outside):
        issues.append("raw LaTeX commands found outside <equation> blocks")
    return sorted(set(issues))


def explanation_issues(package: Path, meta: Dict[str, Any]) -> List[str]:
    mode = artifact_mode(meta)
    poster_feishu = mode == "poster_feishu"
    note_name = str(meta.get("note_file", "")).strip()
    note_path = package / note_name if note_name else None
    result = []
    if not poster_feishu and (note_path is None or not note_path.is_file()):
        result.append("missing Markdown note")
    if not poster_feishu and note_path is not None and note_path.is_file():
        note = note_path.read_text(encoding="utf-8", errors="replace")
        metrics = stage2_metrics(package, meta)
        base_required = ["type: paper"]
        if metrics["note_schema"] >= 4:
            base_required.extend(["## 4. 核心 Intuition", "## 7. 实验如何回答问题", "### 证据账本"])
        elif metrics["note_schema"] >= 3:
            base_required.extend(["## 证据账本", "## 反证、局限与风险"])
        else:
            base_required.extend(["## 关键证据", "## 局限"])
        for required in base_required:
            if required not in note:
                result.append(f"note missing: {required}")
        if TODO in note or "待填写" in note or "待精读" in note:
            result.append("note contains unfinished placeholders")
        minimum_chars = 4000 if metrics["note_schema"] >= 4 else 2500
        if metrics["markdown_chars"] < minimum_chars:
            result.append(f"Markdown is too short for an evidence-based explanation (<{minimum_chars} chars)")
        if metrics["evidence_rows"] < 2:
            result.append("Markdown needs at least two evidence-ledger rows")
        if metrics["source_locations"] < 2:
            result.append("Markdown needs at least two concrete Table/Figure/Section/Appendix locations")
        if "[!paper]" not in note:
            result.append("Markdown needs a one-sentence judgement callout")
        for link in (str(meta.get("poster_file", "")), "source/paper.pdf", "source/metadata.json"):
            if link and link not in note:
                result.append(f"Markdown missing link: {link}")
        if metrics["note_schema"] == 2:
            for required in ("## 30 秒速览", "### 任务契约", "### 关键设计与公式", "[!question]"):
                if required not in note:
                    result.append(f"schema 2 note missing: {required}")
            if "原文定位" not in note or "不能支持什么" not in note:
                result.append("schema 2 evidence ledger needs location and non-support columns")
        if metrics["note_schema"] >= 4:
            if metrics["numbered_sections"] < 8:
                result.append(f"schema 4 note needs all 8 numbered sections ({metrics['numbered_sections']}/8 found)")
            if metrics["boundary_labels"] < 4:
                result.append("schema 4 note must distinguish 论文原文, 相关文献, 合理推断, and 不确定猜测")
            for required in ("从输入到输出", "核心数学推导", "实验如何回答问题", "Takeaways"):
                if required not in note:
                    result.append(f"schema 4 note missing required concept: {required}")
        elif metrics["note_schema"] >= 3:
            for required in ("## 问题与任务契约", "### 最小机制链", "## 方法图解", "## 反证、局限与风险"):
                if required not in note:
                    result.append(f"schema 3 note missing: {required}")
            if not all(label in note for label in ("AUTHOR", "EVIDENCE", "INFERENCE")):
                result.append("schema 3 note must separate AUTHOR, EVIDENCE, and INFERENCE")
            method_visual = markdown_section(note, "方法图解")
            has_embed = bool(re.search(r"!\[\[[^\]]+\]\]|!\[[^\]]*\]\([^\)]+\)", method_visual))
            if not has_embed and "无可复用原图" not in method_visual:
                result.append("schema 3 method visual needs a local image embed or an explicit no-reusable-figure statement")
    if poster_feishu:
        draft, source_label = learning_text(package, meta)
        integrations = meta.get("integrations", {})
        feishu = integrations.get("feishu", {}) if isinstance(integrations, dict) else {}
        draft_name = str(feishu.get("draft_path", "")).strip() if isinstance(feishu, dict) else ""
        if not isinstance(feishu, dict) or not str(feishu.get("url", "")).strip():
            result.append("poster_feishu mode requires a published Feishu learning-note URL")
        if not draft:
            result.append("poster_feishu mode requires a local Feishu draft for audit")
        else:
            metrics = stage2_metrics(package, meta)
            if metrics["markdown_chars"] < 3500:
                result.append("Feishu learning draft is too short (<3500 chars)")
            if metrics["source_locations"] < 2:
                result.append("Feishu learning draft needs at least two Table/Figure/Section/Appendix locations")
            if metrics["boundary_labels"] < 2 or "论文原文" not in draft or "合理推断" not in draft:
                result.append("Feishu learning draft must distinguish paper claims from reasoned inference")
            concept_aliases = {
                "一句话": ("一句话",),
                "问题": ("问题",),
                "方法": ("方法",),
                "实验": ("实验",),
                "局限": ("局限",),
                "研究启发": ("研究启发", "Takeaways", "启发"),
            }
            for concept, aliases in concept_aliases.items():
                if not any(alias in draft for alias in aliases):
                    result.append(f"Feishu learning draft missing concept: {concept}")
            # Only newly generated Feishu drafts use Lark equation syntax. Legacy
            # package Markdown is retained as an audit fallback and may use old
            # Markdown/Obsidian math delimiters.
            if "99_System/state/" in draft_name.replace("\\\\", "/"):
                for issue in formula_issues(draft):
                    result.append(issue)
    poster_name = str(meta.get("poster_file", "")).strip()
    if poster_name:
        poster_path = package / poster_name
        if not poster_path.is_file():
            result.append(f"missing HTML poster: {poster_name}")
        else:
            poster = poster_path.read_text(encoding="utf-8", errors="replace")
            if TODO in poster or "待填写" in poster or "待精读" in poster:
                result.append("HTML poster contains unfinished placeholders")
            if 'data-paper-poster-schema="1"' not in poster:
                result.append("HTML poster missing poster schema marker")
            for required in ('id="poster-problem"', 'id="poster-method"', 'id="poster-evidence"', 'id="poster-boundary"'):
                if required not in poster:
                    result.append(f"HTML poster missing: {required}")
            if re.search(
                r"(?is)<(?:script|link)\b[^>]*(?:src|href)=[\"']https?://|@import\s+url|url\([\"']?https?://",
                poster,
            ):
                result.append("HTML poster loads an external script, stylesheet, font, or CSS asset")
            poster_links = []
            if poster_feishu:
                pid = arxiv_id(str(meta.get("arxiv_id", "")))
                integrations = meta.get("integrations", {})
                feishu = integrations.get("feishu", {}) if isinstance(integrations, dict) else {}
                if isinstance(feishu, dict):
                    poster_links.append(str(feishu.get("url", "")))
                poster_links.extend(
                    [
                        f"https://hjfy.top/arxiv/{pid}",
                        f"https://arxiv.org/abs/{pid}",
                    ]
                )
            else:
                poster_links.append("source/paper.pdf")
                poster_links.append(str(meta.get("note_file", "")))
            for required_link in poster_links:
                if required_link and required_link not in poster:
                    result.append(f"HTML poster missing link: {required_link}")
            if poster_feishu:
                nav = re.search(
                    r'(?is)<nav\b[^>]*>(.*?)</nav>',
                    poster,
                )
                if nav is None:
                    result.append("HTML poster missing links navigation")
                else:
                    nav_links = re.findall(r'(?is)<a\b[^>]*href=["\']([^"\']+)["\']', nav.group(1))
                    expected_nav = [link for link in poster_links if link]
                    if nav_links != expected_nav:
                        result.append(
                            "HTML poster navigation must contain only Feishu, Chinese PDF, and arXiv links"
                        )
            for image_src in re.findall(r"(?is)<img\b[^>]*\bsrc=[\"']([^\"']+)[\"']", poster):
                if poster_feishu and not image_src.startswith("data:image/"):
                    result.append(f"poster_feishu mode requires inline image data: {image_src}")
                    continue
                if image_src.startswith("data:image/"):
                    match = re.fullmatch(r"data:image/[^;,]+;base64,(.+)", image_src, re.DOTALL)
                    if not match:
                        result.append("HTML poster has an invalid inline image data URI")
                    else:
                        try:
                            if not base64.b64decode(match.group(1), validate=True):
                                result.append("HTML poster has an empty inline image")
                        except ValueError:
                            result.append("HTML poster has invalid base64 image data")
                    continue
                if image_src.startswith(("data:", "http://", "https://")):
                    continue
                decoded = urllib.parse.unquote(image_src.split("?", 1)[0].split("#", 1)[0])
                image_path = (poster_path.parent / decoded).resolve()
                if not image_path.is_file():
                    result.append(f"HTML poster has a missing local image: {image_src}")
                elif image_path.suffix.casefold() in (".pdf", ".eps", ".ps"):
                    result.append(f"HTML poster uses a non-browser image format in <img>: {image_src}")
            for image_tag in re.findall(r"(?is)<img\b[^>]*>", poster):
                alt = re.search(r"(?is)\balt=[\"']([^\"']*)[\"']", image_tag)
                if alt is None or not alt.group(1).strip():
                    result.append("HTML poster image needs a non-empty alt description")
            if poster_feishu and not re.search(r"(?is)<(?:img|svg)\b", poster):
                result.append("poster_feishu mode requires at least one paper figure or faithful inline SVG")
            visible = re.sub(r"(?is)<(?:style|script)\b.*?</(?:style|script)>", " ", poster)
            visible = html.unescape(re.sub(r"(?s)<[^>]+>", " ", visible))
            if len(re.sub(r"\s+", " ", visible).strip()) < 900:
                result.append("HTML poster is too short (<900 visible chars)")
    return result


def cmd_stage2_audit(args: argparse.Namespace) -> int:
    config = load_config()
    if args.package:
        packages = [locate(args.package, config)]
    else:
        packages = [package_from_metadata(path) for path in sorted(meta_files(config))]
    failed = 0
    for package in packages:
        try:
            meta = json.loads(metadata_path(package).read_text(encoding="utf-8"))
            metrics = stage2_metrics(package, meta)
            problems = explanation_issues(package, meta)
        except (OSError, ValueError) as exc:
            metrics = {}
            problems = [f"cannot audit Stage 2: {exc}"]
        status = "fail" if problems else "pass"
        if problems:
            failed += 1
        print(f"[{status}] {package.relative_to(VAULT)}")
        if metrics:
            print(
                f"  {metrics['source_label']}: "
                f"{metrics['markdown_chars']} chars, {metrics['evidence_rows']} evidence rows, "
                f"{metrics['source_locations']} source locations, "
                f"{metrics['numbered_sections']}/8 detailed sections, "
                f"{metrics['boundary_labels']}/4 boundary labels"
            )
        for problem in problems:
            print(f"  - {problem}")
    print(f"Stage 2 audit: {len(packages)} package(s), {failed} failed")
    return 1 if failed else 0


def indexing_issues(meta: Dict[str, Any], config: Dict[str, Any]) -> List[str]:
    result = []
    dimensions = meta.get("dimensions")
    if not isinstance(dimensions, dict):
        return ["missing dimensions object in source/metadata.json"]
    required = set(config.get("required_index_dimensions", ["topics", "methods"]))
    for key in dimension_ids(config):
        values = dimensions.get(key)
        if not isinstance(values, list):
            result.append(f"dimension {key} must be a list")
            continue
        cleaned = [str(value).strip() for value in values]
        if any(not value for value in cleaned):
            result.append(f"dimension {key} contains an empty value")
        if len(cleaned) != len(set(value.casefold() for value in cleaned)):
            result.append(f"dimension {key} contains duplicates")
        if key in required and not cleaned:
            result.append(f"required dimension {key} is empty")
    if len(str(meta.get("index_summary", "")).strip()) < 20:
        result.append("index_summary is missing or too short")
    return result


def issues(package: Path, strict: bool = False, config: Optional[Dict[str, Any]] = None) -> List[str]:
    config = config or load_config()
    try:
        meta = json.loads(metadata_path(package).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"invalid source/metadata.json: {exc}"]
    stage = stage_number(meta.get("status"))
    result = source_issues(package, meta)
    if stage >= 2 or strict:
        result.extend(explanation_issues(package, meta))
    if stage >= 3 or strict:
        result.extend(indexing_issues(meta, config))
    note_path = package / str(meta.get("note_file", ""))
    if note_path.is_file() and stage:
        note = note_path.read_text(encoding="utf-8", errors="replace")
        expected = str(meta.get("status"))
        if f"pipeline_status: {expected}" not in note:
            result.append("note/meta pipeline status mismatch")
    if strict and stage < 3:
        result.append(f"meta status is {meta.get('status', '(unset)')}; expected indexed")
    return result


def update_frontmatter(text: str, key: str, value: str) -> str:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return text
    try:
        end = lines.index("---", 1)
    except ValueError:
        return text
    replacement = f"{key}: {value}"
    for index in range(1, end):
        if re.match(rf"^{re.escape(key)}\s*:", lines[index]):
            lines[index] = replacement
            break
    else:
        lines.insert(end, replacement)
    return "\n".join(lines) + ("\n" if text.endswith("\n") else "")


def sync_note_metadata(package: Path, meta: Dict[str, Any], config: Dict[str, Any]) -> None:
    note_name = str(meta.get("note_file", "")).strip()
    if not note_name:
        return
    note_path = package / note_name
    if not note_path.is_file():
        return
    note = note_path.read_text(encoding="utf-8")
    note = update_frontmatter(note, "pipeline_status", str(meta["status"]))
    note = update_frontmatter(note, "updated", str(meta["updated"]))
    dimensions = meta.get("dimensions", {})
    for key in dimension_ids(config):
        note = update_frontmatter(note, key, json.dumps(dimensions.get(key, []), ensure_ascii=False))
    note = update_frontmatter(note, "index_summary", json.dumps(meta.get("index_summary", ""), ensure_ascii=False))
    integrations = meta.get("integrations", {})
    zotero = integrations.get("zotero", {}) if isinstance(integrations, dict) else {}
    feishu = integrations.get("feishu", {}) if isinstance(integrations, dict) else {}
    note = update_frontmatter(note, "zotero", json.dumps(zotero.get("url", ""), ensure_ascii=False))
    note = update_frontmatter(note, "feishu", json.dumps(feishu.get("url", ""), ensure_ascii=False))
    note = replace_integration_block(note, markdown_integration_links(meta), html_document=False)
    note_path.write_text(note, encoding="utf-8")


def cmd_link(args: argparse.Namespace) -> int:
    config = load_config()
    package = locate(args.package, config)
    meta_path = metadata_path(package)
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    integrations = meta.setdefault("integrations", {})
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    if args.zotero_item_key or args.zotero_url or args.zotero_web_url or args.zotero_collections_json:
        zotero = integrations.setdefault("zotero", {})
        if args.zotero_item_key:
            zotero["item_key"] = args.zotero_item_key
        if args.zotero_url:
            zotero["url"] = args.zotero_url
        if args.zotero_web_url:
            zotero["web_url"] = args.zotero_web_url
        if args.zotero_collections_json:
            collections = json.loads(args.zotero_collections_json)
            if not isinstance(collections, list):
                raise ValueError("--zotero-collections-json must encode a list")
            zotero["collections"] = collections
        zotero["linked_at"] = now
    if args.feishu_url or args.feishu_doc_token or args.feishu_draft:
        feishu = integrations.setdefault("feishu", {})
        if args.feishu_url:
            feishu["url"] = args.feishu_url
        if args.feishu_doc_token:
            feishu["doc_token"] = args.feishu_doc_token
        if args.feishu_draft:
            draft = (VAULT / args.feishu_draft).resolve()
            if VAULT not in draft.parents or not draft.is_file():
                raise ValueError(f"Invalid Feishu draft path: {args.feishu_draft}")
            feishu["draft_path"] = draft.relative_to(VAULT).as_posix()
        feishu["linked_at"] = now
    if args.collection:
        collection = str(args.collection).strip()
        if not collection or collection in (".", "..") or "/" in collection or "\\" in collection:
            raise ValueError(f"Unsafe collection name: {collection}")
        target_parent = (inbox_root(config) / collection).resolve()
        target = (target_parent / package.name).resolve()
        if inbox_root(config) not in target.parents:
            raise ValueError(f"Unsafe collection target: {target}")
        if target != package:
            if target.exists():
                raise FileExistsError(f"Refusing to overwrite collection target: {target}")
            target_parent.mkdir(parents=True, exist_ok=True)
            package.rename(target)
            package = target
            meta_path = metadata_path(package)
        meta["collection"] = collection
        meta["placement"] = {
            "source": "zotero_collection",
            "zotero_collection": collection,
        }
        zotero = integrations.setdefault("zotero", {})
        zotero["obsidian_collection"] = collection
    meta["updated"] = dt.date.today().isoformat()
    sync_note_metadata(package, meta, config)
    poster_path = package / str(meta.get("poster_file", ""))
    if poster_path.is_file():
        poster = poster_path.read_text(encoding="utf-8")
        poster = replace_integration_block(poster, poster_integration_links(meta), html_document=True)
        poster_path.write_text(poster, encoding="utf-8")
    meta_path.write_text(
        json.dumps(compact_metadata(meta), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    build_index(config)
    print(f"Linked: {package.relative_to(VAULT)}")
    return 0


def cmd_explained(args: argparse.Namespace) -> int:
    config = load_config()
    package = locate(args.package, config)
    meta_path = metadata_path(package)
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    problems = source_issues(package, meta) + explanation_issues(package, meta)
    if problems:
        print(f"Cannot mark explained: {package.relative_to(VAULT)}", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    if stage_number(meta.get("status")) >= 3:
        print(f"Already indexed: {package.relative_to(VAULT)}")
        return 0
    today = dt.date.today().isoformat()
    meta["version"] = 2
    meta["status"] = "explained"
    meta["pipeline_stage"] = 2
    meta["updated"] = today
    meta.setdefault("stage_dates", {}).setdefault("acquired", meta.get("inbox_date", today))
    meta["stage_dates"]["explained"] = today
    sync_note_metadata(package, meta, config)
    meta_path.write_text(
        json.dumps(compact_metadata(meta), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    build_index(config)
    print(f"Explained: {package.relative_to(VAULT)}")
    return 0


def cmd_organize(args: argparse.Namespace) -> int:
    config = load_config()
    package = locate(args.package, config)
    meta_path = metadata_path(package)
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    problems = source_issues(package, meta) + explanation_issues(package, meta) + indexing_issues(meta, config)
    if problems:
        print(f"Cannot organize: {package.relative_to(VAULT)}", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    today = dt.date.today().isoformat()
    meta["version"] = 2
    meta["status"] = "indexed"
    meta["pipeline_stage"] = 3
    meta["updated"] = today
    dates = meta.setdefault("stage_dates", {})
    dates.setdefault("acquired", meta.get("inbox_date", today))
    dates.setdefault("explained", today)
    dates["indexed"] = today
    meta["indexed"] = dt.datetime.now(dt.timezone.utc).isoformat()
    sync_note_metadata(package, meta, config)
    meta_path.write_text(
        json.dumps(compact_metadata(meta), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    build_index(config)
    print(f"Indexed: {package.relative_to(VAULT)}")
    return 0


def cmd_complete(args: argparse.Namespace) -> int:
    print("[deprecated] mark-complete now runs Stage 3 organize; prefer mark-explained then organize.", file=sys.stderr)
    return cmd_organize(args)


def reading_status(note: Path) -> str:
    if not note.is_file():
        return ""
    match = re.search(r"(?m)^status:\s*([^\s]+)", note.read_text(encoding="utf-8", errors="replace"))
    return match.group(1) if match else ""


def safe_index_name(value: str) -> str:
    value = re.sub(r'[\\/:*?"<>|]+', " - ", clean_text(value))
    return re.sub(r"\s+", " ", value).strip(" .") or "Unnamed"


def table_text(values: Any) -> str:
    if not isinstance(values, list):
        return ""
    return "<br>".join(str(value).replace("|", "\\|") for value in values)


def paper_wikilink(meta: Dict[str, Any], package: Path) -> str:
    poster_name = str(meta.get("poster_file", "")).strip()
    if artifact_mode(meta) == "poster_feishu" and poster_name and (package / poster_name).is_file():
        rel_poster = Path("..") / (package / poster_name).relative_to(VAULT)
        return f"[{meta.get('title', '')}]({rel_poster})"
    note_name = str(meta.get("note_file", "")).strip()
    if note_name and (package / note_name).is_file():
        rel_note = (package / note_name).relative_to(VAULT).with_suffix("")
        return f"[[{rel_note}|{meta.get('title', '')}]]"
    if poster_name and (package / poster_name).is_file():
        rel_poster = Path("..") / (package / poster_name).relative_to(VAULT)
        return f"[{meta.get('title', '')}]({rel_poster})"
    return str(meta.get("title", ""))


def feishu_link(meta: Dict[str, Any]) -> str:
    integrations = meta.get("integrations", {})
    feishu = integrations.get("feishu", {}) if isinstance(integrations, dict) else {}
    url = str(feishu.get("url", "")).strip() if isinstance(feishu, dict) else ""
    return f"[飞书精读]({url})" if url else "—"


def poster_link(meta: Dict[str, Any], package: Path, prefix: Path) -> str:
    poster_name = str(meta.get("poster_file", "")).strip()
    if not poster_name or not (package / poster_name).is_file():
        return "—"
    rel_poster = prefix / (package / poster_name).relative_to(VAULT)
    return f"[Poster]({rel_poster})"


def build_index(config: Dict[str, Any]) -> None:
    rows: Dict[str, List[Tuple[Dict[str, Any], Path]]] = {}
    all_items: List[Tuple[Dict[str, Any], Path]] = []
    for meta_path in meta_files(config):
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        package = package_from_metadata(meta_path)
        item = (meta, package)
        all_items.append(item)
        rows.setdefault(meta.get("collection") or package.parent.name, []).append(item)
    today = dt.date.today().isoformat()
    lines = [
        "---",
        "title: Paper Index",
        "type: index",
        "generated: true",
        f"updated: {today}",
        "---",
        "",
        "# Paper Index",
        "",
        "> Zotero 文库决定物理分类；论文标题直接打开 Obsidian Poster，完整精读位于飞书。",
        "",
    ]
    if not rows:
        lines.extend(["当前还没有论文包。", ""])
    for label in sorted(rows):
        lines.extend([f"## {label}", "", "| Added | Paper Poster | arXiv | Stage | Feishu |", "|---|---|---|---|---|"])
        for meta, package in sorted(rows[label], key=lambda item: (item[0].get("inbox_date", ""), item[0].get("title", "")), reverse=True):
            lines.append(
                f"| {meta.get('inbox_date', '')} | {paper_wikilink(meta, package)} | "
                f"[{meta.get('arxiv_id', '')}]({meta.get('url', '')}) | {meta.get('status', '')} | {feishu_link(meta)} |"
            )
        lines.append("")
    lines.extend(["*← [[00_Home/Home|Home]]*", ""])
    INDEX_PATH.write_text("\n".join(lines), encoding="utf-8")


def cmd_index(_: argparse.Namespace) -> int:
    config = load_config()
    build_index(config)
    print(f"Index: {INDEX_PATH.relative_to(VAULT)}")
    return 0


def synced_digest_path(date: str) -> Path:
    return STATE_DIR / f"{date}-remote-digest.json"


def sync_status(report: Dict[str, Any], pid: str) -> Dict[str, Any]:
    return report.get("local", {}).get("papers", {}).get(pid, {"status": "synced"})


def render_sync_block(report: Dict[str, Any]) -> str:
    lines = [
        SYNC_BLOCK_START,
        "## 自动同步候选",
        "",
        f"> 来源：PaperLearning Daily Digest · 校验：`{report['content_sha256'][:12]}` · "
        f"arXiv UTC 查询日：`{report.get('arxiv_query_date', '')}`",
        "",
        f"- 小红书：{len(report.get('xhs', []))} 条（`{report.get('xhs_status', '')}`）",
        f"- 同步时间：`{report.get('local', {}).get('synced_at', '')}`",
        "",
    ]
    for lane, label in (("focus", "关注论文"), ("explore", "探索论文")):
        lines.extend([f"### {label}", ""])
        items = report.get(lane, [])
        if not items:
            lines.extend(["- 无", ""])
            continue
        for item in items:
            pid = str(item.get("id", ""))
            status = sync_status(report, pid)
            package = status.get("package", "")
            target = f"[[{package}|本地论文包]]" if package else f"[arXiv]({item.get('url', '')})"
            reason = str(item.get("reason", "")).replace("|", "\\|")
            lines.append(f"- **{item.get('title', pid)}** · `{pid}` · `{status.get('status', 'synced')}` · {target}")
            if reason:
                lines.append(f"  - 入选理由：{reason}")
        lines.append("")
    if report.get("xhs"):
        lines.extend(["### 小红书观察", ""])
        for item in report["xhs"]:
            title = item.get("title") or item.get("display_title") or "未命名笔记"
            url = item.get("url", "")
            lines.append(f"- [{title}]({url})" if url else f"- {title}")
        lines.append("")
    lines.extend([SYNC_BLOCK_END, ""])
    return "\n".join(lines)


def update_digest_markdown(report: Dict[str, Any]) -> Path:
    target = VAULT / "03_Daily_Digests" / f"{report['date']}.md"
    block = render_sync_block(report)
    if target.exists():
        text = target.read_text(encoding="utf-8")
        pattern = re.compile(re.escape(SYNC_BLOCK_START) + r".*?" + re.escape(SYNC_BLOCK_END) + r"\n?", re.DOTALL)
        text = pattern.sub(block, text) if pattern.search(text) else text.rstrip() + "\n\n" + block
    else:
        text = (
            f"---\ntitle: Daily Digest · {report['date']}\ntype: daily-digest\n"
            f"date: {report['date']}\nstatus: synced\n---\n\n# {report['date']} · 每日候选\n\n{block}"
            "*← [[03_Daily_Digests/README|Daily Digests]] · [[00_Home/Home|Home]]*\n"
        )
    atomic_text(target, text)
    return target


def cmd_sync_digest(args: argparse.Namespace) -> int:
    config = load_config()
    root = digest_source_root(config, args.source)
    if args.date:
        date = dt.date.fromisoformat(args.date).isoformat()
        data_relative = f"data/{date[:4]}/{date[5:7]}/{date}.json"
        preview_relative = f"daily/{date[:4]}/{date[5:7]}/{date}.html"
        expected_hash = ""
    else:
        latest_raw, _ = read_sync_resource(root, "data/latest.json")
        latest = json.loads(latest_raw.decode("utf-8"))
        if latest.get("schema_version") != 1:
            raise ValueError("Unsupported latest.json schema")
        date = dt.date.fromisoformat(str(latest["digest_date"])).isoformat()
        data_relative = str(latest["data_path"])
        preview_relative = str(latest["preview_path"])
        expected_hash = str(latest["content_sha256"])
    raw, source = read_sync_resource(root, data_relative)
    report = json.loads(raw.decode("utf-8"))
    if report.get("schema_version") != 1 or report.get("version") != 2:
        raise ValueError("Unsupported daily digest schema")
    if report.get("date") != date:
        raise ValueError("Digest date does not match requested date")
    actual_hash = hashlib.sha256(digest_payload(report)).hexdigest()
    if report.get("content_sha256") != actual_hash or expected_hash and expected_hash != actual_hash:
        raise ValueError("Daily digest content hash mismatch")
    preview_raw, _ = read_sync_resource(root, preview_relative)
    preview = preview_raw.decode("utf-8")
    if DAILY_DIGEST_GENERATOR not in preview:
        raise ValueError("Daily digest preview is missing its generator marker")
    preview_target = VAULT / "03_Daily_Digests" / f"{date}.html"
    if preview_target.exists() and DAILY_DIGEST_GENERATOR not in preview_target.read_text(encoding="utf-8", errors="replace"):
        raise FileExistsError(f"Refusing to overwrite non-generated preview: {preview_target}")
    old_path = synced_digest_path(date)
    old_local = {}
    if old_path.exists():
        old_local = json.loads(old_path.read_text(encoding="utf-8")).get("local", {})
    report["local"] = {
        "synced_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "source": source,
        "papers": old_local.get("papers", {}),
    }
    existing = known(config)
    for lane in ("focus", "explore"):
        for item in report.get(lane, []):
            pid = arxiv_id(str(item.get("id", "")))
            record = report["local"]["papers"].setdefault(pid, {"status": "synced"})
            if pid in existing and record.get("status") not in ("acquired", "dismissed"):
                record.update({"status": "already_acquired", "package": str(existing[pid].relative_to(VAULT))})
    atomic_text(old_path, json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    atomic_text(preview_target, preview)
    note = update_digest_markdown(report)
    print(f"Synced digest {date}: {len(report.get('focus', []))} focus + {len(report.get('explore', []))} explore + {len(report.get('xhs', []))} XHS")
    print(f"State: {old_path.relative_to(VAULT)}")
    print(f"Note: {note.relative_to(VAULT)}")
    auto_count = int(config.get("daily_digest", {}).get("auto_acquire_focus_count", 0))
    if auto_count > 0 and report.get("focus"):
        print(f"Auto-acquiring up to {auto_count} focus paper source package(s)")
        return cmd_acquire_from_digest(
            argparse.Namespace(date=date, paper=None, lane="focus", top=auto_count, topic=None)
        )
    return 0


def attach_daily_digest_record(package: Path, item: Dict[str, Any], report: Dict[str, Any]) -> None:
    meta_path = metadata_path(package)
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta.update(
        {
            "discovery_source": "daily-digest",
            "daily_digest_date": report["date"],
            "daily_digest_lane": item.get("lane", ""),
            "daily_digest_reason": item.get("reason", ""),
            "daily_digest_content_sha256": report["content_sha256"],
        }
    )
    meta_path.write_text(json.dumps(compact_metadata(meta), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def cmd_acquire_from_digest(args: argparse.Namespace) -> int:
    config = load_config()
    date = dt.date.fromisoformat(args.date).isoformat()
    state_path = synced_digest_path(date)
    if not state_path.is_file():
        raise FileNotFoundError(f"Run sync-digest first: {state_path.relative_to(VAULT)}")
    report = json.loads(state_path.read_text(encoding="utf-8"))
    candidates = {str(item["id"]): item for lane in ("focus", "explore") for item in report.get(lane, [])}
    requested = list(dict.fromkeys(args.paper or []))
    if args.lane:
        lane_items = report.get(args.lane, [])[: args.top]
        requested.extend(str(item["id"]) for item in lane_items if str(item["id"]) not in requested)
    if not requested:
        raise ValueError("Pass --paper, or select a --lane with --top")
    missing = [pid for pid in requested if pid not in candidates]
    if missing:
        raise ValueError(f"Paper(s) not in synced digest: {', '.join(missing)}")
    records = report.setdefault("local", {}).setdefault("papers", {})
    failures = 0
    for pid in requested:
        item = candidates[pid]
        try:
            packages = known(config)
            package = packages.get(pid)
            status = "already_acquired"
            if package is None:
                result = cmd_prepare(argparse.Namespace(paper=pid, topic=args.topic, slug=None, date=date, pdf=None))
                if result:
                    raise RuntimeError(f"prepare returned {result}")
                package = known(config)[pid]
                attach_daily_digest_record(package, item, report)
                status = "acquired"
            records[pid] = {
                "status": status,
                "package": str(package.relative_to(VAULT)),
                "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            }
            print(f"{status}: {pid} -> {package.relative_to(VAULT)}")
        except Exception as exc:
            failures += 1
            records[pid] = {"status": "failed", "error": str(exc), "updated_at": dt.datetime.now(dt.timezone.utc).isoformat()}
            print(f"[failed] {pid}: {exc}", file=sys.stderr)
    atomic_text(state_path, json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    update_digest_markdown(report)
    return 1 if failures else 0


def cmd_doctor(args: argparse.Namespace) -> int:
    config = load_config()
    seen: Dict[str, Path] = {}
    groups = 0
    checked = 0
    for meta_path in sorted(meta_files(config)):
        try:
            data = json.loads(meta_path.read_text(encoding="utf-8"))
            pid = arxiv_id(str(data.get("arxiv_id") or data.get("arxiv") or ""))
        except (OSError, ValueError):
            continue
        checked += 1
        package = package_from_metadata(meta_path)
        if pid in seen:
            groups += 1
            print(f"[duplicate] {pid}: {seen[pid].relative_to(VAULT)} and {package.relative_to(VAULT)}")
        else:
            seen[pid] = package
        problems = issues(package, strict=args.strict, config=config)
        if problems:
            groups += 1
            print(f"[issue] {package.relative_to(VAULT)}")
            for problem in problems:
                print(f"  - {problem}")
    print(f"Doctor: {checked} package(s), {groups} issue group(s)")
    return 1 if groups else 0


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description="PaperLearning workflow")
    sub = root.add_subparsers(dest="command", required=True)
    discover = sub.add_parser("discover", help="query the official arXiv API and filter by configured topics")
    discover.add_argument("--date", help="digest date (YYYY-MM-DD); arXiv query lag is configured separately")
    discover.add_argument("--write", action="store_true")
    discover.set_defaults(func=cmd_discover)
    acquire_daily = sub.add_parser(
        "acquire-daily", help="filter official arXiv metadata, then download shortlisted full text"
    )
    acquire_daily.add_argument("--date", help="digest date (YYYY-MM-DD); arXiv query lag is configured separately")
    acquire_daily.add_argument("--limit", type=int, help="override daily_max_papers for this run")
    acquire_daily.add_argument("--force", action="store_true", help="rerun a date with an existing Stage 1 report")
    acquire_daily.set_defaults(func=cmd_acquire_daily)
    sync_digest = sub.add_parser("sync-digest", help="sync a sealed Daily-Digest JSON and preview into this Vault")
    sync_digest.add_argument("--date", help="digest date; omit to follow docs/data/latest.json")
    sync_digest.add_argument("--source", help="Daily-Digest docs directory or URL root")
    sync_digest.set_defaults(func=cmd_sync_digest)
    acquire_digest = sub.add_parser("acquire-from-digest", help="turn explicitly accepted digest papers into Inbox packages")
    acquire_digest.add_argument("--date", required=True)
    acquire_digest.add_argument("--paper", action="append", help="arXiv id from focus/explore; repeatable")
    acquire_digest.add_argument("--lane", choices=("focus", "explore"))
    acquire_digest.add_argument("--top", type=int, default=1)
    acquire_digest.add_argument("--topic", help="override topic when acquiring a new paper")
    acquire_digest.set_defaults(func=cmd_acquire_from_digest)
    prepare = sub.add_parser("prepare", help="prepare a package from an arXiv id or URL")
    prepare.add_argument("paper")
    prepare.add_argument("--topic")
    prepare.add_argument("--collection", help="physical Inbox folder override; Zotero collection mapping takes priority")
    prepare.add_argument("--slug")
    prepare.add_argument("--date", help="Inbox date (YYYY-MM-DD); defaults to today")
    prepare.add_argument("--pdf", help="copy this local PDF into source/paper.pdf instead of downloading")
    prepare.add_argument("--zotero-item-key", help="record the originating Zotero item key")
    prepare.add_argument("--zotero-url", help="record a zotero:// or web-library URL")
    prepare.add_argument("--zotero-web-url", help="record the HTTPS Zotero web-library URL")
    prepare.add_argument("--zotero-collections-json", help="record Zotero collection key/name objects")
    prepare.set_defaults(func=cmd_prepare)
    link = sub.add_parser("link", help="sync Zotero/Feishu links and Zotero-driven placement into metadata and Poster")
    link.add_argument("package", help="package path or arXiv id")
    link.add_argument("--zotero-item-key")
    link.add_argument("--zotero-url")
    link.add_argument("--zotero-web-url")
    link.add_argument("--zotero-collections-json")
    link.add_argument("--collection", help="move the package into this Zotero-mapped Inbox folder")
    link.add_argument("--feishu-url")
    link.add_argument("--feishu-doc-token")
    link.add_argument("--feishu-draft", help="Vault-relative Feishu learning-note draft used for audit")
    link.set_defaults(func=cmd_link)
    stage1_audit = sub.add_parser(
        "stage1-audit", help="validate source layout, checksums, provenance, and arXiv version"
    )
    stage1_audit.add_argument("package", help="package path or arXiv id")
    stage1_audit.set_defaults(func=cmd_stage1_audit)
    refresh_source = sub.add_parser(
        "refresh-source-metadata", help="re-extract source-level metadata such as TeX affiliations"
    )
    refresh_source.add_argument("package")
    refresh_source.set_defaults(func=cmd_refresh_source_metadata)
    migrate_layout = sub.add_parser(
        "migrate-layout", help="collapse each package to source/latex, metadata.json, and paper.pdf"
    )
    migrate_layout.set_defaults(func=cmd_migrate_layout)
    stage2_audit = sub.add_parser(
        "stage2-audit", help="audit the Feishu learning draft (or legacy Markdown) and Poster self-containment"
    )
    stage2_audit.add_argument("package", nargs="?", help="package path or arXiv id; omit to audit all")
    stage2_audit.set_defaults(func=cmd_stage2_audit)
    stage2_context = sub.add_parser(
        "stage2-context", help="extract deterministic PDF/TeX reading context into 99_System/state/stage2"
    )
    stage2_context.add_argument("package", help="package path or arXiv id")
    stage2_context.set_defaults(func=cmd_stage2_context)
    poster_figure = sub.add_parser(
        "poster-figure", help="render a source/latex figure to a browser-safe PNG in this paper's source/poster-assets"
    )
    poster_figure.add_argument("package", help="package path or arXiv id")
    poster_figure.add_argument("figure", help="figure path relative to source/latex")
    poster_figure.add_argument("--dpi", type=int, default=180, help="PDF rasterization DPI (default: 180)")
    poster_figure.set_defaults(func=cmd_poster_figure)
    inline_poster = sub.add_parser(
        "inline-poster-assets", help="embed local Poster images as data URIs for reliable display"
    )
    inline_poster.add_argument("package", help="package path or arXiv id")
    inline_poster.set_defaults(func=cmd_inline_poster_assets)
    explained = sub.add_parser("mark-explained", help="validate Feishu/Poster artifacts and finish Stage 2")
    explained.add_argument("package")
    explained.set_defaults(func=cmd_explained)
    organize = sub.add_parser("organize", help="validate dimensions/syntheses and finish Stage 3")
    organize.add_argument("package")
    organize.set_defaults(func=cmd_organize)
    complete = sub.add_parser("mark-complete", help="deprecated alias for Stage 3 organize")
    complete.add_argument("package")
    complete.set_defaults(func=cmd_complete)
    index = sub.add_parser("index", help="rebuild the generated paper index")
    index.set_defaults(func=cmd_index)
    doctor = sub.add_parser("doctor", help="check duplicates and package integrity")
    doctor.add_argument("--strict", action="store_true")
    doctor.set_defaults(func=cmd_doctor)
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
