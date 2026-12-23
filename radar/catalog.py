from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .config import CONFIG_DIR

CATALOG_PATH = CONFIG_DIR / "public_account_catalog.json"
_CACHE: dict[str, Any] | None = None
_CACHE_MTIME = 0.0


def _load() -> dict[str, Any]:
    global _CACHE, _CACHE_MTIME
    try:
        mtime = CATALOG_PATH.stat().st_mtime
    except OSError:
        return {"accounts": []}
    if _CACHE is not None and mtime == _CACHE_MTIME:
        return _CACHE
    try:
        data = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
        if isinstance(data, list):
            data = {"accounts": data}
        if not isinstance(data, dict):
            data = {"accounts": []}
    except Exception:
        data = {"accounts": []}
    _CACHE = data
    _CACHE_MTIME = mtime
    return data


def catalog_meta() -> dict[str, Any]:
    data = _load()
    return {
        "source": data.get("source") or "",
        "source_url": data.get("source_url") or "",
        "updated_at": data.get("updated_at") or "",
        "count": len(data.get("accounts") or []),
    }


def search_catalog(query: str, limit: int = 20) -> list[dict[str, Any]]:
    q = (query or "").strip().lower()
    if not q:
        return []
    scored: list[tuple[int, int, dict[str, Any]]] = []
    for item in _load().get("accounts") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        lowered = name.lower()
        if lowered == q:
            score = 100
        elif lowered.startswith(q):
            score = 80
        elif q in lowered:
            score = 60
        else:
            # 支持“机器之心 开源”式的多词查询
            parts = [p for p in q.replace("，", " ").replace(",", " ").split() if p]
            if not parts or not all(part in lowered for part in parts):
                continue
            score = 45
        scored.append((score, len(name), {"name": name, "feed_url": str(item.get("feed_url") or "")}))
    scored.sort(key=lambda x: (-x[0], x[1], x[2]["name"]))
    result = []
    for _, _, item in scored[:max(1, int(limit))]:
        result.append(
            {
                "name": item["name"],
                "feed_url": item["feed_url"],
                "source": "catalog",
                "provider": "rss",
            }
        )
    return result
