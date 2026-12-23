from __future__ import annotations

import os
import shutil
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml

_PACKAGE_DIR = Path(__file__).resolve().parent.parent
_FROZEN = bool(getattr(sys, "frozen", False))
HOME_DIR = Path(
    os.environ.get("PAPERRADAR_HOME")
    or (Path(sys.executable).resolve().parent if _FROZEN else _PACKAGE_DIR)
).resolve()
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", _PACKAGE_DIR)).resolve()
ROOT = HOME_DIR
RESOURCE_DIR = BUNDLE_DIR
TEMPLATES_DIR = RESOURCE_DIR / "templates"
STATIC_DIR = RESOURCE_DIR / "static"
CONFIG_DIR = ROOT / "config"
DATA_DIR = ROOT / "data"
LIBRARY_DIR = ROOT / "library"
DIGEST_DIR = ROOT / "digests"
LOG_DIR = ROOT / "logs"
_CONFIG_SEEDED = False


def seed_config_if_needed() -> None:
    """打包后的 exe 首次运行时，把内置的默认配置复制到可写目录。"""
    global _CONFIG_SEEDED
    if _CONFIG_SEEDED:
        return
    _CONFIG_SEEDED = True
    try:
        if CONFIG_DIR.resolve() == (RESOURCE_DIR / "config").resolve():
            return
    except Exception:
        pass
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        source = RESOURCE_DIR / "config"
        if not source.exists():
            return
        for name in (
            "config.yaml",
            "accounts.yaml",
            "excluded_accounts.yaml",
            "public_account_catalog.json",
        ):
            src = source / name
            dst = CONFIG_DIR / name
            if src.exists() and not dst.exists():
                shutil.copyfile(src, dst)
    except Exception:
        pass

try:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env", override=False)
except Exception:
    pass

CATEGORY_ORDER = ["ai", "embedded", "fpga"]
CATEGORY_LABELS = {
    "ai": "人工智能",
    "embedded": "嵌入式 / 芯片",
    "fpga": "FPGA",
}
CATEGORY_SHORT = {"ai": "AI", "embedded": "嵌入式", "fpga": "FPGA"}
PROVIDER_LABELS = {"rss": "公开 RSS", "weread": "微信读书接入"}


@dataclass
class Account:
    id: str
    name: str
    category: str = "ai"
    provider: str = "rss"
    feed_url: str = ""
    weread_book_id: str = ""
    homepage: str = ""
    enabled: bool = True
    weight: float = 1.0
    tags: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["tags"] = list(self.tags or [])
        return data

    @property
    def category_label(self) -> str:
        return CATEGORY_LABELS.get(self.category, self.category)

    @property
    def provider_label(self) -> str:
        return PROVIDER_LABELS.get(self.provider, self.provider)

    @property
    def is_bound(self) -> bool:
        if self.provider == "rss":
            return bool(self.feed_url)
        if self.provider == "weread":
            return bool(self.weread_book_id)
        return False


def load_yaml(path: Path) -> dict[str, Any]:
    seed_config_if_needed()
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def save_yaml(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=110),
        encoding="utf-8",
    )


def load_global_config() -> dict[str, Any]:
    data = load_yaml(CONFIG_DIR / "config.yaml")
    data.setdefault("app", {})
    data.setdefault("fetch", {})
    data.setdefault("digest", {})
    data.setdefault("llm", {})
    return data


def load_accounts() -> list[Account]:
    data = load_yaml(CONFIG_DIR / "accounts.yaml")
    accounts: list[Account] = []
    for raw in data.get("accounts", []) or []:
        if not isinstance(raw, dict):
            continue
        accounts.append(
            Account(
                id=str(raw.get("id") or "").strip(),
                name=str(raw.get("name") or "").strip(),
                category=str(raw.get("category") or "ai").strip(),
                provider=str(raw.get("provider") or "rss").strip(),
                feed_url=str(raw.get("feed_url") or "").strip(),
                weread_book_id=str(raw.get("weread_book_id") or "").strip(),
                homepage=str(raw.get("homepage") or "").strip(),
                enabled=bool(raw.get("enabled", True)),
                weight=float(raw.get("weight") or 1.0),
                tags=[str(x) for x in (raw.get("tags") or [])],
            )
        )
    return accounts


def save_accounts(accounts: list[Account]) -> None:
    payload = {"accounts": [acc.to_dict() for acc in accounts]}
    save_yaml(CONFIG_DIR / "accounts.yaml", payload)


def get_account(account_id: str) -> Account | None:
    for acc in load_accounts():
        if acc.id == account_id:
            return acc
    return None


def new_account_id(name: str, existing_ids: set[str]) -> str:
    import hashlib
    import re

    ascii_part = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    base = ascii_part[:28] if ascii_part else "acc-" + hashlib.sha1(name.encode("utf-8")).hexdigest()[:8]
    candidate = base
    i = 2
    while candidate in existing_ids:
        candidate = f"{base}-{i}"
        i += 1
    return candidate


def ensure_dirs() -> None:
    seed_config_if_needed()
    for path in (DATA_DIR, LIBRARY_DIR, DIGEST_DIR, LOG_DIR):
        path.mkdir(parents=True, exist_ok=True)
    for sub in ("papers", "repos", "projects", "articles"):
        (LIBRARY_DIR / sub).mkdir(parents=True, exist_ok=True)


def fetch_settings() -> dict[str, Any]:
    cfg = load_global_config().get("fetch", {})
    return {
        "timeout_seconds": int(cfg.get("timeout_seconds") or 25),
        "user_agent": str(cfg.get("user_agent") or "Mozilla/5.0"),
        "initial_lookback_hours": int(cfg.get("initial_lookback_hours") or 168),
        "lookback_hours": int(cfg.get("lookback_hours") or 48),
        "max_articles_per_run": int(cfg.get("max_articles_per_run") or 80),
        "max_links_per_article": int(cfg.get("max_links_per_article") or 8),
        "max_downloads_per_run": int(cfg.get("max_downloads_per_run") or 20),
        "max_pdf_mb": float(cfg.get("max_pdf_mb") or 30),
        "max_repo_mb": float(cfg.get("max_repo_mb") or 40),
        "download_papers": bool(cfg.get("download_papers", True)),
        "download_repos": bool(cfg.get("download_repos", True)),
        "save_repo_readme": bool(cfg.get("save_repo_readme", True)),
        "weread_min_interval_seconds": float(cfg.get("weread_min_interval_seconds") or 0.9),
        "article_min_interval_seconds": float(cfg.get("article_min_interval_seconds") or 1.5),
        "http_min_interval_seconds": float(cfg.get("http_min_interval_seconds") or 0.8),
    }


def digest_settings() -> dict[str, Any]:
    cfg = load_global_config().get("digest", {})
    return {
        "max_items": int(cfg.get("max_items") or 0),
        "max_items_per_category": int(cfg.get("max_items_per_category") or 0),
        "min_score": float(cfg.get("min_score") or 2),
    }
