from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlparse

import requests
from bs4 import BeautifulSoup

from .config import LIBRARY_DIR
from .extract import detect_top_venue, summarize_abstract, summarize_repo
from .util import (
    RateLimiter,
    atomic_write_json,
    atomic_write_text,
    clean_text,
    download_file,
    rel_path,
    safe_filename,
    truncate,
)

logger = logging.getLogger(__name__)

ARXIV_API = "https://export.arxiv.org/api/query"
GITHUB_API = "https://api.github.com"


def candidate_uid(candidate: dict[str, Any]) -> str:
    kind = candidate["kind"]
    if kind == "arxiv":
        return "arxiv:" + candidate["arxiv_id"]
    if kind == "repo":
        return "repo:" + candidate["repo"].lower()
    return kind + ":" + hashlib.sha1(candidate["url"].encode("utf-8")).hexdigest()[:16]


def preview_resource(candidate: dict[str, Any]) -> dict[str, Any]:
    kind = candidate["kind"]
    title = candidate.get("repo") or candidate.get("anchor")
    if not title and kind == "arxiv":
        title = "arXiv " + candidate["arxiv_id"]
    return {"uid": candidate_uid(candidate), "kind": "paper" if kind == "arxiv" else kind,
            "url": candidate["url"], "title": title or candidate["url"]}


class DownloadBudget:
    def __init__(self, limit: int):
        self.limit = max(0, int(limit))
        self.remaining = self.limit
        self.lock = threading.Lock()

    def take(self) -> bool:
        with self.lock:
            if self.remaining <= 0:
                return False
            self.remaining -= 1
            return True


class TraceLimits:
    """同一轮中各下载线程共用请求间隔、文件额度和 GitHub 配额。"""
    def __init__(self, settings: dict[str, Any]):
        self.rate = RateLimiter(float(settings.get("http_min_interval_seconds") or 0.8))
        self.rate_lock = threading.Lock()
        self.budget = DownloadBudget(int(settings.get("max_downloads_per_run", 20)))
        self.github = DownloadBudget(500 if (os.getenv("GITHUB_TOKEN") or "").strip() else 45)
        self.github_exhausted = threading.Event()


class Tracer:
    """把文章中的候选链接解析为论文、仓库、PDF 或项目记录，并按预算下载。"""

    def __init__(self, db: Any, settings: dict[str, Any], limits: TraceLimits | None = None):
        self.db = db
        self.settings = settings
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": settings.get("user_agent") or "Mozilla/5.0",
                "Accept": "application/vnd.github+json, */*;q=0.8",
            }
        )
        self.timeout = float(settings.get("timeout_seconds") or 25)
        self.limits = limits or TraceLimits(settings)
        self.budget = self.limits.budget
        self.max_pdf_bytes = int(float(settings.get("max_pdf_mb") or 30) * 1024 * 1024)
        self.max_repo_kb = float(settings.get("max_repo_mb") or 40) * 1024
        self.github_token = (os.getenv("GITHUB_TOKEN") or "").strip()
        self.arxiv_meta: dict[str, dict[str, Any]] = {}
        self.stats = {"papers": 0, "repos": 0, "pdfs": 0, "projects": 0, "downloads": 0}

    # ------------------------------------------------------------------
    # 通用
    # ------------------------------------------------------------------

    def _wait(self) -> None:
        with self.limits.rate_lock:
            self.limits.rate.wait()

    @staticmethod
    def _rel(path: Path) -> str:
        return rel_path(path)

    @staticmethod
    def _exists(rel: str) -> bool:
        if not rel:
            return False
        try:
            return (LIBRARY_DIR.parent / rel).exists()
        except Exception:
            return False

    @staticmethod
    def _retryable(status: str) -> bool:
        return (status or "") in {"", "budget", "pending"}

    def _download_pdf(self, url: str, dest: Path, max_bytes: int | None = None, headers: dict[str, str] | None = None) -> dict[str, Any]:
        self._wait()
        return download_file(
            self.session,
            url,
            dest,
            max_bytes=max_bytes or self.max_pdf_bytes,
            timeout=max(self.timeout, 40),
            headers=headers,
        )

    def _save_resource(self, resource: dict[str, Any], article_uid: str) -> dict[str, Any]:
        self.db.upsert_resource(resource)
        self.db.link_article_resource(article_uid, resource["uid"])
        return resource

    # ------------------------------------------------------------------
    # arXiv
    # ------------------------------------------------------------------

    def _fetch_arxiv_meta(self, ids: list[str]) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        if not ids:
            return result
        self._wait()
        try:
            response = self.session.get(
                ARXIV_API,
                params={"id_list": ",".join(ids), "max_results": len(ids)},
                timeout=max(self.timeout, 35),
            )
            response.raise_for_status()
        except Exception as exc:
            logger.warning("arXiv 元数据请求失败: %s", exc)
            return result
        try:
            soup = BeautifulSoup(response.text, "xml")
        except Exception:
            return result
        for entry in soup.find_all("entry"):
            try:
                id_text = entry.find("id").get_text(strip=True) if entry.find("id") else ""
                m = re.search(r"([0-9]{4}\.[0-9]{4,5})(?:v\d+)?", id_text)
                if not m:
                    continue
                arxiv_id = m.group(1)
                title = clean_text(entry.find("title").get_text(" ", strip=True)) if entry.find("title") else ""
                summary = clean_text(entry.find("summary").get_text(" ", strip=True)) if entry.find("summary") else ""
                authors = []
                for author in entry.find_all("author"):
                    name = author.find("name")
                    if name:
                        authors.append(clean_text(name.get_text(" ", strip=True)))
                published = entry.find("published").get_text(strip=True) if entry.find("published") else ""
                updated = entry.find("updated").get_text(strip=True) if entry.find("updated") else ""
                comment_node = entry.find("arxiv:comment") or entry.find("comment")
                journal_node = entry.find("arxiv:journal_ref") or entry.find("journal_ref")
                comment = clean_text(comment_node.get_text(" ", strip=True)) if comment_node else ""
                journal_ref = clean_text(journal_node.get_text(" ", strip=True)) if journal_node else ""
                primary_node = entry.find("arxiv:primary_category") or entry.find("primary_category")
                primary_category = primary_node.get("term", "") if primary_node else ""
                pdf_url = f"https://arxiv.org/pdf/{arxiv_id}"
                for link in entry.find_all("link"):
                    if (link.get("title") or "").lower() == "pdf" or (link.get("type") or "") == "application/pdf":
                        pdf_url = link.get("href") or pdf_url
                        break
                result[arxiv_id] = {
                    "arxiv_id": arxiv_id,
                    "title": title,
                    "abstract": summary,
                    "authors": authors,
                    "published": published,
                    "updated": updated,
                    "comment": comment,
                    "journal_ref": journal_ref,
                    "primary_category": primary_category,
                    "pdf_url": pdf_url,
                    "abs_url": f"https://arxiv.org/abs/{arxiv_id}",
                    "venue": detect_top_venue(f"{comment} {journal_ref}"),
                }
            except Exception as exc:
                logger.warning("解析 arXiv 条目失败: %s", exc)
        return result

    def _handle_arxiv(self, candidate: dict[str, Any], article_uid: str) -> dict[str, Any] | None:
        arxiv_id = candidate.get("arxiv_id") or ""
        if not arxiv_id:
            return None
        uid = candidate_uid(candidate)
        existing = self.db.get_resource(uid)
        meta_info = self.arxiv_meta.get(arxiv_id) or {}
        title = (
            (meta_info.get("title") or "")
            or (existing or {}).get("title")
            or candidate.get("anchor")
            or f"arXiv {arxiv_id}"
        )
        abstract = meta_info.get("abstract") or ""
        summary = summarize_abstract(abstract) if abstract else ((existing or {}).get("summary") or "")
        comment = meta_info.get("comment") or ""
        journal_ref = meta_info.get("journal_ref") or ""
        meta = dict((existing or {}).get("meta") or {})
        meta.update(
            {
                "arxiv_id": arxiv_id,
                "authors": meta_info.get("authors") or meta.get("authors") or [],
                "published": meta_info.get("published") or meta.get("published") or "",
                "updated": meta_info.get("updated") or meta.get("updated") or "",
                "comment": comment or meta.get("comment") or "",
                "journal_ref": journal_ref or meta.get("journal_ref") or "",
                "primary_category": meta_info.get("primary_category") or meta.get("primary_category") or "",
                "venue": meta_info.get("venue") or meta.get("venue") or "",
                "abs_url": f"https://arxiv.org/abs/{arxiv_id}",
                "pdf_url": meta_info.get("pdf_url") or meta.get("pdf_url") or f"https://arxiv.org/pdf/{arxiv_id}",
            }
        )
        title = clean_text(title)[:300]
        local_rel = (existing or {}).get("local_path") or ""
        if local_rel and not self._exists(local_rel):
            local_rel = ""
        if not local_rel:
            local_rel = str(meta.get("pdf_path") or "")
            if local_rel and not self._exists(local_rel):
                local_rel = ""
        status = (existing or {}).get("status") or "pending"
        error = (existing or {}).get("error") or ""

        if local_rel:
            status = "downloaded"
            error = ""
        elif self.settings.get("download_papers", True) and status != "skipped_too_large":
            if self.budget.take():
                year = ""
                if meta.get("published"):
                    year = str(meta["published"])[:4]
                year = year if re.match(r"^20\d{2}$", year) else str(datetime.now().year)
                filename = f"{safe_filename(title, 78)}__{arxiv_id}.pdf"
                dest = LIBRARY_DIR / "papers" / year / filename
                if dest.exists() and dest.stat().st_size > 1024:
                    result = {"ok": True, "bytes": dest.stat().st_size, "cached": True}
                else:
                    result = self._download_pdf(meta["pdf_url"], dest)
                if result.get("ok"):
                    local_rel = self._rel(dest)
                    meta["pdf_path"] = local_rel
                    status = "downloaded"
                    error = ""
                    self.stats["downloads"] += 1
                else:
                    local_rel = ""
                    if result.get("too_large"):
                        status = "skipped_too_large"
                    else:
                        status = "download_error"
                    error = str(result.get("error") or "下载失败")
            else:
                status = "budget"
                error = "本次运行的下载额度已用完，下次运行会继续尝试"
        elif not self.settings.get("download_papers", True):
            status = "metadata"

        meta["pdf_path"] = local_rel
        resource = {
            "uid": uid,
            "kind": "paper",
            "url": f"https://arxiv.org/abs/{arxiv_id}",
            "title": title,
            "summary": summary,
            "meta": meta,
            "local_path": local_rel,
            "status": status,
            "error": error,
        }
        self.stats["papers"] += 1
        return self._save_resource(resource, article_uid)

    # ------------------------------------------------------------------
    # GitHub
    # ------------------------------------------------------------------

    def _github_get(self, url: str) -> requests.Response | None:
        if self.limits.github_exhausted.is_set():
            return None
        if not self.limits.github.take():
            self.limits.github_exhausted.set()
            logger.warning("GitHub API 本次运行调用次数达到上限，剩余仓库将在下次运行补齐")
            return None
        self._wait()
        try:
            if not url.startswith(GITHUB_API + "/repos/"):
                return None
            headers = {"Authorization": f"Bearer {self.github_token}"} if self.github_token else {}
            response = self.session.get(url, headers=headers, timeout=max(self.timeout, 30))
        except Exception as exc:
            logger.warning("GitHub 请求失败 %s", type(exc).__name__)
            return None
        remaining = response.headers.get("x-ratelimit-remaining")
        if remaining is not None:
            try:
                if int(remaining) <= 0:
                    self.limits.github_exhausted.set()
            except Exception:
                pass
        if response.status_code == 403 and ("rate limit" in response.text.lower() or self.limits.github_exhausted.is_set()):
            self.limits.github_exhausted.set()
            logger.warning("GitHub API 达到限频，后续仓库将跳过 API 元数据请求")
            return None
        return response

    def _github_repo_info(self, owner: str, repo: str) -> dict[str, Any]:
        if self.limits.github_exhausted.is_set():
            return {"rate_limited": True}
        response = self._github_get(f"{GITHUB_API}/repos/{owner}/{repo}")
        if response is None:
            return {"rate_limited": True}
        if response.status_code == 404:
            return {"not_found": True}
        if response.status_code >= 400:
            return {"error": f"HTTP {response.status_code}"}
        try:
            data = response.json()
        except Exception:
            return {"error": "返回非 JSON"}
        if not isinstance(data, dict):
            return {"error": "返回格式异常"}
        return data

    def _fetch_readme(self, full_name: str, branch: str, dest: Path) -> str:
        if dest.exists() and dest.stat().st_size > 0:
            try:
                return dest.read_text(encoding="utf-8", errors="ignore")[:8000]
            except Exception:
                pass
        if not branch:
            return ""
        for filename in ("README.md", "README.MD", "readme.md", "README.rst", "README.txt"):
            url = f"https://raw.githubusercontent.com/{full_name}/{quote(branch, safe='')}/{filename}"
            self._wait()
            try:
                response = self.session.get(url, timeout=self.timeout)
            except Exception:
                continue
            if response.status_code == 200 and response.content:
                text = response.content[:250_000].decode("utf-8", errors="ignore")
                atomic_write_text(dest, text)
                return text[:8000]
        return ""

    def _handle_repo(self, candidate: dict[str, Any], article_uid: str) -> dict[str, Any] | None:
        repo_name = candidate.get("repo") or ""
        if "/" not in repo_name:
            return None
        owner, repo = [x for x in repo_name.split("/") if x][:2]
        uid = candidate_uid(candidate)
        existing = self.db.get_resource(uid)
        meta = dict((existing or {}).get("meta") or {})
        info: dict[str, Any] = {}
        if not meta.get("full_name"):
            info = self._github_repo_info(owner, repo)
            if not info.get("rate_limited") and not info.get("not_found") and not info.get("error"):
                full_name = clean_text(str(info.get("full_name") or f"{owner}/{repo}"))
                meta.update(
                    {
                        "full_name": full_name,
                        "description": clean_text(str(info.get("description") or "")),
                        "stars": int(info.get("stargazers_count") or 0),
                        "forks": int(info.get("forks_count") or 0),
                        "language": str(info.get("language") or ""),
                        "license": (info.get("license") or {}).get("spdx_id") if isinstance(info.get("license"), dict) else "",
                        "default_branch": str(info.get("default_branch") or "main"),
                        "size_kb": int(info.get("size") or 0),
                        "topics": list(info.get("topics") or []),
                        "pushed_at": str(info.get("pushed_at") or ""),
                        "html_url": str(info.get("html_url") or f"https://github.com/{full_name}"),
                        "archived": bool(info.get("archived") or False),
                    }
                )
            else:
                # API 失败时仍记录链接，后续运行可以重试
                status = "rate_limited" if info.get("rate_limited") else ("not_found" if info.get("not_found") else "metadata_error")
                fallback_title = candidate.get("anchor") or ""
                if fallback_title.lower().startswith(("http://", "https://")):
                    fallback_title = repo_name
                resource = {
                    "uid": uid,
                    "kind": "repo",
                    "url": candidate.get("url") or f"https://github.com/{owner}/{repo}",
                    "title": fallback_title or repo_name,
                    "summary": (existing or {}).get("summary") or "",
                    "meta": meta,
                    "local_path": (existing or {}).get("local_path") or "",
                    "status": status,
                    "error": "" if status == "rate_limited" else str(info.get("error") or status),
                }
                self.stats["repos"] += 1
                return self._save_resource(resource, article_uid)

        full_name = clean_text(str(meta.get("full_name") or f"{owner}/{repo}"))
        safe_owner, safe_repo = full_name.split("/", 1)
        branch = meta.get("default_branch") or "main"
        repo_dir = LIBRARY_DIR / "repos" / safe_filename(safe_owner) / safe_filename(safe_repo)
        metadata_path = repo_dir / "metadata.json"
        readme_path = repo_dir / "README.md"
        zip_path = repo_dir / f"{safe_filename(safe_repo, 60)}.zip"
        readme_text = ""
        if self.settings.get("save_repo_readme", True):
            readme_text = self._fetch_readme(full_name, branch, readme_path)
            if readme_text and readme_path.exists():
                meta["readme_path"] = self._rel(readme_path)
        else:
            existing_readme = meta.get("readme_path")
            if existing_readme and self._exists(existing_readme):
                try:
                    readme_text = (LIBRARY_DIR.parent / existing_readme).read_text(encoding="utf-8", errors="ignore")[:8000]
                except Exception:
                    readme_text = ""

        status = (existing or {}).get("status") or "pending"
        error = (existing or {}).get("error") or ""
        local_rel = (existing or {}).get("local_path") or ""
        zip_rel = str(meta.get("zip_path") or "")
        if zip_rel and self._exists(zip_rel):
            local_rel = zip_rel
            status = "downloaded"
        elif not self.settings.get("download_repos", True):
            status = "metadata"
        elif int(meta.get("size_kb") or 0) > self.max_repo_kb:
            status = "skipped_too_large"
            error = f"仓库约 {int(meta.get('size_kb') or 0)} KB，超过单仓库下载上限"
        else:
            if zip_path.exists() and zip_path.stat().st_size > 1024:
                zip_rel = self._rel(zip_path)
                meta["zip_path"] = zip_rel
                local_rel = zip_rel
                status = "downloaded"
                error = ""
            elif self.budget.take():
                zip_url = f"https://codeload.github.com/{full_name}/zip/refs/heads/{quote(branch, safe='')}"
                result = self._download_pdf(zip_url, zip_path, max_bytes=int(self.max_repo_kb * 1024))
                if result.get("ok"):
                    zip_rel = self._rel(zip_path)
                    meta["zip_path"] = zip_rel
                    local_rel = zip_rel
                    status = "downloaded"
                    error = ""
                    self.stats["downloads"] += 1
                else:
                    status = "skipped_too_large" if result.get("too_large") else "download_error"
                    error = str(result.get("error") or "下载失败")
            else:
                status = "budget"
                error = "本次运行的下载额度已用完，下次运行会继续尝试"

        meta["metadata_path"] = self._rel(metadata_path)
        try:
            atomic_write_json(metadata_path, meta)
        except Exception:
            pass
        if not local_rel or not self._exists(local_rel):
            local_rel = meta.get("metadata_path") or ""
        summary = summarize_repo(
            clean_text(str(meta.get("description") or "")),
            readme_text,
            list(meta.get("topics") or []),
        )
        title = full_name
        resource = {
            "uid": uid,
            "kind": "repo",
            "url": meta.get("html_url") or candidate.get("url") or f"https://github.com/{full_name}",
            "title": title,
            "summary": summary,
            "meta": meta,
            "local_path": local_rel,
            "status": status,
            "error": error,
        }
        self.stats["repos"] += 1
        return self._save_resource(resource, article_uid)

    # ------------------------------------------------------------------
    # PDF / 其他论文页 / 项目主页
    # ------------------------------------------------------------------

    def _handle_pdf(self, candidate: dict[str, Any], article_uid: str) -> dict[str, Any] | None:
        url = candidate.get("url") or ""
        if not url:
            return None
        digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]
        uid = candidate_uid(candidate)
        existing = self.db.get_resource(uid)
        local_rel = (existing or {}).get("local_path") or ""
        if local_rel and not self._exists(local_rel):
            local_rel = ""
        status = (existing or {}).get("status") or "pending"
        error = (existing or {}).get("error") or ""
        title = candidate.get("anchor") or Path(urlparse(url).path).name or "PDF"
        if not local_rel and status != "skipped_too_large":
            if self.budget.take():
                filename = f"{safe_filename(title, 60)}__{digest}.pdf"
                dest = LIBRARY_DIR / "projects" / "pdfs" / filename
                result = self._download_pdf(url, dest)
                if result.get("ok"):
                    local_rel = self._rel(dest)
                    status = "downloaded"
                    error = ""
                    self.stats["downloads"] += 1
                else:
                    status = "skipped_too_large" if result.get("too_large") else "download_error"
                    error = str(result.get("error") or "下载失败")
            else:
                status = "budget"
                error = "本次运行的下载额度已用完，下次运行会继续尝试"
        resource = {
            "uid": uid,
            "kind": "pdf",
            "url": url,
            "title": title,
            "summary": "PDF 文件",
            "meta": {"source": "external-pdf"},
            "local_path": local_rel,
            "status": status,
            "error": error,
        }
        self.stats["pdfs"] += 1
        return self._save_resource(resource, article_uid)

    def _handle_paper(self, candidate: dict[str, Any], article_uid: str) -> dict[str, Any] | None:
        url = candidate.get("url") or ""
        if not url:
            return None
        uid = candidate_uid(candidate)
        existing = self.db.get_resource(uid)
        meta = dict((existing or {}).get("meta") or {})
        title = candidate.get("anchor") or (existing or {}).get("title") or url
        summary = (existing or {}).get("summary") or ""
        source = candidate.get("source") or "paper-index"
        if source == "openreview" and not meta.get("title"):
            try:
                q = parse_qs(urlparse(url).query)
                note_id = (q.get("id") or [""])[0]
                if note_id:
                    self._wait()
                    response = self.session.get(
                        "https://api2.openreview.net/notes",
                        params={"id": note_id},
                        timeout=self.timeout,
                    )
                    if response.status_code == 200:
                        payload = response.json()
                        notes = payload.get("notes") or (payload if isinstance(payload, list) else [])
                        if notes:
                            content = notes[0].get("content") or {}
                            def _value(key: str) -> Any:
                                value = content.get(key)
                                return value.get("value") if isinstance(value, dict) else value
                            title = clean_text(str(_value("title") or title))
                            abstract = clean_text(str(_value("abstract") or ""))
                            if abstract:
                                summary = summarize_abstract(abstract)
                            meta["title"] = title
                            meta["abstract"] = abstract
                            meta["authors"] = _value("authors") or []
                            meta["venue"] = clean_text(str(_value("venue") or _value("venueid") or ""))
                            meta["openreview_url"] = url
            except Exception as exc:
                logger.warning("OpenReview 元数据获取失败 %s", type(exc).__name__)
        meta["source"] = source
        resource = {
            "uid": uid,
            "kind": "paper",
            "url": url,
            "title": title,
            "summary": summary,
            "meta": meta,
            "local_path": (existing or {}).get("local_path") or "",
            "status": "linked",
            "error": "",
        }
        return self._save_resource(resource, article_uid)

    def _handle_project(self, candidate: dict[str, Any], article_uid: str) -> dict[str, Any] | None:
        url = candidate.get("url") or ""
        if not url:
            return None
        uid = candidate_uid(candidate)
        existing = self.db.get_resource(uid)
        host = (urlparse(url).hostname or "").lower()
        anchor = clean_text(candidate.get("anchor") or "")
        if not anchor or anchor.lower().startswith(("http://", "https://")):
            anchor = ""
        title = anchor or (existing or {}).get("title") or host or "项目链接"
        resource = {
            "uid": uid,
            "kind": "project",
            "url": url,
            "title": title,
            "summary": (existing or {}).get("summary") or "",
            "meta": {"host": host, **((existing or {}).get("meta") or {})},
            "local_path": (existing or {}).get("local_path") or "",
            "status": "linked",
            "error": "",
        }
        self.stats["projects"] += 1
        return self._save_resource(resource, article_uid)

    # ------------------------------------------------------------------
    # 对外入口
    # ------------------------------------------------------------------

    def trace(self, candidates: list[dict[str, Any]], article_uid: str) -> list[dict[str, Any]]:
        arxiv_ids: list[str] = []
        for candidate in candidates:
            if candidate.get("kind") == "arxiv" and candidate.get("arxiv_id"):
                if candidate["arxiv_id"] not in arxiv_ids:
                    arxiv_ids.append(candidate["arxiv_id"])
        if arxiv_ids:
            self.arxiv_meta = self._fetch_arxiv_meta(arxiv_ids[:8])
        resources: list[dict[str, Any]] = []
        for candidate in candidates:
            try:
                kind = candidate.get("kind")
                if kind == "arxiv":
                    resource = self._handle_arxiv(candidate, article_uid)
                elif kind == "repo":
                    resource = self._handle_repo(candidate, article_uid)
                elif kind == "pdf":
                    resource = self._handle_pdf(candidate, article_uid)
                elif kind == "paper":
                    resource = self._handle_paper(candidate, article_uid)
                elif kind == "project":
                    resource = self._handle_project(candidate, article_uid)
                else:
                    resource = None
                if resource:
                    resources.append(resource)
            except Exception as exc:
                logger.warning("追踪候选链接失败 %s", type(exc).__name__)
        return resources
