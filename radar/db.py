from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable

from .config import CATEGORY_ORDER, DATA_DIR, ensure_dirs
from .util import iso_now, local_now


class Database:
    def __init__(self, path: Path | None = None):
        ensure_dirs()
        self.path = Path(path) if path else DATA_DIR / "radar.db"
        self.init_schema()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS articles (
                    uid TEXT PRIMARY KEY,
                    source_id TEXT NOT NULL,
                    source_name TEXT NOT NULL,
                    category TEXT NOT NULL,
                    title TEXT NOT NULL,
                    url TEXT,
                    summary TEXT,
                    summary_source TEXT NOT NULL DEFAULT 'heuristic',
                    article_text TEXT,
                    content_path TEXT,
                    published_at TEXT,
                    first_seen_at TEXT NOT NULL,
                    digest_date TEXT NOT NULL,
                    score REAL NOT NULL DEFAULT 0,
                    qualifies INTEGER NOT NULL DEFAULT 0,
                    top_venue TEXT,
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT 'ok',
                    error TEXT,
                    entry_id TEXT,
                    raw_json TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_articles_date ON articles(digest_date);
                CREATE INDEX IF NOT EXISTS idx_articles_source ON articles(source_id);
                CREATE INDEX IF NOT EXISTS idx_articles_qualify ON articles(qualifies, digest_date, score);

                CREATE TABLE IF NOT EXISTS resources (
                    uid TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    url TEXT NOT NULL,
                    title TEXT,
                    summary TEXT,
                    meta_json TEXT NOT NULL DEFAULT '{}',
                    local_path TEXT,
                    status TEXT,
                    error TEXT,
                    fetched_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_resources_kind ON resources(kind);

                CREATE TABLE IF NOT EXISTS article_resources (
                    article_uid TEXT NOT NULL,
                    resource_uid TEXT NOT NULL,
                    PRIMARY KEY (article_uid, resource_uid),
                    FOREIGN KEY (article_uid) REFERENCES articles(uid) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    started_at TEXT,
                    finished_at TEXT,
                    status TEXT,
                    message TEXT,
                    stats_json TEXT
                );
                """
            )
            # 兼容旧版本数据库
            columns = {row[1] for row in conn.execute("PRAGMA table_info(articles)").fetchall()}
            if "summary_source" not in columns:
                conn.execute(
                    "ALTER TABLE articles ADD COLUMN summary_source TEXT NOT NULL DEFAULT 'heuristic'"
                )

    # ------------------------------------------------------------------
    # articles
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_article(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        data = dict(row)
        try:
            data["tags"] = json.loads(data.get("tags_json") or "[]")
        except Exception:
            data["tags"] = []
        data["qualifies"] = bool(data.get("qualifies"))
        try:
            data["raw"] = json.loads(data.get("raw_json") or "{}")
        except Exception:
            data["raw"] = {}
        return data

    def has_article(self, uid: str) -> bool:
        with self.connect() as conn:
            row = conn.execute("SELECT 1 FROM articles WHERE uid = ?", (uid,)).fetchone()
            return row is not None

    def insert_article(self, article: dict[str, Any], *, previews: Iterable[dict[str, Any]] = ()) -> None:
        fields = {
            "uid": article["uid"],
            "source_id": article.get("source_id", ""),
            "source_name": article.get("source_name", ""),
            "category": article.get("category", "ai"),
            "title": article.get("title", ""),
            "url": article.get("url", ""),
            "summary": article.get("summary", ""),
            "summary_source": article.get("summary_source", "heuristic"),
            "article_text": article.get("article_text", ""),
            "content_path": article.get("content_path", ""),
            "published_at": article.get("published_at", ""),
            "first_seen_at": article.get("first_seen_at") or iso_now(),
            "digest_date": article.get("digest_date") or local_now().strftime("%Y-%m-%d"),
            "score": float(article.get("score") or 0),
            "qualifies": 1 if article.get("qualifies") else 0,
            "top_venue": article.get("top_venue", ""),
            "tags_json": json.dumps(article.get("tags", []), ensure_ascii=False),
            "status": article.get("status", "ok"),
            "error": article.get("error", ""),
            "entry_id": article.get("entry_id", ""),
            "raw_json": json.dumps(article.get("raw") or {}, ensure_ascii=False),
        }
        columns = ", ".join(fields)
        placeholders = ", ".join("?" for _ in fields)
        with self.connect() as conn:
            conn.execute(
                f"INSERT OR REPLACE INTO articles ({columns}) VALUES ({placeholders})",
                list(fields.values()),
            )

            # 文章与链接一同提交。重复推荐只添加关联，保留已下载文件和元数据。
            for resource in previews:
                conn.execute(
                    "INSERT OR IGNORE INTO resources (uid, kind, url, title, status, fetched_at) "
                    "VALUES (?, ?, ?, ?, 'pending', ?)",
                    (resource["uid"], resource["kind"], resource["url"], resource["title"], iso_now()),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO article_resources (article_uid, resource_uid) VALUES (?, ?)",
                    (article["uid"], resource["uid"]),
                )

    def update_article(self, uid: str, **fields: Any) -> None:
        allowed = {
            "title", "summary", "article_text", "content_path", "published_at",
            "score", "qualifies", "top_venue", "status", "error", "tags",
            "url", "digest_date", "source_name", "category", "raw", "summary_source",
        }
        updates: list[str] = []
        values: list[Any] = []
        for key, value in fields.items():
            if key not in allowed:
                continue
            if key == "qualifies":
                value = 1 if value else 0
            elif key == "tags":
                key = "tags_json"
                value = json.dumps(value or [], ensure_ascii=False)
            elif key == "raw":
                key = "raw_json"
                value = json.dumps(value or {}, ensure_ascii=False)
            updates.append(f"{key} = ?")
            values.append(value)
        if not updates:
            return
        values.append(uid)
        with self.connect() as conn:
            conn.execute(f"UPDATE articles SET {', '.join(updates)} WHERE uid = ?", values)

    def get_article(self, uid: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM articles WHERE uid = ?", (uid,)).fetchone()
            return self._row_to_article(row)

    def count_articles(self) -> int:
        with self.connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0])

    def count_qualifying(self, digest_date: str | None = None) -> int:
        sql = "SELECT COUNT(*) FROM articles WHERE qualifies = 1"
        params: list[Any] = []
        if digest_date:
            sql += " AND digest_date = ?"
            params.append(digest_date)
        with self.connect() as conn:
            return int(conn.execute(sql, params).fetchone()[0])

    def list_articles(
        self,
        *,
        digest_date: str | None = None,
        qualifies: bool | None = True,
        category: str | None = None,
        query: str | None = None,
        limit: int | None = None,
        offset: int = 0,
        min_score: float | None = None,
        include_all_dates: bool = False,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM articles WHERE 1=1"
        params: list[Any] = []
        if not include_all_dates and digest_date:
            sql += " AND digest_date = ?"
            params.append(digest_date)
        if qualifies is not None:
            sql += " AND qualifies = ?"
            params.append(1 if qualifies else 0)
        if category:
            sql += " AND category = ?"
            params.append(category)
        if query:
            sql += " AND (title LIKE ? OR summary LIKE ? OR article_text LIKE ?)"
            like = f"%{query}%"
            params.extend([like, like, like])
        if min_score is not None:
            sql += " AND score >= ?"
            params.append(float(min_score))
        category_order = " ".join(
            f"WHEN '{c}' THEN {i}" for i, c in enumerate(CATEGORY_ORDER)
        )
        sql += f" ORDER BY CASE category {category_order} ELSE 99 END, score DESC, published_at DESC"
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            params.extend([int(limit), int(offset)])
        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [self._row_to_article(row) for row in rows if row]

    def article_index(self, date: str) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT uid, title, source_name, url FROM articles WHERE digest_date=? "
                "ORDER BY published_at DESC, first_seen_at DESC", (date,)
            )
            return [dict(row) for row in rows]

    def source_wechat_urls(self) -> dict[str, str]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT source_id, url FROM articles WHERE url LIKE 'https://mp.weixin.qq.com/%__biz=%' "
                "ORDER BY first_seen_at"
            )
            return {row["source_id"]: row["url"] for row in rows}

    def digest_dates(self, limit: int = 60) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT digest_date, COUNT(*) AS total,
                       SUM(CASE WHEN qualifies = 1 THEN 1 ELSE 0 END) AS qualified
                FROM articles GROUP BY digest_date ORDER BY digest_date DESC LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(row) for row in rows]

    def latest_digest_date(self) -> str | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT digest_date FROM articles WHERE qualifies = 1 ORDER BY digest_date DESC LIMIT 1"
            ).fetchone()
            return row[0] if row else None

    def source_counts(self) -> dict[str, int]:
        with self.connect() as conn:
            rows = conn.execute("SELECT source_id, COUNT(*) FROM articles GROUP BY source_id").fetchall()
            return {row[0]: int(row[1]) for row in rows}

    def source_entry_index(self, source_id: str) -> dict[str, dict[str, str]]:
        """按 entry_id 索引某来源已入库文章，供增量抓取跳过重复的详情请求。"""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT entry_id, url, title, published_at FROM articles "
                "WHERE source_id = ? AND entry_id <> ''",
                (source_id,),
            ).fetchall()
        return {
            row["entry_id"]: {
                "url": row["url"] or "",
                "title": row["title"] or "",
                "published_at": row["published_at"] or "",
            }
            for row in rows
        }

    # ------------------------------------------------------------------
    # resources
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_resource(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        data = dict(row)
        try:
            data["meta"] = json.loads(data.get("meta_json") or "{}")
        except Exception:
            data["meta"] = {}
        return data

    def get_resource(self, uid: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM resources WHERE uid = ?", (uid,)).fetchone()
            return self._row_to_resource(row)

    def upsert_resource(self, resource: dict[str, Any]) -> None:
        fields = {
            "uid": resource["uid"],
            "kind": resource.get("kind", "link"),
            "url": resource.get("url", ""),
            "title": resource.get("title", ""),
            "summary": resource.get("summary", ""),
            "meta_json": json.dumps(resource.get("meta") or {}, ensure_ascii=False),
            "local_path": resource.get("local_path", ""),
            "status": resource.get("status", ""),
            "error": resource.get("error", ""),
            "fetched_at": resource.get("fetched_at") or iso_now(),
        }
        columns = ", ".join(fields)
        updates = ", ".join(f"{key}=excluded.{key}" for key in fields if key != "uid")
        placeholders = ", ".join("?" for _ in fields)
        with self.connect() as conn:
            conn.execute(
                f"INSERT INTO resources ({columns}) VALUES ({placeholders}) "
                f"ON CONFLICT(uid) DO UPDATE SET {updates}",
                list(fields.values()),
            )

    def link_article_resource(self, article_uid: str, resource_uid: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO article_resources (article_uid, resource_uid) VALUES (?, ?)",
                (article_uid, resource_uid),
            )

    def get_resources(self, article_uid: str) -> list[dict[str, Any]]:
        order = {"paper": 0, "repo": 1, "pdf": 2, "project": 3, "link": 4}
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT r.* FROM resources r
                JOIN article_resources ar ON ar.resource_uid = r.uid
                WHERE ar.article_uid = ?
                """,
                (article_uid,),
            ).fetchall()
            resources = [self._row_to_resource(row) for row in rows if row]
        resources.sort(key=lambda r: (order.get(r.get("kind", ""), 9), r.get("title", "")))
        return resources

    def strong_resource_uids(self, article_uid: str) -> list[str]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT r.uid FROM resources r
                JOIN article_resources ar ON ar.resource_uid = r.uid
                WHERE ar.article_uid = ? AND r.kind IN ('paper', 'repo')
                """,
                (article_uid,),
            ).fetchall()
            return [row[0] for row in rows]

    def resource_counts(self) -> dict[str, int]:
        with self.connect() as conn:
            rows = conn.execute("SELECT kind, COUNT(*) FROM resources GROUP BY kind").fetchall()
            return {row[0]: int(row[1]) for row in rows}

    def local_downloads_count(self) -> int:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM resources WHERE local_path IS NOT NULL AND local_path <> ''"
            ).fetchone()
            return int(row[0]) if row else 0

    def list_resources(self, kind: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        sql = "SELECT * FROM resources WHERE 1=1"
        params: list[Any] = []
        if kind:
            sql += " AND kind = ?"
            params.append(kind)
        sql += " ORDER BY fetched_at DESC LIMIT ?"
        params.append(limit)
        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [self._row_to_resource(row) for row in rows if row]

    def pending_resources(self, *, limit: int, exclude: set[str]) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT r.uid, r.url, r.title, MIN(ar.article_uid) AS article_uid
                FROM resources r JOIN article_resources ar ON ar.resource_uid = r.uid
                WHERE r.status IN ('pending', 'budget', 'rate_limited', 'download_error', 'metadata_error')
                GROUP BY r.uid
                ORDER BY (r.status='pending') DESC, r.fetched_at ASC
                LIMIT ?
                """,
                (limit + len(exclude),),
            )
            return [dict(row) for row in rows if row["uid"] not in exclude][:limit]

    # ------------------------------------------------------------------
    # runs / stats
    # ------------------------------------------------------------------

    @contextmanager
    def run_lock(self):
        """单独的 SQLite 文件只用于互斥。进程退出时自动解锁，不阻塞日报读写。"""
        lock = sqlite3.connect(self.path.with_suffix(".run.lock"), timeout=0)
        try:
            try:
                lock.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc).lower():
                    raise
                yield False
            else:
                yield True
        finally:
            lock.close()

    def interrupt_abandoned_runs(self) -> None:
        # 仅在持有 run_lock 时调用，避免误伤桌面端或定时任务。
        with self.connect() as conn:
            conn.execute(
                "UPDATE runs SET status='interrupted', finished_at=?, message=? WHERE status='running'",
                (iso_now(), "上次更新中断，可重新更新"),
            )

    def update_progress(self, run_id: int, progress: dict[str, Any]) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE runs SET stats_json=? WHERE id=? AND status='running'",
                (json.dumps(progress, ensure_ascii=False), run_id),
            )

    def start_run(self, started_at: str | None = None) -> int:
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO runs (started_at, status) VALUES (?, 'running')",
                (started_at or iso_now(),),
            )
            return int(cur.lastrowid)

    def finish_run(self, run_id: int, status: str, stats: dict[str, Any], message: str = "") -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE runs SET finished_at = ?, status = ?, message = ?, stats_json = ? WHERE id = ?",
                (iso_now(), status, message, json.dumps(stats, ensure_ascii=False), run_id),
            )

    def recent_runs(self, limit: int = 5) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            result = []
            for row in rows:
                data = dict(row)
                try:
                    data["stats"] = json.loads(data.get("stats_json") or "{}")
                except Exception:
                    data["stats"] = {}
                result.append(data)
            return result
