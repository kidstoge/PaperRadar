from __future__ import annotations

import json
import shutil
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import quote

from jinja2 import Environment, FileSystemLoader, select_autoescape

from .config import (
    CATEGORY_LABELS,
    CATEGORY_ORDER,
    CATEGORY_SHORT,
    DIGEST_DIR,
    LIBRARY_DIR,
    TEMPLATES_DIR,
    digest_settings,
    load_accounts,
)
from .db import Database
from .weread import wechat_profile_url
from .util import local_now, rel_path, truncate

RECOMMENDATIONS = {
    "paper": ("推荐的论文", "#2563eb"),
    "project": ("有用的开源项目", "#0d9488"),
    "reading": ("拓展阅读", "#7c3aed"),
}

KIND_LABELS = {
    "paper": "论文",
    "repo": "开源项目",
    "pdf": "PDF",
    "project": "项目主页",
    "link": "链接",
}


def _select_items(articles: list[dict[str, Any]], max_items: int, max_per_category: int) -> list[dict[str, Any]]:
    if not articles:
        return []
    # 0 表示不限条数。保留可选的正数上限供精简日报使用。
    if max_items == 0 and max_per_category == 0:
        return articles
    max_items = max_items or len(articles)
    max_per_category = max_per_category or len(articles)
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for article in articles:
        grouped[article.get("category") or "ai"].append(article)
    for items in grouped.values():
        items.sort(key=lambda a: float(a.get("score") or 0), reverse=True)
    selected: list[dict[str, Any]] = []
    selected_ids: set[str] = set()
    # 先保证每个分类至少有一篇，再按分数填充
    for category in CATEGORY_ORDER:
        items = grouped.get(category) or []
        if items and len(selected) < max_items and max_per_category > 0:
            selected.append(items[0])
            selected_ids.add(items[0]["uid"])
    remaining = [item for item in articles if item["uid"] not in selected_ids]
    remaining.sort(key=lambda a: float(a.get("score") or 0), reverse=True)
    per_category_counts = Counter(a.get("category") for a in selected)
    for item in remaining:
        if len(selected) >= max_items:
            break
        if per_category_counts[item.get("category")] >= max_per_category:
            continue
        selected.append(item)
        per_category_counts[item.get("category")] += 1
    selected.sort(
        key=lambda a: (
            CATEGORY_ORDER.index(a["category"]) if a.get("category") in CATEGORY_ORDER else 99,
            -float(a.get("score") or 0),
        )
    )
    return selected


def _local_href(rel: str) -> str:
    return "../" + quote((rel or "").replace("\\", "/"), safe="/._-~()+")


def resource_view(resource: dict[str, Any]) -> dict[str, Any]:
    meta = resource.get("meta") or {}
    kind = resource.get("kind") or "link"
    links: list[dict[str, str]] = []
    if resource.get("url"):
        labels = {"paper": "打开论文", "repo": "打开 GitHub", "pdf": "打开 PDF", "project": "打开项目页", "link": "打开链接"}
        links.append({"label": labels.get(kind, "打开链接"), "href": resource["url"], "local": False})
    # 同一份本地文件清单用于导出、日报、文章详情和资料库。
    primary = str(resource.get("local_path") or "")
    if kind in {"paper", "pdf"}:
        files = [("本地 PDF", meta.get("pdf_path") or primary)]
    elif kind == "repo":
        files = [
            ("本地 ZIP", meta.get("zip_path") or (primary if primary.lower().endswith(".zip") else "")),
            ("README", meta.get("readme_path") or (primary if primary.lower().endswith(".md") else "")),
            ("元数据", meta.get("metadata_path") or (primary if primary.lower().endswith(".json") else "")),
        ]
    else:
        files = [("本地文件", primary)]
    available = set()
    missing = []
    for label, path in files:
        if not path:
            continue
        rel = str(path).replace("\\", "/").removeprefix("library/")
        try:
            target = (LIBRARY_DIR / rel).resolve()
            if not target.is_relative_to(LIBRARY_DIR.resolve()) or not target.is_file():
                missing.append(label)
                continue
        except (OSError, ValueError, RuntimeError):
            missing.append(label)
            continue
        available.add(label)
        links.append({"label": label, "href": _local_href("library/" + rel), "local": True})

    state = []
    if "本地 PDF" in available:
        state.append("PDF 已下载")
    elif "本地 ZIP" in available:
        state.append("代码已下载")
    else:
        if resource.get("status") == "skipped_too_large":
            state.append("超过下载上限")
        if "README" in available:
            state.append("仅 README" if "元数据" not in available else "README 和元数据")
        elif "元数据" in available:
            state.append("仅元数据")
        if not state and not missing and kind in {"repo", "paper", "pdf"}:
            state.append({"pending": "等待处理", "budget": "等待下载", "rate_limited": "已限频", "download_error": "下载失败",
                          "not_found": "资源不存在"}.get(resource.get("status"), "未下载"))
    if missing:
        state.append("文件缺失（" + "、".join(missing) + "）")

    details: list[str] = []
    if kind == "paper":
        if meta.get("venue"):
            details.append(str(meta["venue"]))
        authors = meta.get("authors") or []
        if authors:
            details.append(", ".join(str(a) for a in authors[:4]) + (" 等" if len(authors) > 4 else ""))
        if meta.get("primary_category"):
            details.append(str(meta["primary_category"]))
    elif kind == "repo":
        if meta.get("stars"):
            details.append(f"★ {int(meta['stars']):,}")
        if meta.get("language"):
            details.append(str(meta["language"]))
        if meta.get("license"):
            details.append(str(meta["license"]))
    elif kind == "project":
        if resource.get("meta", {}).get("host"):
            details.append(str(resource["meta"]["host"]))
    view = dict(resource)
    view["kind_label"] = KIND_LABELS.get(kind, kind)
    view["links"] = links
    view["file_status"] = " · ".join(state)
    view["downloaded"] = bool({"本地 PDF", "本地 ZIP"} & available)
    view["details"] = " · ".join(details)
    return view


def recommendation_kind(article: dict[str, Any]) -> str:
    label = (article.get("raw") or {}).get("title_class")
    if label in RECOMMENDATIONS:
        return label
    kinds = {r["kind"] for r in article["resources"]}
    tags = article.get("tags") or []
    title = article.get("title") or ""
    if re.search(r"教程|实操指南|投稿|参会|漫展", title) and "paper" not in kinds:
        return "reading"
    if re.search(r"论文|arxiv|顶会|paper\b|^(?:TPAMI|PNAS|物理评论X)[：:丨｜|]", title, re.I):
        return "paper"
    if re.search(r"开源|github|代码仓库|open[- ]source", title, re.I):
        return "project"
    if "paper" in kinds:
        return "paper"
    if "repo" in kinds:
        return "project"
    if article.get("top_venue") or "论文" in tags or "pdf" in kinds or "PDF" in tags:
        return "paper"
    return "reading"


def _article_view(article: dict[str, Any], db: Database, book_id: str = "") -> dict[str, Any]:
    resources = [resource_view(r) for r in db.get_resources(article["uid"])]
    paper_count = sum(1 for r in resources if r.get("kind") == "paper")
    repo_count = sum(1 for r in resources if r.get("kind") == "repo")
    local_article = ""
    if article.get("content_path"):
        local_article = _local_href(article["content_path"])
    view = dict(article)
    view["resources"] = resources
    view["recommendation"] = recommendation_kind(view)
    view["profile_url"] = wechat_profile_url(
        article.get("url") or "", (article.get("raw") or {}).get("weread_book_id") or book_id
    )
    view["paper_count"] = paper_count
    view["repo_count"] = repo_count
    view["local_article_link"] = local_article
    view["published_display"] = _format_date(article.get("published_at"))
    view["category_label"] = CATEGORY_LABELS.get(article.get("category"), article.get("category"))
    view["category_short"] = CATEGORY_SHORT.get(article.get("category"), article.get("category"))
    view["summary"] = article.get("summary") or ""
    return view


def _format_date(value: Any) -> str:
    from .util import parse_datetime

    dt = parse_datetime(value)
    if not dt:
        return ""
    return dt.strftime("%Y-%m-%d %H:%M")


def select_digest_articles(date: str, db: Database) -> list[dict[str, Any]]:
    settings = digest_settings()
    articles = db.list_articles(
        digest_date=date,
        qualifies=True,
        min_score=float(settings.get("min_score") or 0),
        limit=None,
    )
    # 多个公众号可能同时报道同一篇论文/同一个 GitHub 仓库，摘要只保留分数最高的一篇
    unique_articles: list[dict[str, Any]] = []
    seen_resources: set[str] = set()
    for article in sorted(articles, key=lambda a: float(a.get("score") or 0), reverse=True):
        strong_uids = set(db.strong_resource_uids(article["uid"]))
        if strong_uids and strong_uids <= seen_resources:
            continue
        unique_articles.append(article)
        seen_resources |= strong_uids
    articles = unique_articles
    return _select_items(
        articles,
        int(settings.get("max_items") or 0),
        int(settings.get("max_items_per_category") or 0),
    )


def build_digest_context(date: str, db: Database) -> dict[str, Any]:
    book_ids = {a.id: a.weread_book_id for a in load_accounts()}
    views = [_article_view(a, db, book_ids.get(a["source_id"], "")) for a in select_digest_articles(date, db)]
    groups = []
    for key, (label, color) in RECOMMENDATIONS.items():
        items = [v for v in views if v["recommendation"] == key]
        if items:
            items.sort(key=lambda item: item["score"], reverse=True)
            groups.append({"key": key, "label": label, "color": color, "items": items})
    counts = Counter()
    for view in views:
        counts[view["recommendation"]] += 1
        counts["papers"] += view.get("paper_count", 0)
        counts["repos"] += view.get("repo_count", 0)
    return {
        "date": date,
        "generated_at": local_now().strftime("%Y-%m-%d %H:%M"),
        "items": views,
        "groups": groups,
        "stats": {
            "items": len(views),
            "paper_items": counts["paper"],
            "project_items": counts["project"],
            "reading_items": counts["reading"],
            "papers": counts["papers"],
            "repos": counts["repos"],
            "sources": len({v.get("source_id") for v in views}),
            "downloaded": sum(1 for v in views for r in v["resources"] if r["downloaded"]),
            "ai_items": sum(1 for v in views if v.get("summary_source") == "ai"),
        },
        "empty": len(views) == 0,
        "base_url": "http://127.0.0.1:8765",
    }


def _render_markdown(context: dict[str, Any]) -> str:
    date = context["date"]
    stats = context["stats"]
    lines: list[str] = []
    lines.append(f"# PaperRadar 日报 · {date}")
    lines.append("")
    lines.append(
        f"> AI · 嵌入式 · FPGA ｜ 今日精选 **{stats['items']}** 条，"
        f"推荐论文 {stats['paper_items']} 条，开源项目 {stats['project_items']} 条，拓展阅读 {stats['reading_items']} 条。"
    )
    if stats.get("ai_items"):
        lines.append(">")
        lines.append(f"> 其中 {stats['ai_items']} 条摘要由已配置的大模型 API 生成。")
    lines.append("")
    if context["empty"]:
        lines.append("今天暂时没有符合筛选条件的文章。")
        lines.append("")
    for group in context["groups"]:
        lines.append(f"## {group['label']}")
        lines.append("")
        for view in group["items"]:
            title = (view.get("title") or "").replace("\n", " ").strip()
            url = view.get("url") or ""
            lines.append(f"### [{title}]({url})" if url else f"### {title}")
            meta_bits = [view.get("category_short"), view.get("source_name")]
            if view.get("published_display"):
                meta_bits.append(view["published_display"])
            if view.get("top_venue"):
                meta_bits.append(view["top_venue"])
            if view.get("score"):
                meta_bits.append(f"匹配度 {float(view['score']):.1f}")
            lines.append("")
            lines.append("· " + " · ".join(b for b in meta_bits if b))
            if view.get("tags"):
                lines.append("")
                lines.append("标签：" + " / ".join(str(t) for t in view["tags"]))
            lines.append("")
            lines.append(view.get("summary") or "")
            lines.append("")
            if url:
                lines.append(f"- **公众号原文**：{url}")
            if view.get("profile_url"):
                lines.append(f"- [公众号主页（微信内打开）]({view['profile_url']})")
            if view.get("local_article_link"):
                lines.append(f"- **本地正文快照**：[{view.get('local_article_link')}]({view.get('local_article_link')})")
            for resource in view.get("resources") or []:
                label = resource.get("kind_label") or resource.get("kind")
                title_line = f"- **{label}**：{resource.get('title') or ''}"
                if resource.get("details"):
                    title_line += f"（{resource['details']}）"
                lines.append(title_line)
                for link in resource.get("links") or []:
                    lines.append(f"  - [{link['label']}]({link['href']})")
                if resource.get("summary"):
                    lines.append(f"  - {truncate(str(resource['summary']), 220)}")
            lines.append("")
    lines.append("---")
    lines.append("")
    lines.append(f"生成时间：{context['generated_at']} ｜ PaperRadar 桌面客户端导出版")
    lines.append("")
    lines.append("> 摘要由规则提取（可选大模型 API）生成；点击论文/项目链接可溯源。")
    lines.append("")
    return "\n".join(lines)


def render_html(context: dict[str, Any]) -> str:
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=select_autoescape(["html", "xml"]),
    )
    template = env.get_template("digest_export.html")
    return template.render(**context)


def generate_digest_for_date(date: str, db: Database) -> dict[str, Any]:
    context = build_digest_context(date, db)
    DIGEST_DIR.mkdir(parents=True, exist_ok=True)
    html_path = DIGEST_DIR / f"{date}.html"
    md_path = DIGEST_DIR / f"{date}.md"
    html_path.write_text(render_html(context), encoding="utf-8")
    md_path.write_text(_render_markdown(context), encoding="utf-8")
    latest_html = DIGEST_DIR / "latest.html"
    latest_md = DIGEST_DIR / "latest.md"
    try:
        shutil.copyfile(html_path, latest_html)
        shutil.copyfile(md_path, latest_md)
    except Exception:
        pass
    return {
        "date": date,
        "files": [rel_path(html_path), rel_path(md_path), rel_path(latest_html), rel_path(latest_md)],
        "count": context["stats"]["items"],
        "context": context,
    }


def digest_preview(date: str, db: Database) -> dict[str, Any]:
    context = build_digest_context(date, db)
    return context


def article_view(uid: str, db: Database) -> dict[str, Any] | None:
    article = db.get_article(uid)
    if not article:
        return None
    book_id = next((a.weread_book_id for a in load_accounts() if a.id == article["source_id"]), "")
    return _article_view(article, db, book_id)
