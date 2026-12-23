from __future__ import annotations

import calendar
import logging
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlparse

import feedparser
import requests
from bs4 import BeautifulSoup

from .config import Account
from .util import (
    RateLimiter,
    canonicalize_url,
    clean_text,
    html_to_text,
    local_now,
    make_session,
    parse_datetime,
    struct_time_to_datetime,
    title_hash,
    url_hash,
)

logger = logging.getLogger(__name__)

CHALLENGE_MARKERS = (
    "当前环境异常，完成验证后即可继续访问",
    "访问过于频繁",
    "操作频繁",
    "环境异常",
)


class ArticleFetchError(RuntimeError):
    pass


class ArticleBlockedError(ArticleFetchError):
    pass


def is_wechat_article_url(url: str) -> bool:
    try:
        parsed = urlparse(url or "")
        return (parsed.hostname or "").lower() == "mp.weixin.qq.com" and parsed.path.startswith("/s")
    except Exception:
        return False


def _entry_content(entry: Any) -> str:
    candidates: list[str] = []
    content = entry.get("content")
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict):
                value = item.get("value") or item.get("summary") or ""
                if value:
                    candidates.append(str(value))
    for key in ("summary", "description"):
        value = entry.get(key)
        if value:
            candidates.append(str(value))
    # 取最长字段
    return max(candidates, key=len) if candidates else ""


def _entry_summary(entry: Any) -> str:
    for key in ("summary", "description"):
        value = entry.get(key)
        if value:
            text = html_to_text(str(value))
            if text:
                return text
    return ""


def _entry_published(entry: Any) -> datetime | None:
    for key in ("published_parsed", "updated_parsed", "created_parsed"):
        value = entry.get(key)
        dt = struct_time_to_datetime(value)
        if dt:
            return dt
    for key in ("published", "updated", "created"):
        dt = parse_datetime(entry.get(key))
        if dt:
            return dt
    return None


def rss_entries(
    account: Account,
    since: datetime,
    timeout: float = 25,
    ua: str = "Mozilla/5.0",
    session: requests.Session | None = None,
) -> list[dict[str, Any]]:
    if not account.feed_url:
        raise RuntimeError(f"公众号 {account.name} 未配置 feed_url")
    session = session or make_session(ua)
    response = session.get(account.feed_url, timeout=timeout)
    response.raise_for_status()
    feed = feedparser.parse(response.content)
    entries = feed.get("entries") or []
    if not entries and (feed.get("bozo") or not feed.get("version")):
        raise RuntimeError("RSS 返回内容无法解析")
    result: list[dict[str, Any]] = []
    for entry in entries:
        try:
            title = clean_text(str(entry.get("title") or ""))
            link = canonicalize_url(str(entry.get("link") or ""))
            if not title:
                continue
            published = _entry_published(entry)
            if published and published < since:
                continue
            if not published:
                # 没有日期的条目在首次运行中可能只是旧内容，跳过以免污染日报
                published = local_now()
            content_html = _entry_content(entry)
            summary = _entry_summary(entry)
            entry_id = str(entry.get("id") or link or title)
            uid = url_hash(link) if link else title_hash(title, account.id)
            result.append(
                {
                    "uid": uid,
                    "entry_id": entry_id,
                    "source_id": account.id,
                    "source_name": account.name,
                    "category": account.category,
                    "title": title,
                    "url": link,
                    "summary": summary,
                    "content_html": content_html,
                    "published_at": published,
                    "provider": "rss",
                }
            )
        except Exception as exc:
            logger.warning("解析 RSS 条目失败 %s: %s", account.name, exc)
    result.sort(key=lambda item: item["published_at"], reverse=True)
    return result


def weread_entries(
    account: Account,
    client: Any,
    since: datetime,
    *,
    known_entries: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    if not account.weread_book_id:
        raise RuntimeError(f"公众号 {account.name} 尚未绑定微信读书 ID")
    if known_entries:
        articles = client.get_articles(account.weread_book_id, count=30, known_entries=known_entries)
    else:
        articles = client.get_articles(account.weread_book_id, count=30)
    result: list[dict[str, Any]] = []
    for article in articles:
        try:
            ts = int(article.get("published_at") or 0)
            if ts:
                published = datetime.fromtimestamp(ts).astimezone()
            else:
                published = None
            if published and published < since:
                continue
            if not published:
                # 无发布时间很难判断新旧，保守地跳过
                continue
            title = clean_text(article.get("title") or "")
            if not title:
                continue
            url = article.get("url") or ""
            fetch_url = article.get("fetch_url") or url
            uid = url_hash(url) if url else title_hash(title, account.id)
            result.append(
                {
                    "uid": uid,
                    "entry_id": article.get("review_id") or url or title,
                    "review_id": article.get("review_id") or "",
                    "source_id": account.id,
                    "source_name": account.name,
                    "category": account.category,
                    "title": title,
                    "url": url,
                    "fetch_url": fetch_url,
                    "summary": clean_text(article.get("summary") or ""),
                    "content_html": "",
                    "published_at": published,
                    "provider": "weread",
                    "original_id": article.get("original_id") or "",
                }
            )
        except Exception as exc:
            logger.warning("解析微信读书文章失败 %s: %s", account.name, exc)
    result.sort(key=lambda item: item["published_at"], reverse=True)
    return result


def fetch_article_content(url: str, *, timeout: float = 25, ua: str = "Mozilla/5.0") -> dict[str, Any]:
    if not is_wechat_article_url(url):
        raise ArticleFetchError("只支持 mp.weixin.qq.com/s... 的公众号文章链接")
    session = make_session(ua)
    session.headers.update({"Referer": "https://mp.weixin.qq.com/"})
    response = session.get(url, timeout=timeout, allow_redirects=True)
    final_url = response.url
    if "wappoc_appmsgcaptcha" in final_url or "captcha" in final_url.lower():
        raise ArticleBlockedError("微信要求环境验证（验证码），未尝试绕过")
    if response.status_code == 429:
        raise ArticleBlockedError("微信返回 429，请求过于频繁")
    response.raise_for_status()
    text = response.text
    for marker in CHALLENGE_MARKERS:
        if marker in text:
            raise ArticleBlockedError("微信文章页要求人工验证，未尝试绕过；请稍后重试")
    soup = BeautifulSoup(text, "lxml")
    content = soup.select_one("#js_content") or soup.select_one(".rich_media_content")
    if content is None:
        raise ArticleFetchError("页面中未找到 #js_content，可能不是普通图文文章或已触发限制")
    for node in content.select("script, style, iframe, object, embed, form"):
        node.decompose()
    for node in content.find_all(True):
        for attr in list(node.attrs):
            if attr.lower().startswith("on"):
                del node.attrs[attr]
        for attr in ("href", "src"):
            value = node.get(attr)
            if isinstance(value, str) and value.strip().lower().startswith("javascript:"):
                del node.attrs[attr]
    for img in content.select("img"):
        data_src = img.get("data-src") or img.get("data-original")
        if data_src and not img.get("src"):
            img["src"] = data_src
    title_node = soup.select_one("#activity-name") or soup.select_one("h1.rich_media_title")
    title = ""
    if title_node:
        title = clean_text(title_node.get_text(" ", strip=True))
    if not title:
        meta = soup.find("meta", attrs={"property": "og:title"})
        if meta:
            title = clean_text(str(meta.get("content") or ""))
    account_node = soup.select_one("#js_name") or soup.select_one(".rich_media_meta_nickname")
    account_name = clean_text(account_node.get_text(" ", strip=True)) if account_node else ""
    return {
        "url": final_url,
        "title": title,
        "account_name": account_name,
        "html": str(content),
        "text": html_to_text(str(content)),
    }


def fetch_rss_article_if_needed(entry: dict[str, Any], *, timeout: float = 25, ua: str = "Mozilla/5.0") -> None:
    """对少数只给出摘要的 RSS，尝试补抓正文；微信长链通常会被验证，失败不抛出。"""
    if entry.get("content_html") and len(entry["content_html"]) > 800:
        return
    url = entry.get("url") or ""
    if not url or is_wechat_article_url(url):
        return
    try:
        session = make_session(ua)
        response = session.get(url, timeout=timeout)
        response.raise_for_status()
        soup = BeautifulSoup(response.text, "lxml")
        content = (
            soup.select_one("article")
            or soup.select_one(".article-content")
            or soup.select_one(".post-content")
            or soup.select_one("main")
            or soup.select_one("#content")
        )
        if content:
            entry["content_html"] = str(content)
    except Exception:
        pass
