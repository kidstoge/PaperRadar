from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from flask import (
    Flask,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    send_from_directory,
    url_for,
)

from . import __version__
from .catalog import catalog_meta, search_catalog
from .config import (
    CATEGORY_LABELS,
    CATEGORY_ORDER,
    DATA_DIR,
    DIGEST_DIR,
    LIBRARY_DIR,
    STATIC_DIR,
    TEMPLATES_DIR,
    Account,
    fetch_settings,
    get_account,
    load_accounts,
    new_account_id,
    save_accounts,
)
from .db import Database
from .health import completed_snapshot, source_labels, LABELS, failure_code
from .digest import (
    article_view,
    resource_view,
    build_digest_context,
    generate_digest_for_date,
)
from .llm import (
    LLMClient,
    LLMError,
    PROTOCOL_EXAMPLES,
    PROTOCOL_LABELS,
    save_settings,
    settings_for_ui,
)
from .util import atomic_write_json, iso_now, local_now, truncate
from .weread import (
    CredentialStore,
    QRLoginManager,
    WeReadAuthError,
    WeReadError,
    WeReadClient,
    WeReadRiskError,
    refresh_credentials_if_possible,
    resolve_book_id_from_url,
    stored_credentials_info,
    wechat_profile_url,
    qr_data_uri,
)

RUN_STATUS_PATH = DATA_DIR / "run_status.json"


# ---------------------------------------------------------------------------
# 后台抓取任务
# ---------------------------------------------------------------------------

class RunManager:
    def __init__(self, status_path: Path | None = None):
        self.path = status_path or RUN_STATUS_PATH
        self._lock = threading.Lock()
        # 跨进程状态以数据库和运行锁为准，旧 JSON 仅作为日志保留。
        self._state = {"running": False, "status": "idle", "stats": {}}
        self._thread: threading.Thread | None = None

    def wait_for_completion(self) -> None:
        with self._lock:
            thread = self._thread
        if thread:
            thread.join()

    def _persist(self) -> None:
        try:
            atomic_write_json(self.path, self._state)
        except Exception:
            pass

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return json.loads(json.dumps(self._state, ensure_ascii=False))

    def start(self, *, days: float | None = None, only: set[str] | None = None) -> tuple[bool, dict[str, Any]]:
        with self._lock:
            if self._state.get("running"):
                return False, json.loads(json.dumps(self._state, ensure_ascii=False))
            self._state = {
                "running": True,
                "status": "running",
                "message": "正在抓取与解析，请稍候…",
                "started_at": iso_now(),
                "finished_at": "",
                "days": days,
                "stats": {},
            }
            self._persist()
            self._thread = threading.Thread(target=self._worker, args=(days, only), daemon=True, name="paperradar-run")
            self._thread.start()
        return True, self.snapshot()

    def _worker(self, days: float | None, only: set[str] | None) -> None:
        from .pipeline import Pipeline

        try:
            pipeline = Pipeline()
            stats = pipeline.run(days=days, only=only)
            state = {
                **completed_snapshot(stats),
                "started_at": stats.get("started_at") or "",
                "finished_at": stats.get("finished_at") or iso_now(),
                "days": days,
            }
        except Exception as exc:
            state = {
                "running": False,
                "status": "error",
                "message": "更新失败，请检查本地运行日志",
                "started_at": self._state.get("started_at") or "",
                "finished_at": iso_now(),
                "days": days,
                "stats": self._state.get("stats") or {},
                "error": type(exc).__name__,
            }
        with self._lock:
            self._state = state
            self._persist()


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------

VIEWABLE_FILE_SUFFIXES = {".md", ".markdown", ".json", ".txt", ".yaml", ".yml", ".csv", ".xml", ".log"}


def _local_to_web(href: str) -> str:
    path = unquote(href.removeprefix("../")).removeprefix("library/")
    return url_for("serve_library_file", filename=path)


def _resolve_library_file(filename: str) -> tuple[Path, str] | None:
    """把资料库相对路径解析为 LIBRARY_DIR 内的真实文件，拒绝越界访问。"""
    rel = unquote((filename or "").replace("\\", "/")).strip().lstrip("/")
    if rel.startswith("library/"):
        rel = rel[len("library/"):]
    if not rel:
        return None
    try:
        base = LIBRARY_DIR.resolve()
        target = (LIBRARY_DIR / rel).resolve()
        if not target.is_relative_to(base) or not target.is_file():
            return None
        normalized = str(target.relative_to(base)).replace("\\", "/")
    except (OSError, ValueError, RuntimeError):
        return None
    return target, normalized


def _safe_back_url(default: str) -> str:
    """仅接受同源站内地址作为返回目标，否则回退到资料库首页。"""
    for candidate in (request.referrer or "", request.args.get("back") or ""):
        if not candidate:
            continue
        parsed = urlparse(candidate)
        if parsed.netloc and parsed.netloc != request.host:
            continue
        path = parsed.path or ""
        if not path.startswith("/") or path.startswith("//") or path.startswith("/library/view/"):
            continue
        return path + (("?" + parsed.query) if parsed.query else "")
    return default


def _webify_resource(resource: dict[str, Any]) -> None:
    resource["reader_url"] = ""
    for link in resource["links"]:
        if not link.get("local"):
            continue
        path = unquote(link["href"].removeprefix("../")).removeprefix("library/")
        link["path"] = path
        suffix = Path(path).suffix.lower()
        if link.get("label") == "本地 PDF":
            link["href"] = url_for("serve_library_file", filename=path)
            resource["reader_url"] = link["href"]
        elif suffix in VIEWABLE_FILE_SUFFIXES:
            link["href"] = url_for("library_file_view", filename=path, label=link.get("label") or "")
        else:
            link["href"] = _local_to_web(link["href"])


def _webify_item(item: dict[str, Any]) -> dict[str, Any]:
    item["detail_url"] = url_for("article_detail", uid=item["uid"])
    if item.get("local_article_link"):
        item["local_article_link"] = _local_to_web(item["local_article_link"])
    for resource in item.get("resources") or []:
        if "file_status" not in resource:
            resource.update(resource_view(resource))
        _webify_resource(resource)
    return item


def _webify_context(context: dict[str, Any]) -> dict[str, Any]:
    for item in context.get("items") or []:
        _webify_item(item)
    return context


def _safe_date(value: str | None) -> str:
    if value and re.match(r"^\d{4}-\d{2}-\d{2}$", value):
        return value
    return local_now().strftime("%Y-%m-%d")


def _ensure_digest_files(date: str, db: Database) -> None:
    html_path = DIGEST_DIR / f"{date}.html"
    if not html_path.exists():
        try:
            generate_digest_for_date(date, db)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Flask 应用
# ---------------------------------------------------------------------------

def create_app() -> Flask:
    app = Flask(
        __name__,
        template_folder=str(TEMPLATES_DIR),
        static_folder=str(STATIC_DIR),
        static_url_path="/static",
    )
    secret_path = DATA_DIR / "flask_secret.txt"
    try:
        secret = secret_path.read_text(encoding="utf-8").strip()
    except Exception:
        secret = os.urandom(32).hex()
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            secret_path.write_text(secret, encoding="utf-8")
        except Exception:
            pass
    app.jinja_env.filters["profile_qr"] = lru_cache(maxsize=128)(qr_data_uri)
    app.secret_key = secret
    app.config["SESSION_COOKIE_SAMESITE"] = "Strict"

    @app.before_request
    def guard_local_requests():
        if not re.fullmatch(r"(?:127\.0\.0\.1|localhost|\[::1\])(?::\d+)?", request.host, re.I):
            abort(403)
        if request.method in {"GET", "HEAD", "OPTIONS"}:
            return
        origin = request.headers.get("Origin")
        if origin and origin != request.host_url.rstrip("/"):
            abort(403)
        token = request.headers.get("X-CSRF-Token") or request.form.get("_csrf", "")
        if not token or not token.isascii() or not secrets.compare_digest(token, session.get("_csrf", "")):
            abort(403)

    @app.after_request
    def protect_response(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        # WebView2 会在 no-referrer 下把普通 POST 表单的 Origin 置为 null。
        response.headers["Referrer-Policy"] = "same-origin"
        if request.endpoint == "serve_library_file":
            response.headers["Content-Security-Policy"] = "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:"
        elif request.endpoint != "pdf_viewer":
            response.headers["X-Frame-Options"] = "DENY"
        if request.endpoint not in {"serve_library_file", "static"}:
            response.headers["Cache-Control"] = "no-store"
        return response

    db = Database()
    run_manager = RunManager()
    app.extensions["radar_runs"] = run_manager
    qr_manager = QRLoginManager(CredentialStore())

    @app.context_processor
    def inject_globals() -> dict[str, Any]:
        return {
            "app_version": __version__,
            "csrf_token": session.setdefault("_csrf", secrets.token_hex(32)),
            "category_labels": CATEGORY_LABELS,
            "category_order": CATEGORY_ORDER,
            "today": local_now().strftime("%Y-%m-%d"),
            "nav_date": local_now().strftime("%Y-%m-%d"),
        }

    def account_overview() -> dict[str, Any]:
        accounts = load_accounts()
        wechat = stored_credentials_info()
        return {
            "total": len(accounts),
            "enabled": sum(1 for a in accounts if a.enabled),
            "rss": sum(1 for a in accounts if a.provider == "rss" and a.enabled),
            "weread": sum(1 for a in accounts if a.provider == "weread" and a.enabled),
            "bound": sum(1 for a in accounts if a.enabled and a.is_bound),
            "wechat": wechat,
            "wechat_ready": bool(wechat),
        }

    def search_weread_accounts(query: str) -> tuple[list[dict[str, Any]], str]:
        creds = CredentialStore().load()
        if not creds:
            return [], "需要先扫码登录微信读书，才能按名称搜索任意公众号。"
        min_interval = float(fetch_settings().get("weread_min_interval_seconds") or 0.9)

        def _run(c) -> list[dict[str, Any]]:
            return WeReadClient(c, min_interval=min_interval).search_public_accounts(query, count=10)

        try:
            return _run(creds), ""
        except WeReadAuthError:
            refreshed = refresh_credentials_if_possible()
            if not refreshed:
                return [], "微信读书登录状态已失效，请重新扫码登录。"
            try:
                return _run(refreshed), ""
            except WeReadError as exc:
                return [], str(exc)
            except Exception:
                return [], "搜索失败，请检查网络连接"
        except WeReadRiskError:
            return [], "微信读书触发了限频/风控，请稍后再试。"
        except WeReadError as exc:
            return [], str(exc)
        except Exception:
            return [], "搜索失败，请检查网络连接"

    def run_snapshot_with_recent(*, include_recent: bool = True) -> dict[str, Any]:
        snap = run_manager.snapshot()
        recent = db.recent_runs(5 if include_recent else 1)
        if recent and recent[0]["status"] == "running":
            with db.run_lock() as acquired:
                if acquired:
                    db.interrupt_abandoned_runs()
                    recent = db.recent_runs(5 if include_recent else 1)
        if snap.get("running") and (not recent or recent[0]["status"] != "running"):
            return snap
        if snap.get("status") == "error" and (not recent or (snap.get("started_at") or "") > (recent[0]["started_at"] or "")):
            return {"running": False, "status": "error", "message": "更新失败，请检查本地运行日志",
                    "started_at": snap.get("started_at"), "stats": {}}
        if not recent:
            return {"running": False, "status": "idle", "message": "尚未运行", "stats": {}}
        last = recent[0]
        if last["status"] == "running":
            progress = last["stats"]
            phase = progress.get("phase")
            message = "正在抓取公众号文章…"
            if phase == "collecting":
                message = f"已筛出 {progress['qualified']} 篇，正在继续抓取…"
            elif phase:
                done = progress.get("resource_done", 0)
                total = progress.get("resource_total", 0)
                message = "推荐已就绪" if phase == "preview" else "推荐已更新"
                if not progress.get("qualified"):
                    message = "本轮暂无新增推荐"
                if total:
                    message += f" · 后台处理资源 {done}/{total} · 已下载 {progress.get('downloads', 0)} 个"
                if done == total:
                    message += " · 正在整理日报…"
            snap = {"running": True, "stats": progress, "status": "running",
                    "phase": phase, "message": message}
        elif last["status"] == "interrupted":
            snap = {"running": False, "stats": {}, "status": "error",
                    "message": "上次更新中断，已保存的文章仍可阅读。点击立即更新可继续。"}
        else:
            stats = last["stats"]
            # 老版本可能记录原始网络异常，绝不直接传到页面或状态接口。
            stats["source_errors"] = [
                {"source": e.get("source"), "error": LABELS[failure_code(e.get("error") or "")]}
                for e in stats.get("source_errors") or []
            ]
            stats.pop("error", None)
            snap = completed_snapshot(stats, failed=last["status"] == "failed")
        snap.update(run_id=last["id"], started_at=last["started_at"], finished_at=last["finished_at"])
        if include_recent:
            snap["recent_runs"] = [{k: r[k] for k in ("id", "started_at", "finished_at", "status")}
                                   for r in recent]
        return snap

    @app.route("/")
    def index():
        requested = request.args.get("date")
        today = local_now().strftime("%Y-%m-%d")
        date = _safe_date(requested) if requested else today
        context = build_digest_context(date, db)
        view_note = ""
        article_index = db.article_index(date)
        if not requested and not article_index:
            latest = db.latest_digest_date()
            if latest and latest != date:
                date = latest
                context = build_digest_context(date, db)
                article_index = db.article_index(date)
                view_note = f"今日（{today}）暂无新内容，以下是最近一期（{date}）"
        context = _webify_context(context)
        _ensure_digest_files(date, db)
        return render_template(
            "index.html",
            active="home",
            context=context,
            view_date=date,
            article_index=article_index,
            view_note=view_note,
            overview=account_overview(),
            run_state=run_snapshot_with_recent(),
            digest_dates=db.digest_dates(8),
            llm_status=settings_for_ui(),
        )

    @app.route("/history")
    def history():
        dates = db.digest_dates(120)
        for row in dates:
            _ensure_digest_files(row["digest_date"], db)
        return render_template("history.html", active="history", dates=dates)

    @app.route("/article/<uid>")
    def article_detail(uid: str):
        view = article_view(uid, db)
        if not view:
            abort(404)
        view = _webify_item(view)
        return render_template("article.html", active="home", item=view)

    @app.route("/sources")
    def sources():
        accounts = load_accounts()
        counts = db.source_counts()
        wechat_urls = db.source_wechat_urls()
        latest = run_snapshot_with_recent(include_recent=False)
        labels = source_labels(latest["stats"], accounts)
        for acc in accounts:
            acc_dict = acc.to_dict()
            acc_dict["article_count"] = counts.get(acc.id, 0)
            acc_dict["profile_url"] = wechat_profile_url(
                "" if acc.provider == "weread" else wechat_urls.get(acc.id, ""), acc.weread_book_id
            )
            acc_dict["last_result"] = labels.get(acc.id, "本次未运行" if latest["stats"] else "暂无结果")
            acc_dict["category_label"] = acc.category_label
            acc_dict["provider_label"] = acc.provider_label
            setattr(acc, "_view", acc_dict)
        rows = [getattr(a, "_view") for a in accounts]
        return render_template(
            "sources.html",
            active="sources",
            accounts=rows,
            latest=latest,
            overview=account_overview(),
            wechat=stored_credentials_info(),
        )

    @app.route("/sources/add", methods=["POST"])
    def add_source():
        name = (request.form.get("name") or "").strip()
        category = (request.form.get("category") or "ai").strip()
        provider = (request.form.get("provider") or "rss").strip()
        feed_url = (request.form.get("feed_url") or "").strip()
        book_id = (request.form.get("weread_book_id") or "").strip()
        homepage = (request.form.get("homepage") or "").strip()
        tags_raw = request.form.get("tags") or ""
        try:
            weight = float(request.form.get("weight") or 1.0)
        except ValueError:
            weight = 1.0
        weight = max(0.1, min(2.0, weight))
        if not name:
            flash("请填写公众号名称", "error")
            return redirect(url_for("sources"))
        if category not in CATEGORY_ORDER:
            flash("分类不合法", "error")
            return redirect(url_for("sources"))
        if provider not in {"rss", "weread"}:
            flash("provider 只支持 rss 或 weread", "error")
            return redirect(url_for("sources"))
        if provider == "rss" and not feed_url:
            flash("公开 RSS 源需要填写 feed_url", "error")
            return redirect(url_for("sources"))
        if book_id and provider == "weread" and not (book_id.startswith("MP_WXS_") and book_id.removeprefix("MP_WXS_").isdigit()):
            flash("微信读书 ID 应形如 MP_WXS_123456 或纯数字", "error")
            return redirect(url_for("sources"))
        accounts = load_accounts()
        existing_names = {a.name.lower() for a in accounts}
        if name.lower() in existing_names:
            flash(f"已存在同名公众号：{name}", "error")
            return redirect(url_for("sources"))
        new_acc = Account(
            id=new_account_id(name, {a.id for a in accounts}),
            name=name,
            category=category,
            provider=provider,
            feed_url=feed_url,
            weread_book_id=book_id,
            homepage=homepage,
            enabled=True,
            weight=weight,
            tags=[t.strip() for t in re.split(r"[,，;；]", tags_raw) if t.strip()],
        )
        accounts.append(new_acc)
        save_accounts(accounts)
        flash(f"已添加订阅源：{name}", "ok")
        return redirect(url_for("sources"))

    @app.route("/sources/<account_id>/toggle", methods=["POST"])
    def toggle_source(account_id: str):
        accounts = load_accounts()
        for acc in accounts:
            if acc.id == account_id:
                acc.enabled = not acc.enabled
                save_accounts(accounts)
                flash(f"{acc.name} 已{'启用' if acc.enabled else '停用'}", "ok")
                return redirect(url_for("sources"))
        abort(404)

    @app.route("/sources/<account_id>/delete", methods=["POST"])
    def delete_source(account_id: str):
        accounts = load_accounts()
        keep = [a for a in accounts if a.id != account_id]
        if len(keep) == len(accounts):
            abort(404)
        save_accounts(keep)
        flash("订阅源已删除", "ok")
        return redirect(url_for("sources"))

    @app.route("/sources/<account_id>/bind", methods=["POST"])
    def bind_source(account_id: str):
        url = (request.form.get("article_url") or "").strip()
        accounts = load_accounts()
        target = next((a for a in accounts if a.id == account_id), None)
        if not target:
            abort(404)
        if target.provider != "weread":
            flash("只有微信读书接入的公众号需要绑定文章链接", "error")
            return redirect(url_for("sources"))
        if not url:
            flash("请粘贴该公众号任意一篇文章的链接", "error")
            return redirect(url_for("sources"))
        try:
            info = resolve_book_id_from_url(url)
            target.weread_book_id = info["book_id"]
            save_accounts(accounts)
            extra = f"（页面识别名称：{info.get('account_name')}）" if info.get("account_name") else ""
            flash(f"已绑定 {target.name}：{info['book_id']} {extra}", "ok")
        except WeReadError as exc:
            flash(f"绑定失败：{exc}", "error")
        except Exception:
            flash("绑定失败，请检查文章链接和网络", "error")
        return redirect(url_for("sources"))

    @app.route("/discover")
    def discover():
        return render_template(
            "discover.html",
            active="discover",
            overview=account_overview(),
            catalog_meta=catalog_meta(),
            login_info=stored_credentials_info(),
        )

    @app.route("/api/accounts/search")
    def api_accounts_search():
        query = (request.args.get("q") or "").strip()
        accounts = load_accounts()
        tracked_names = {a.name.casefold() for a in accounts}
        tracked_feeds = {a.feed_url.rstrip("/") for a in accounts if a.feed_url}
        tracked_books = {a.weread_book_id for a in accounts if a.weread_book_id}
        catalog_results = search_catalog(query, limit=15) if query else []
        for item in catalog_results:
            item["tracked"] = (
                item["name"].casefold() in tracked_names
                or item["feed_url"].rstrip("/") in tracked_feeds
            )
        weread_results: list[dict[str, Any]] = []
        weread_error = ""
        if query:
            if stored_credentials_info():
                weread_results, weread_error = search_weread_accounts(query)
            else:
                weread_error = "需要先扫码登录微信读书，才能按名称搜索任意公众号。"
            for item in weread_results:
                item["tracked"] = (
                    item["name"].casefold() in tracked_names
                    or item.get("book_id") in tracked_books
                )
        return jsonify(
            {
                "ok": True,
                "query": query,
                "catalog": catalog_results,
                "weread": weread_results,
                "weread_error": weread_error,
                "catalog_meta": catalog_meta(),
            }
        )

    @app.route("/api/accounts/add", methods=["POST"])
    def api_accounts_add():
        payload = request.get_json(silent=True) or request.form.to_dict() or {}
        name = str(payload.get("name") or "").strip()
        category = str(payload.get("category") or "ai").strip()
        provider = str(payload.get("provider") or "rss").strip()
        feed_url = str(payload.get("feed_url") or "").strip()
        book_id = str(payload.get("weread_book_id") or "").strip()
        homepage = str(payload.get("homepage") or "").strip()
        if not name:
            return jsonify({"ok": False, "error": "请填写公众号名称"}), 400
        if category not in CATEGORY_ORDER:
            return jsonify({"ok": False, "error": "分类不合法"}), 400
        if provider not in {"rss", "weread"}:
            return jsonify({"ok": False, "error": "接入方式不合法"}), 400
        if provider == "rss" and not feed_url.startswith(("http://", "https://")):
            return jsonify({"ok": False, "error": "公开 RSS 地址不合法"}), 400
        if provider == "weread":
            if book_id.isdigit():
                book_id = f"MP_WXS_{book_id}"
            if not re.match(r"^MP_WXS_\d+$", book_id):
                return jsonify({"ok": False, "error": "微信读书公众号 ID 不合法"}), 400
        accounts = load_accounts()
        if any(a.name.casefold() == name.casefold() for a in accounts):
            return jsonify({"ok": False, "error": f"已经追踪过同名公众号：{name}"}), 409
        if provider == "rss" and any(a.feed_url.rstrip("/") == feed_url.rstrip("/") for a in accounts if a.feed_url):
            return jsonify({"ok": False, "error": "这个 RSS 地址已经在追踪列表中"}), 409
        if provider == "weread" and any(a.weread_book_id == book_id for a in accounts if a.weread_book_id):
            return jsonify({"ok": False, "error": "这个公众号已经在追踪列表中"}), 409
        tags_raw = payload.get("tags") or []
        if isinstance(tags_raw, str):
            tags = [t.strip() for t in re.split(r"[,，;；]", tags_raw) if t.strip()]
        elif isinstance(tags_raw, list):
            tags = [str(t).strip() for t in tags_raw if str(t).strip()][:6]
        else:
            tags = []
        try:
            weight = float(payload.get("weight") or 1.0)
        except (TypeError, ValueError):
            weight = 1.0
        weight = max(0.1, min(2.0, weight))
        account = Account(
            id=new_account_id(name, {a.id for a in accounts}),
            name=name,
            category=category,
            provider=provider,
            feed_url=feed_url,
            weread_book_id=book_id if provider == "weread" else "",
            homepage=homepage,
            enabled=True,
            weight=weight,
            tags=tags,
        )
        accounts.append(account)
        save_accounts(accounts)
        return jsonify(
            {
                "ok": True,
                "message": f"已开始追踪：{name}",
                "account": {
                    "id": account.id,
                    "name": account.name,
                    "category": account.category,
                    "provider": account.provider,
                },
            }
        )

    @app.route("/wechat")
    def wechat_page():
        return render_template(
            "wechat.html",
            active="wechat",
            login_info=stored_credentials_info(),
        )

    # ------------------------------------------------------------------
    # 微信读书扫码 API
    # ------------------------------------------------------------------

    @app.route("/api/weread/status")
    def weread_status():
        return jsonify(
            {
                "ok": True,
                "login": stored_credentials_info(),
                "session": qr_manager.status(),
            }
        )

    @app.route("/api/weread/qr/start", methods=["POST"])
    def weread_qr_start():
        state = qr_manager.start()
        return jsonify({"ok": True, "session": state})

    @app.route("/api/weread/qr/cancel", methods=["POST"])
    def weread_qr_cancel():
        qr_manager.cancel()
        return jsonify({"ok": True, "session": qr_manager.status()})

    @app.route("/api/weread/logout", methods=["POST"])
    def weread_logout():
        CredentialStore().clear()
        qr_manager.cancel()
        return jsonify({"ok": True})

    # ------------------------------------------------------------------
    # API 设置
    # ------------------------------------------------------------------

    @app.route("/api-settings", methods=["GET", "POST"])
    def api_settings():
        if request.method == "POST":
            data = {
                "enabled": request.form.get("enabled") == "1",
                "protocol": request.form.get("protocol") or "openai_compatible",
                "base_url": request.form.get("base_url") or "",
                "model": request.form.get("model") or "",
                "api_key": request.form.get("api_key") or "",
                "api_key_env": request.form.get("api_key_env") or "",
                "timeout_seconds": request.form.get("timeout_seconds") or 90,
                "max_calls_per_run": request.form.get("max_calls_per_run") or 20,
                "temperature": request.form.get("temperature") or 0.2,
                "clear_key": request.form.get("clear_key") == "1",
            }
            try:
                save_settings(data)
                flash("API 设置已保存到本机 data/api_settings.json", "ok")
            except LLMError as exc:
                flash(f"保存失败：{exc}", "error")
            except Exception:
                flash("保存失败，请检查地址、参数及本机文件权限", "error")
            return redirect(url_for("api_settings"))
        return render_template(
            "api_settings.html",
            active="api",
            status=settings_for_ui(),
            protocol_labels=PROTOCOL_LABELS,
            protocol_examples=PROTOCOL_EXAMPLES,
            last_test=request.args.get("tested"),
        )

    @app.route("/api-settings/test", methods=["POST"])
    def api_settings_test():
        try:
            client = LLMClient()
            result = client.test_connection()
            flash(
                f"连接成功 · 模型 {client.settings.model} · {result.get('latency_ms', 0)} ms",
                "ok",
            )
        except LLMError as exc:
            flash(f"连接测试失败：{exc}", "error")
        except Exception:
            flash("连接测试失败，请核对接口地址及响应格式", "error")
        return redirect(url_for("api_settings"))

    @app.route("/library")
    def library():
        kind = request.args.get("kind") or ""
        query = (request.args.get("q") or "").strip()
        resources = db.list_resources(kind or None, limit=400)
        if query:
            q = query.lower()
            resources = [
                r for r in resources
                if q in (r.get("title") or "").lower()
                or q in (r.get("summary") or "").lower()
                or q in (r.get("url") or "").lower()
            ]
        resources = [resource_view(r) for r in resources]
        for resource in resources:
            _webify_resource(resource)
        return render_template(
            "library.html",
            active="library",
            resources=resources,
            kind=kind,
            query=query,
            counts=db.resource_counts(),
            downloads=sum(r["downloaded"] for r in resources),
        )

    # ------------------------------------------------------------------
    # 静态文件 / 日报
    # ------------------------------------------------------------------

    @app.route("/digests/<path:filename>")
    def serve_digest_file(filename: str):
        target = DIGEST_DIR / filename
        if not target.exists():
            m = re.match(r"^(\d{4}-\d{2}-\d{2})\.(html|md)$", filename)
            if m:
                _ensure_digest_files(m.group(1), db)
        return send_from_directory(str(DIGEST_DIR), filename)

    @app.route("/library/view/<path:filename>")
    def library_file_view(filename: str):
        resolved = _resolve_library_file(filename)
        if not resolved:
            abort(404)
        target, rel = resolved
        try:
            size = target.stat().st_size
            data = target.read_bytes()
        except OSError:
            abort(404)
        limit = 2 * 1024 * 1024
        truncated = len(data) > limit
        content = data[:limit].decode("utf-8-sig", errors="replace")
        suffix = target.suffix.lower()
        if suffix == ".json" and not truncated:
            try:
                content = json.dumps(json.loads(content), ensure_ascii=False, indent=2)
            except Exception:
                pass
        label = (request.args.get("label") or "").strip()[:40]
        if not label:
            label = {".md": "README", ".markdown": "README", ".json": "元数据"}.get(suffix, target.name)
        if truncated:
            content += "\n\n… 文件内容过长，仅显示前 2 MB"
        if size < 1024 * 1024:
            size_display = f"{max(1, round(size / 1024))} KB"
        else:
            size_display = f"{size / 1024 / 1024:.1f} MB"
        back_url = _safe_back_url(url_for("library"))
        back_label = "返回资料库" if urlparse(back_url).path.startswith("/library") else "返回上一页"
        return render_template(
            "library_file.html",
            active="library",
            title=label,
            filename=rel,
            size_display=size_display,
            content=content,
            back_url=back_url,
            back_label=back_label,
            file_url=url_for("serve_library_file", filename=rel),
        )

    @app.route("/library/<path:filename>")
    def serve_library_file(filename: str):
        return send_from_directory(str(LIBRARY_DIR), filename)

    @app.route("/api/open-local-file", methods=["POST"])
    def api_open_local_file():
        payload = request.get_json(silent=True) or request.form.to_dict() or {}
        path = str(payload.get("path") or payload.get("file") or "").strip()
        resolved = _resolve_library_file(path)
        if not resolved:
            return jsonify({"ok": False, "error": "本地文件不存在或已被移动"}), 404
        target, _ = resolved
        if target.suffix.lower() != ".pdf":
            return jsonify({"ok": False, "error": "只支持用本地应用打开 PDF 文件"}), 400
        try:
            if os.name == "nt":
                os.startfile(str(target))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(target)])
            else:
                subprocess.Popen(["xdg-open", str(target)])
        except Exception:
            return jsonify({"ok": False, "error": "无法调用本地 PDF 阅读工具，请检查系统默认 PDF 应用"}), 500
        return jsonify({"ok": True})

    @app.route("/pdf-viewer")
    def pdf_viewer():
        return render_template("pdf_viewer.html")

    # ------------------------------------------------------------------
    # 运行 API
    # ------------------------------------------------------------------

    @app.route("/api/status")
    def api_status():
        return jsonify(run_snapshot_with_recent(include_recent=False))

    @app.route("/api/run", methods=["POST"])
    def api_run():
        current = run_snapshot_with_recent(include_recent=False)
        if current.get("running"):
            return jsonify({"ok": True, "started": False, "state": current}), 202
        payload = request.get_json(silent=True) or request.form.to_dict() or {}
        days = payload.get("days")
        if days in ("", None):
            days = None
        else:
            try:
                days = float(days)
                if days <= 0 or days > 365:
                    raise ValueError
            except (TypeError, ValueError):
                return jsonify({"ok": False, "error": "days 必须是 0-365 之间的数字"}), 400
        only_raw = payload.get("only") or ""
        if isinstance(only_raw, str):
            only = {x.strip() for x in only_raw.split(",") if x.strip()} or None
        elif isinstance(only_raw, list):
            only = {str(x) for x in only_raw} or None
        else:
            only = None
        started, state = run_manager.start(days=days, only=only)
        return jsonify({"ok": True, "started": started, "state": state}), 202

    # ------------------------------------------------------------------
    # 错误页
    # ------------------------------------------------------------------

    @app.errorhandler(404)
    def not_found(_error):
        return render_template("404.html", active=""), 404

    return app
