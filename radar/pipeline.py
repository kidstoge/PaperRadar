from __future__ import annotations

import logging
import queue
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from datetime import timedelta
from pathlib import Path
from typing import Any

from .config import (
    Account,
    LIBRARY_DIR,
    ROOT,
    digest_settings,
    fetch_settings,
    load_accounts,
    load_global_config,
)
from .db import Database
from .health import LABELS, failure_code, summarize_run
from .extract import analyze_relevance, classify_url, extract_candidates, summarize_article
from .llm import LLMClient, classify_titles, summarize_article_with_llm
from .sources import (
    ArticleBlockedError,
    ArticleFetchError,
    fetch_article_content,
    fetch_rss_article_if_needed,
    is_wechat_article_url,
    rss_entries,
    weread_entries,
)
from .trace import TraceLimits, Tracer, candidate_uid, preview_resource
from .util import (
    RateLimiter,
    atomic_write_text,
    clean_text,
    date_compact,
    html_to_text,
    iso_now,
    local_now,
    make_session,
    rel_path,
    truncate,
    url_hash,
)
from .weread import (
    CredentialStore,
    SeenStore,
    WeReadAuthError,
    WeReadClient,
    WeReadError,
    WeReadRiskError,
)

logger = logging.getLogger(__name__)


class Pipeline:
    def __init__(self, *, db: Database | None = None, settings: dict[str, Any] | None = None):
        self.db = db or Database()
        self.settings = settings or fetch_settings()
        self.digest_settings = digest_settings()
        self.accounts = load_accounts()
        self.article_rate = RateLimiter(float(self.settings.get("article_min_interval_seconds") or 1.5))
        self.weread_store = CredentialStore()
        self.weread_seen_store = SeenStore()
        self.weread_seen = self.weread_seen_store.load()
        self._weread_seen_dirty = False
        self.weread_client: WeReadClient | None = None
        self.weread_failed_reason = ""
        self._thread_local = threading.local()
        self._init_weread_client()

    def _init_weread_client(self, *, refresh: bool = False) -> None:
        creds = self.weread_store.load()
        if not creds:
            self.weread_client = None
            self.weread_failed_reason = "未扫码登录微信读书"
            return
        if refresh:
            try:
                from .weread import WeReadAuthClient

                creds = WeReadAuthClient().refresh(creds)
                self.weread_store.save(creds)
            except Exception as exc:
                self.weread_client = None
                self.weread_failed_reason = "微信读书登录已失效，请重新扫码"
                return
        try:
            self.weread_client = WeReadClient(
                creds,
                min_interval=float(self.settings.get("weread_min_interval_seconds") or 0.9),
                timeout=float(self.settings.get("timeout_seconds") or 25),
            )
            # 旧移动端目录接口已下线属于稳定事实，跨运行记住后不再重复探测
            self.weread_client._chapters_deprecated = bool(self.weread_seen.get("chapters_deprecated"))
        except Exception as exc:
            self.weread_client = None
            self.weread_failed_reason = "微信读书登录信息不可用"

    def _known_weread_indexes(self, accounts: list[Account]) -> dict[str, dict[str, dict[str, Any]]]:
        seen_accounts = self.weread_seen.get("accounts")
        if not isinstance(seen_accounts, dict):
            seen_accounts = {}
        indexes: dict[str, dict[str, dict[str, Any]]] = {}
        for account in accounts:
            if account.provider != "weread" or not account.weread_book_id:
                continue
            index = dict(self.db.source_entry_index(account.id))
            seen = seen_accounts.get(account.id)
            if isinstance(seen, dict):
                review_id = str(seen.get("review_id") or "")
                if review_id and review_id not in index:
                    index[review_id] = {
                        "url": str(seen.get("url") or ""),
                        "title": str(seen.get("title") or ""),
                        "published_at": seen.get("published_at") or "",
                    }
            indexes[account.id] = index
        return indexes

    def _remember_weread_cover(self, account: Account) -> None:
        client = self.weread_client
        if not client or not account.weread_book_id:
            return
        article = getattr(client, "last_cover_by_book", {}).get(account.weread_book_id)
        if isinstance(article, dict) and article.get("review_id"):
            accounts = self.weread_seen.setdefault("accounts", {})
            if not isinstance(accounts, dict):
                accounts = {}
                self.weread_seen["accounts"] = accounts
            entry = {
                "review_id": str(article.get("review_id") or ""),
                "url": str(article.get("url") or ""),
                "title": str(article.get("title") or ""),
                "published_at": article.get("published_at") or 0,
            }
            if accounts.get(account.id) != entry:
                accounts[account.id] = entry
                self._weread_seen_dirty = True
        if getattr(client, "_chapters_deprecated", False) and not self.weread_seen.get("chapters_deprecated"):
            self.weread_seen["chapters_deprecated"] = True
            self._weread_seen_dirty = True

    def _persist_weread_seen(self) -> None:
        if not self._weread_seen_dirty:
            return
        try:
            self.weread_seen_store.save(self.weread_seen)
            self._weread_seen_dirty = False
        except Exception:
            pass

    # ------------------------------------------------------------------
    # 抓取条目
    # ------------------------------------------------------------------

    def _rss_session(self, ua: str):
        """每个抓取线程复用各自的 Session，减少重复建连。"""
        local = self._thread_local
        session = getattr(local, "rss_session", None)
        if session is None:
            session = make_session(ua)
            local.rss_session = session
        return session

    def _collect_account(
        self,
        account: Account,
        *,
        since,
        initial_since,
        use_initial_for_new: bool,
        source_counts: dict[str, int],
        results: dict[str, dict[str, Any]],
        errors_map: dict[str, str],
        known_entries: dict[str, dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        row = results[account.id]
        refreshed = False
        try:
            account_since = since
            if use_initial_for_new and initial_since is not None and source_counts.get(account.id, 0) == 0:
                account_since = initial_since
            if account.provider == "rss":
                timeout = float(self.settings.get("timeout_seconds") or 25)
                ua = str(self.settings.get("user_agent") or "Mozilla/5.0")
                entries = rss_entries(
                    account,
                    account_since,
                    timeout=timeout,
                    ua=ua,
                    session=self._rss_session(ua),
                )
            elif account.provider == "weread":
                if not account.weread_book_id:
                    row["status"] = "unbound"
                    raise WeReadError("尚未绑定公众号 ID")
                if not self.weread_client:
                    row["status"] = failure_code(self.weread_failed_reason)
                    raise WeReadError(self.weread_failed_reason or "微信读书未登录")
                try:
                    if known_entries:
                        entries = weread_entries(
                            account, self.weread_client, account_since, known_entries=known_entries
                        )
                    else:
                        entries = weread_entries(account, self.weread_client, account_since)
                except WeReadAuthError:
                    # 登录态失效时续期一次，并重试当前公众号，避免第一个源被误判为未登录
                    refreshed = True
                    self._init_weread_client(refresh=True)
                    if not self.weread_client:
                        raise
                    if known_entries:
                        entries = weread_entries(
                            account, self.weread_client, account_since, known_entries=known_entries
                        )
                    else:
                        entries = weread_entries(account, self.weread_client, account_since)
                self._remember_weread_cover(account)
            else:
                raise RuntimeError(f"不支持的 provider: {account.provider}")
            row.update(status="ok" if entries else "empty", entries=len(entries))
            logger.info("源 %s 取到 %d 条（过滤后）", account.name, len(entries))
            return entries
        except WeReadAuthError:
            row["status"] = "login"
            if not refreshed:
                self._init_weread_client(refresh=True)
        except WeReadRiskError:
            row["status"] = "limited"
            self.weread_failed_reason = "微信读书触发限频/风控，本次运行不再请求该接口，请稍后再试"
            self.weread_client = None
        except Exception as exc:
            if row["status"] == "failed":
                row["status"] = failure_code(str(exc))
        reason = LABELS[row["status"]]
        logger.warning("抓取源 %s: %s", account.name, reason)
        errors_map[account.id] = reason
        return []

    def _start_collection(
        self,
        since,
        accounts: list[Account],
        *,
        initial_since=None,
        use_initial_for_new: bool = False,
    ):
        """并行抓取各源：RSS 小并发，微信读书保持单线程限速；完成一个源就投递一个事件。"""
        results: dict[str, dict[str, Any]] = {
            a.id: {"name": a.name, "status": "failed", "entries": 0, "processed": 0} for a in accounts
        }
        errors_map: dict[str, str] = {}
        source_counts = self.db.source_counts() if use_initial_for_new else {}
        known_indexes = self._known_weread_indexes(accounts)
        events: "queue.Queue[tuple[str, list[dict[str, Any]]] | Future | None]" = queue.Queue()
        rss_accounts = [a for a in accounts if a.provider == "rss"]
        weread_chain = [a for a in accounts if a.provider != "rss"]

        def run_one(account: Account) -> None:
            entries = self._collect_account(
                account,
                since=since,
                initial_since=initial_since,
                use_initial_for_new=use_initial_for_new,
                source_counts=source_counts,
                results=results,
                errors_map=errors_map,
                known_entries=known_indexes.get(account.id),
            )
            events.put((account.id, entries))

        executor = (
            ThreadPoolExecutor(max_workers=max(1, min(4, len(rss_accounts))), thread_name_prefix="radar-rss")
            if rss_accounts
            else None
        )
        futures = [executor.submit(run_one, a) for a in rss_accounts] if executor else []
        weread_thread = None
        if weread_chain:
            def run_weread_chain() -> None:
                for account in weread_chain:
                    run_one(account)

            weread_thread = threading.Thread(target=run_weread_chain, name="radar-weread", daemon=True)
            weread_thread.start()

        def watchdog() -> None:
            try:
                for future in futures:
                    try:
                        future.result()
                    except Exception:
                        logger.warning("RSS 抓取任务异常")
                if weread_thread is not None:
                    weread_thread.join()
            finally:
                events.put(None)

        threading.Thread(target=watchdog, name="radar-watchdog", daemon=True).start()
        return events, results, errors_map, executor

    def _collect_entries(
        self,
        since,
        accounts: list[Account],
        *,
        initial_since=None,
        use_initial_for_new: bool = False,
    ) -> tuple[list[dict[str, Any]], list[dict[str, str]], dict[str, dict[str, Any]]]:
        """同步收集全部源（保留旧接口，供非流式调用/测试使用）。"""
        results = {
            a.id: {"name": a.name, "status": "failed", "entries": 0, "processed": 0} for a in accounts
        }
        errors_map: dict[str, str] = {}
        grouped: dict[str, list[dict[str, Any]]] = {}
        source_counts = self.db.source_counts() if use_initial_for_new else {}
        known_indexes = self._known_weread_indexes(accounts)
        for account in accounts:
            grouped[account.id] = self._collect_account(
                account,
                since=since,
                initial_since=initial_since,
                use_initial_for_new=use_initial_for_new,
                source_counts=source_counts,
                results=results,
                errors_map=errors_map,
                known_entries=known_indexes.get(account.id),
            )

        # 按源轮转，保证每个源都有机会被处理
        for account_id in grouped:
            grouped[account_id].sort(key=lambda item: item["published_at"], reverse=True)
        selected: list[dict[str, Any]] = []
        limit = int(self.settings.get("max_articles_per_run") or 80)
        while len(selected) < limit:
            progressed = False
            for account in accounts:
                bucket = grouped.get(account.id)
                if bucket:
                    selected.append(bucket.pop(0))
                    progressed = True
                    if len(selected) >= limit:
                        break
            if not progressed:
                break
        errors = [{"source": a.name, "error": errors_map[a.id]} for a in accounts if a.id in errors_map]
        return selected, errors, results

    # ------------------------------------------------------------------
    # 单篇文章
    # ------------------------------------------------------------------

    def _save_article_snapshot(self, uid: str, digest_date: str, html: str) -> str:
        if not html:
            return ""
        path = LIBRARY_DIR / "articles" / digest_date / f"{uid}.html"
        try:
            atomic_write_text(path, html)
            return rel_path(path)
        except Exception:
            return ""

    def _process_entry(
        self,
        entry: dict[str, Any],
        account: Account,
        *,
        run_downloads: bool = True,
    ) -> dict[str, Any]:
        uid = entry["uid"]
        digest_date = local_now().strftime("%Y-%m-%d")
        title = clean_text(entry.get("title") or "")
        feed_summary = clean_text(entry.get("summary") or "")
        content_html = entry.get("content_html") or ""
        error = ""
        status = "ok"
        fetch_url = entry.get("fetch_url") or entry.get("url") or ""
        provider = entry.get("provider") or account.provider

        if provider == "weread":
            if not fetch_url and entry.get("review_id") and self.weread_client:
                try:
                    fetch_url = self.weread_client.resolve_article_url(entry["review_id"])
                except Exception as exc:
                    logger.warning("解析文章链接失败 %s", type(exc).__name__)
            if fetch_url and is_wechat_article_url(fetch_url):
                self.article_rate.wait()
                try:
                    fetched = fetch_article_content(
                        fetch_url,
                        timeout=float(self.settings.get("timeout_seconds") or 25),
                        ua=str(self.settings.get("user_agent") or "Mozilla/5.0"),
                    )
                    content_html = fetched.get("html") or ""
                    if not title:
                        title = fetched.get("title") or ""
                    if not fetch_url:
                        fetch_url = fetched.get("url") or fetch_url
                except ArticleBlockedError:
                    status = "content_blocked"
                    error = "正文访问受限，请稍后再试"
                except ArticleFetchError:
                    status = "content_unavailable"
                    error = "正文获取失败，请稍后检查源状态"
                except Exception:
                    status = "content_error"
                    error = "正文获取失败，请稍后检查源状态"
            elif not fetch_url:
                status = "missing_url"
                error = "微信读书条目缺少文章链接"
        elif provider == "rss":
            if len(content_html) < 500:
                fetch_rss_article_if_needed(
                    entry,
                    timeout=float(self.settings.get("timeout_seconds") or 25),
                    ua=str(self.settings.get("user_agent") or "Mozilla/5.0"),
                )
                content_html = entry.get("content_html") or content_html

        article_text = html_to_text(content_html) if content_html else ""
        if not article_text:
            article_text = feed_summary
        candidate_text = article_text or feed_summary
        candidates = extract_candidates(content_html or "", candidate_text, max_projects=3)
        analysis = analyze_relevance(account, title, feed_summary, article_text, candidates)
        score = float(analysis["score"])
        qualifies = bool(analysis["qualifies"])
        top_venue = analysis.get("top_venue") or ""
        tags = list(analysis.get("tags") or [])
        summary = summarize_article(title, feed_summary, article_text)

        content_path = self._save_article_snapshot(uid, digest_date, content_html)
        article = {
            "uid": uid,
            "source_id": account.id,
            "source_name": account.name,
            "category": account.category,
            "title": title,
            "url": entry.get("url") or fetch_url,
            "summary": summary,
            "summary_source": "heuristic",
            "article_text": truncate(article_text, 25000),
            "content_path": content_path,
            "published_at": entry["published_at"].isoformat(timespec="seconds") if entry.get("published_at") else "",
            "first_seen_at": iso_now(),
            "digest_date": digest_date,
            "score": score,
            "qualifies": qualifies,
            "top_venue": top_venue,
            "tags": tags,
            "status": status,
            "error": error,
            "entry_id": str(entry.get("entry_id") or ""),
            "raw": {
                "provider": provider,
                "weread_book_id": account.weread_book_id,
                "feed_summary": feed_summary,
                "fetch_url": fetch_url,
            },
        }
        selected = self._select_candidates(candidates) if qualifies and run_downloads else []
        self.db.insert_article(article, previews=map(preview_resource, selected))

        return {
            "uid": uid,
            "title": title,
            "qualifies": qualifies,
            "score": score,
            "resources": len(selected),
            "candidates": selected,
            "status": status,
            "error": error,
            "tags": tags,
        }

    def _select_candidates(self, candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
        kind_set = {c.get("kind") for c in candidates}
        has_strong = bool(kind_set & {"arxiv", "repo", "paper"})
        limits = {"arxiv": 3, "repo": 3, "paper": 2, "pdf": 2, "project": 2}
        max_links = int(self.settings.get("max_links_per_article") or 8)
        counts: Counter[str] = Counter()
        selected: list[dict[str, Any]] = []
        for cand in candidates:
            kind = cand.get("kind") or ""
            if kind == "project" and not has_strong:
                continue
            if counts[kind] >= limits.get(kind, 1):
                continue
            selected.append(cand)
            counts[kind] += 1
            if len(selected) >= max_links:
                break
        return selected

    def _resource_jobs(self, fresh: dict[str, list[dict[str, Any]]], stats: dict[str, Any]):
        # 按资源去重，优先新文章。未完成的链接已入库，重启后不依赖正文快照。
        jobs = {}
        for uid, candidates in fresh.items():
            for candidate in candidates:
                key = candidate_uid(candidate)
                resource = self.db.get_resource(key) or {}
                if resource.get("status") == "downloaded" and Tracer._exists(resource.get("local_path")):
                    continue
                jobs.setdefault(key, (uid, candidate))
        retried = set()
        for resource in self.db.pending_resources(limit=24, exclude=set(jobs)):
            candidate = classify_url(resource["url"], resource["title"] or "")
            if not candidate or candidate_uid(candidate) != resource["uid"]:
                continue
            uid = resource["article_uid"]
            retried.add(uid)
            jobs[resource["uid"]] = (uid, candidate)
        stats["pending_retried"] = len(retried)
        return list(jobs.values())

    def _trace_resources(self, jobs, report) -> int:
        limits = TraceLimits(self.settings)

        # 每个线程复用自己的连接池，避免多个线程同时修改 Session。
        workers = []
        local = threading.local()

        def trace_one(job):
            uid, candidate = job
            if not hasattr(local, "tracer"):
                local.tracer = Tracer(self.db, self.settings, limits)
                workers.append(local.tracer)
            tracer = local.tracer
            before = tracer.stats["downloads"]
            tracer.trace([candidate], uid)
            return tracer.stats["downloads"] - before

        downloads = 0
        try:
            with ThreadPoolExecutor(max_workers=3, thread_name_prefix="radar-resource") as pool:
                futures = [pool.submit(trace_one, job) for job in jobs]
                for done, future in enumerate(as_completed(futures), 1):
                    try:
                        downloads += future.result()
                    except Exception as exc:
                        logger.warning("资源处理失败 %s", type(exc).__name__)
                    report(done, downloads)
        finally:
            for tracer in workers:
                tracer.session.close()
        return downloads

    def _update_venues(self, article_uids) -> None:
        # 等 AI 摘要写入后再补充会议标签，避免并发覆盖。
        for uid in article_uids:
            article = self.db.get_article(uid)
            if not article or article["top_venue"]:
                continue
            for resource in self.db.get_resources(uid):
                venue = resource["meta"].get("venue")
                if venue:
                    tags = list(dict.fromkeys([*article["tags"], venue]))
                    self.db.update_article(uid, top_venue=venue, tags=tags)
                    break

    # ------------------------------------------------------------------
    # LLM 摘要
    # ------------------------------------------------------------------

    def _apply_llm_summaries(self, digest_date: str, *, on_classified=None) -> dict[str, Any]:
        result = {"enabled": False, "calls": 0, "updated": 0, "failed": 0}
        client = LLMClient()
        if not client.is_ready():
            return result
        result["enabled"] = True
        settings = client.settings
        max_calls = int(settings.max_calls_per_run or 0)
        if max_calls <= 0:
            return result
        from .digest import select_digest_articles

        articles = select_digest_articles(digest_date, self.db)
        unclassified = [a for a in articles if not a["raw"].get("title_class")]
        result["classified"] = 0
        for start in range(0, len(unclassified), 20):
            if result["calls"] >= max_calls:
                break
            batch = unclassified[start:start + 20]
            result["calls"] += 1
            try:
                labels = classify_titles(client, [a["title"] for a in batch])
            except Exception as exc:
                logger.warning("标题分类失败 %s", type(exc).__name__)
                labels = {}
            if len(labels) != len(batch):
                result["failed"] += 1
            for index, label in labels.items():
                article = batch[index]
                self.db.update_article(article["uid"], raw={**article["raw"], "title_class": label})
                if label != "unknown":
                    result["classified"] += 1

        if on_classified and result["classified"]:
            on_classified()
        remaining = max_calls - result["calls"]
        if not remaining:
            return result
        candidates = self.db.list_articles(
            digest_date=digest_date, qualifies=True, limit=max_calls,
            min_score=float(self.digest_settings.get("min_score") or 0),
        )
        pending = [a for a in candidates if a.get("summary_source") != "ai"][:remaining]
        result["calls"] += len(pending)
        if not pending:
            return result

        def summarize_one(article: dict[str, Any]) -> dict[str, Any] | None:
            # 每个任务使用独立客户端会话，避免并发共享 requests.Session
            local_client = LLMClient()
            resources = self.db.get_resources(article["uid"])
            try:
                return summarize_article_with_llm(
                    title=article.get("title") or "",
                    feed_summary=str((article.get("raw") or {}).get("feed_summary") or ""),
                    article_text=article.get("article_text") or "",
                    resources=resources,
                    client=local_client,
                )
            except Exception as exc:
                logger.warning("LLM 摘要失败 %s", type(exc).__name__)
                return None

        workers = max(1, min(4, len(pending)))
        if workers == 1:
            generated_list = [summarize_one(pending[0])]
        else:
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="radar-llm") as pool:
                generated_list = list(pool.map(summarize_one, pending))

        for article, generated in zip(pending, generated_list):
            if not generated:
                result["failed"] += 1
                continue
            old_tags = list(article.get("tags") or [])
            new_tags = [t for t in (generated.get("tags") or []) if t not in old_tags]
            tags = list(dict.fromkeys([*old_tags, *new_tags]))[:8]
            self.db.update_article(
                article["uid"],
                summary=generated["summary"],
                summary_source="ai",
                tags=tags,
            )
            result["updated"] += 1
        return result

    # ------------------------------------------------------------------
    # 入口
    # ------------------------------------------------------------------

    def run(
        self,
        *,
        days: float | None = None,
        only: set[str] | None = None,
        no_downloads: bool = False,
        limit_articles: int | None = None,
        use_llm: bool = True,
    ) -> dict[str, Any]:
        with self.db.run_lock() as acquired:
            if not acquired:
                raise RuntimeError("已有抓取任务正在运行")
            self.db.interrupt_abandoned_runs()
            return self._run(days, only, no_downloads, limit_articles, use_llm)

    def _run(self, days, only, no_downloads, limit_articles, use_llm) -> dict[str, Any]:
        started = time.monotonic()
        run_id = self.db.start_run()
        stats: dict[str, Any] = {
            "started_at": iso_now(),
            "sources": 0,
            "entries": 0,
            "processed": 0,
            "qualified": 0,
            "skipped_existing": 0,
            "resource_counts": {},
            "source_errors": [],
            "llm": {},
            "downloads": 0,
            "digest_date": "",
            "digest_files": [],
            "pending_retried": 0,
        }
        try:
            accounts = [a for a in self.accounts if a.enabled and (only is None or a.id in only)]
            if not accounts:
                raise RuntimeError("没有启用中的公众号源")
            stats["sources"] = len(accounts)

            if days is not None:
                hours = float(days) * 24.0
                use_initial_for_new = False
            elif self.db.count_articles() == 0:
                hours = float(self.settings.get("initial_lookback_hours") or 168)
                use_initial_for_new = True
            else:
                hours = float(self.settings.get("lookback_hours") or 48)
                use_initial_for_new = True
            since = local_now() - timedelta(hours=hours)
            initial_since = local_now() - timedelta(hours=float(self.settings.get("initial_lookback_hours") or 168))
            stats["since"] = since.isoformat(timespec="seconds")

            fresh = {}
            events, results, errors_map, executor = self._start_collection(
                since,
                accounts,
                initial_since=initial_since,
                use_initial_for_new=use_initial_for_new,
            )
            stats["source_results"] = results
            article_errors: list[dict[str, str]] = []
            max_selected = max(0, int(self.settings.get("max_articles_per_run") or 80))
            capacity = max_selected
            if limit_articles is not None:
                capacity = min(capacity, max(0, int(limit_articles)))
            selected_count = 0
            current_uid_set: set[str] = set()
            accounts_by_id = {a.id: a for a in accounts}
            pending = {}
            collecting = True
            try:
                # 独立队列让 RSS 不必等待微信正文。微信正文仍严格单线程且限速。
                with ThreadPoolExecutor(1, thread_name_prefix="radar-wechat-article") as wechat, \
                        ThreadPoolExecutor(3, thread_name_prefix="radar-rss-article") as rss:
                    while collecting or pending:
                        event = events.get()
                        if event is None:
                            collecting = False
                            continue
                        if isinstance(event, tuple):
                            account_id, entries = event
                            account = accounts_by_id[account_id]
                            stats["entries"] += len(entries)
                            entries.sort(key=lambda x: x.get("published_at") or 0, reverse=True)
                            for entry in entries:
                                if selected_count >= capacity:
                                    break
                                uid = entry.get("uid")
                                if not uid:
                                    continue
                                if uid in current_uid_set or self.db.has_article(uid):
                                    stats["skipped_existing"] += 1
                                    continue
                                selected_count += 1
                                current_uid_set.add(uid)
                                provider = entry.get("provider") or account.provider
                                pool = wechat if provider == "weread" else rss
                                future = pool.submit(self._process_entry, entry, account,
                                                     run_downloads=not no_downloads)
                                pending[future] = (uid, account, entry)
                                future.add_done_callback(events.put)
                            continue

                        uid, account, entry = pending.pop(event)
                        row = results[account.id]
                        try:
                            outcome = event.result()
                        except Exception as exc:
                            row["status"] = "partial"
                            logger.warning("处理文章失败 %s %s", account.name, type(exc).__name__)
                            article_errors.append({"source": account.name, "error": "文章处理失败"})
                            continue
                        row["processed"] += 1
                        if outcome.get("status") == "content_blocked":
                            row["status"] = "blocked"
                        elif outcome.get("status") != "ok" and row["status"] == "ok":
                            row["status"] = "content"
                        stats["processed"] += 1
                        if outcome.get("qualifies"):
                            stats["qualified"] += 1
                            fresh[uid] = outcome.get("candidates", [])
                            if outcome["score"] >= float(self.digest_settings.get("min_score") or 0):
                                stats.setdefault("preview_seconds", round(time.monotonic() - started, 1))
                                self.db.update_progress(run_id, {
                                    "phase": "collecting", "qualified": stats["qualified"],
                                    "preview_seconds": stats["preview_seconds"],
                                })
                        logger.info(
                            "[%d] %s | %s | 相关=%s 分数=%s 资源=%d",
                            stats["processed"], entry.get("source_name"), entry.get("title", "")[:60],
                            outcome.get("qualifies"), outcome.get("score"), outcome.get("resources", 0),
                        )
            finally:
                if executor is not None:
                    executor.shutdown(wait=True)
            self._persist_weread_seen()
            source_errors = [{"source": a.name, "error": errors_map[a.id]} for a in accounts if a.id in errors_map]
            stats["source_errors"] = source_errors + article_errors
            for row in results.values():
                if row["status"] == "ok" and not row["processed"]:
                    row["status"] = "empty"
            from .digest import generate_digest_for_date

            digest_date = local_now().strftime("%Y-%m-%d")
            stats["digest_date"] = digest_date
            progress = {k: stats[k] for k in ("digest_date", "preview_seconds", "processed", "qualified") if k in stats}
            progress.update(phase="preview", resource_done=0, resource_total=0, downloads=0)
            self.db.update_progress(run_id, progress)
            jobs = [] if no_downloads else self._resource_jobs(fresh, stats)
            progress["resource_total"] = len(jobs)

            progress_lock = threading.Lock()

            def report(**changes) -> None:
                with progress_lock:
                    progress.update(changes)
                    self.db.update_progress(run_id, progress)

            report()
            with ThreadPoolExecutor(max_workers=1, thread_name_prefix="radar-files") as pool:
                files = pool.submit(self._trace_resources, jobs,
                                    lambda done, count: report(resource_done=done, downloads=count))
                if use_llm:
                    stats["llm"] = self._apply_llm_summaries(
                        digest_date, on_classified=lambda: report(phase="classified")
                    )
                    if stats["llm"]["updated"]:
                        report(phase="summarized")
                stats["downloads"] = files.result()
            self._update_venues(set(fresh) | {uid for uid, _ in jobs})
            stats["outcome"] = summarize_run(stats)["outcome"]
            stats["resource_counts"] = self.db.resource_counts()
            digest_result = generate_digest_for_date(digest_date, self.db)
            stats["digest_files"] = digest_result.get("files", [])
            stats["finished_at"] = iso_now()
            stats["elapsed_seconds"] = round(time.monotonic() - started, 1)
            self.db.finish_run(run_id, stats["outcome"], stats)
            return stats
        except Exception as exc:
            stats["finished_at"] = iso_now()
            stats["elapsed_seconds"] = round(time.monotonic() - started, 1)
            stats["error"] = "运行异常：" + type(exc).__name__
            self.db.finish_run(run_id, "failed", stats, message=stats["error"])
            raise
