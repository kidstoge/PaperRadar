from __future__ import annotations

import hashlib
import html as html_lib
import json
import os
import re
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

import requests
from bs4 import BeautifulSoup

from .config import ROOT

TRACKING_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "fbclid", "gclid", "yclid", "mc_cid", "mc_eid", "spm", "scm",
    "from", "isappinstalled", "scene", "subscene", "share_source",
    "share_medium", "share_plat", "share_session_id", "share_tag",
    "chksm", "mpshare", "srcid", "sharer_shareinfo", "sharer_shareinfo_first",
}


# ---------------------------------------------------------------------------
# 时间
# ---------------------------------------------------------------------------

def local_now() -> datetime:
    return datetime.now().astimezone()


def iso_now() -> str:
    return local_now().isoformat(timespec="seconds")


def to_local(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone()


def parse_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return to_local(value)
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 1e12:
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts).astimezone()
        except Exception:
            return None
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
        return to_local(dt)
    except Exception:
        pass
    try:
        from email.utils import parsedate_to_datetime

        dt = parsedate_to_datetime(text)
        return to_local(dt)
    except Exception:
        return None


def struct_time_to_datetime(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        import calendar

        ts = calendar.timegm(value)
        return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone()
    except Exception:
        return None


def date_compact(value: datetime | str | None) -> str:
    dt = parse_datetime(value) if not isinstance(value, datetime) else value
    if not dt:
        return local_now().strftime("%Y-%m-%d")
    return dt.astimezone().strftime("%Y-%m-%d")


# ---------------------------------------------------------------------------
# 文本
# ---------------------------------------------------------------------------

def clean_text(text: str) -> str:
    if not text:
        return ""
    text = html_lib.unescape(str(text))
    text = text.replace("\u200b", "").replace("\ufeff", "").replace("\xa0", " ")
    text = re.sub(r"[ \t\u3000]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def html_to_text(html: str) -> str:
    if not html:
        return ""
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "noscript", "svg", "nav", "footer", "iframe"]):
        tag.decompose()
    # 尽可能保留段落分隔
    for tag in soup.find_all(["p", "br", "li", "h1", "h2", "h3", "h4", "div", "section", "tr"]):
        tag.insert_after("\n")
    text = soup.get_text("\n")
    lines = [clean_text(line) for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def html_to_paragraphs(html: str) -> list[str]:
    text = html_to_text(html)
    return [p.strip() for p in text.splitlines() if p.strip()]


def truncate(text: str, length: int, suffix: str = "…") -> str:
    text = (text or "").strip()
    if len(text) <= length:
        return text
    return text[: max(0, length - 1)].rstrip() + suffix


def strip_hashtags(text: str) -> str:
    return re.sub(r"#\s*[^#\s][^#]{0,30}\s*", "", text or "")


def safe_filename(name: str, max_length: int = 70) -> str:
    name = clean_text(name)
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    if not name:
        name = "untitled"
    return name[:max_length].rstrip(" .") or "untitled"


# ---------------------------------------------------------------------------
# URL
# ---------------------------------------------------------------------------

def _clean_url_param(value: str) -> str:
    return value.strip()


def canonicalize_url(url: str) -> str:
    url = html_lib.unescape(str(url or "").strip())
    if not url:
        return ""
    url = url.strip(" \t\r\n<>\"'")
    if url.startswith("//"):
        url = "https:" + url
    if not re.match(r"^https?://", url, re.I):
        return ""
    try:
        parsed = urlparse(url)
        scheme = parsed.scheme.lower()
        host = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port
        netloc = host
        if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
            netloc = f"{host}:{port}"
        path = parsed.path or "/"
        query_pairs = parse_qsl(parsed.query, keep_blank_values=True)
        query_pairs = [(k, v) for k, v in query_pairs if k.lower() not in TRACKING_PARAMS]
        # 去掉无意义的重复参数，但保留公众号 __biz/mid/idx/sn 等必要参数
        query = urlencode(query_pairs, doseq=True)
        return urlunparse((scheme, netloc, path, "", query, ""))
    except Exception:
        return url


def normalize_arxiv_id(value: str) -> str:
    value = (value or "").strip()
    value = value.replace("arXiv:", "").replace("arxiv:", "")
    value = re.sub(r"v\d+$", "", value)
    return value


def arxiv_id_from_url(url: str) -> str:
    m = re.search(
        r"arxiv\.org/(?:abs|pdf|html)/([0-9]{4}\.[0-9]{4,5})(?:v\d+)?",
        url or "",
        re.I,
    )
    if m:
        return normalize_arxiv_id(m.group(1))
    m = re.search(r"huggingface\.co/papers/([0-9]{4}\.[0-9]{4,5})", url or "", re.I)
    if m:
        return normalize_arxiv_id(m.group(1))
    return ""


def url_hash(url: str) -> str:
    return hashlib.sha1((canonicalize_url(url) or url).encode("utf-8")).hexdigest()


def title_hash(title: str, extra: str = "") -> str:
    raw = f"{extra}|{(title or '').strip().lower()}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def join_url(base: str, href: str) -> str:
    try:
        return urljoin(base, html_lib.unescape(str(href or "").strip()))
    except Exception:
        return ""


def unwrap_redirect(url: str) -> str:
    """从常见的跳转参数里取出目标地址。"""
    try:
        parsed = urlparse(url)
        pairs = dict(parse_qsl(parsed.query))
        for key in ("url", "u", "target", "redirect", "redirect_url", "to"):
            val = pairs.get(key)
            if val and re.match(r"^https?://", val, re.I):
                return val
    except Exception:
        pass
    return url


# ---------------------------------------------------------------------------
# 文件 / JSON
# ---------------------------------------------------------------------------

def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def atomic_write_json(path: Path, data: Any) -> None:
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2))


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json(path: Path, data: Any) -> None:
    atomic_write_json(path, data)


def rel_path(path: Path | str) -> str:
    try:
        return str(Path(path).resolve().relative_to(ROOT)).replace("\\", "/")
    except Exception:
        return str(path)


def abs_path(path: str | Path) -> Path:
    p = Path(path)
    return p if p.is_absolute() else (ROOT / p)


# ---------------------------------------------------------------------------
# HTTP / 下载
# ---------------------------------------------------------------------------

def make_session(user_agent: str) -> requests.Session:
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": user_agent,
            "Accept": "*/*",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        }
    )
    return session


class RateLimiter:
    def __init__(self, min_interval: float = 0.0):
        self.min_interval = max(0.0, float(min_interval))
        self.last = 0.0

    def wait(self) -> None:
        if not self.last:
            self.last = time.monotonic()
            return
        remaining = self.min_interval - (time.monotonic() - self.last)
        if remaining > 0:
            time.sleep(remaining)
        self.last = time.monotonic()


def request_json(
    session: requests.Session,
    method: str,
    url: str,
    *,
    timeout: float = 25,
    retries: int = 2,
    retry_delay: float = 2.0,
    **kwargs: Any,
) -> Any:
    last_error: Exception | None = None
    for attempt in range(retries + 1):
        try:
            response = session.request(method, url, timeout=timeout, **kwargs)
            if response.status_code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(retry_delay * (attempt + 1))
                continue
            response.raise_for_status()
            return response.json()
        except Exception as exc:
            last_error = exc
            if attempt < retries:
                time.sleep(retry_delay * (attempt + 1))
    if last_error:
        raise last_error
    raise RuntimeError("request failed")


def request_text(
    session: requests.Session,
    method: str,
    url: str,
    *,
    timeout: float = 25,
    retries: int = 2,
    retry_delay: float = 2.0,
    **kwargs: Any,
) -> requests.Response:
    last_error: Exception | None = None
    for attempt in range(retries + 1):
        try:
            response = session.request(method, url, timeout=timeout, **kwargs)
            if response.status_code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(retry_delay * (attempt + 1))
                continue
            response.raise_for_status()
            return response
        except Exception as exc:
            last_error = exc
            if attempt < retries:
                time.sleep(retry_delay * (attempt + 1))
    if last_error:
        raise last_error
    raise RuntimeError("request failed")


def download_file(
    session: requests.Session,
    url: str,
    dest: Path,
    *,
    max_bytes: int,
    timeout: float = 40,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    """流式下载并限制大小；失败时清理临时文件。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    try:
        with session.get(url, stream=True, timeout=timeout, headers=headers, allow_redirects=True) as response:
            if response.status_code >= 400:
                return {"ok": False, "error": f"HTTP {response.status_code}", "status_code": response.status_code}
            content_length = response.headers.get("content-length")
            if content_length and content_length.isdigit():
                expected = int(content_length)
                if expected > max_bytes:
                    return {
                        "ok": False,
                        "error": f"文件过大: {expected / 1024 / 1024:.1f} MB > {max_bytes / 1024 / 1024:.1f} MB",
                        "too_large": True,
                    }
            written = 0
            with open(tmp, "wb") as fh:
                for chunk in response.iter_content(chunk_size=256 * 1024):
                    if not chunk:
                        continue
                    written += len(chunk)
                    if written > max_bytes:
                        return {
                            "ok": False,
                            "error": f"文件超过上限 {max_bytes / 1024 / 1024:.1f} MB",
                            "too_large": True,
                        }
                    fh.write(chunk)
            if written == 0:
                return {"ok": False, "error": "下载内容为空"}
            os.replace(tmp, dest)
            return {
                "ok": True,
                "bytes": written,
                "content_type": response.headers.get("content-type", ""),
                "final_url": response.url,
            }
    except Exception as exc:
        return {"ok": False, "error": "下载失败：" + type(exc).__name__}
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except Exception:
                pass


def copy_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)
