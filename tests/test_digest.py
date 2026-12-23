from __future__ import annotations

from datetime import datetime

from radar.db import Database
from radar.digest import build_digest_context, render_html


def _article(uid: str, title: str, score: float = 5.0):
    return {
        "uid": uid,
        "source_id": "s1",
        "source_name": "测试源",
        "category": "ai",
        "title": title,
        "url": f"https://example.com/{uid}",
        "summary": "这是一个简短摘要。",
        "article_text": "正文",
        "content_path": "",
        "published_at": "",
        "first_seen_at": "",
        "digest_date": "2026-01-01",
        "score": score,
        "qualifies": True,
        "top_venue": "",
        "tags": ["论文"],
        "status": "ok",
    }


def test_digest_dedupes_shared_resources(tmp_path):
    db = Database(tmp_path / "test.db")
    db.insert_article(_article("a", "高分文章", 9.0))
    db.insert_article(_article("b", "低分文章", 5.0))
    resource = {
        "uid": "repo:demo/repo",
        "kind": "repo",
        "url": "https://github.com/demo/repo",
        "title": "demo/repo",
        "summary": "",
        "meta": {"stars": 10},
        "local_path": "",
        "status": "linked",
    }
    db.upsert_resource(resource)
    db.link_article_resource("a", resource["uid"])
    db.link_article_resource("b", resource["uid"])
    ctx = build_digest_context("2026-01-01", db)
    titles = [item["title"] for item in ctx["items"]]
    assert titles == ["高分文章"]


def test_html_digest_renders_stats(tmp_path):
    db = Database(tmp_path / "test2.db")
    db.insert_article(_article("c", "一篇论文"))
    ctx = build_digest_context("2026-01-01", db)
    html = render_html(ctx)
    assert "今日精选" in html
    assert "built-in method" not in html


def test_title_classification_and_cache(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace
    from radar import pipeline
    from radar.digest import _render_markdown

    db = Database(tmp_path / "titles.db")
    for uid, title, score in [("a", "一个工具", 9), ("b", "新方法", 8), ("c", "开源工具箱", 7)]:
        db.insert_article(dict(_article(uid, title, score), raw={"feed_summary": "私有摘要"}))
    calls = []

    class Client:
        settings = SimpleNamespace(max_calls_per_run=1)

        def is_ready(self):
            return True

        def chat(self, messages, **options):
            calls.append(json.loads(messages[0]["content"]))
            return '{"1":"paper","0":"project","2":"unknown"}'

    monkeypatch.setattr(pipeline, "LLMClient", Client)
    task = pipeline.Pipeline.__new__(pipeline.Pipeline)
    task.db = db
    task.digest_settings = {}
    stats = task._apply_llm_summaries("2026-01-01")
    assert stats["classified"] == 2 and stats["calls"] == 1
    assert db.get_article("a")["raw"]["feed_summary"] == "私有摘要"
    for uid in "abc":
        db.update_article(uid, summary_source="ai")
    assert task._apply_llm_summaries("2026-01-01")["calls"] == 0
    assert calls == [{"0": "一个工具", "1": "新方法", "2": "开源工具箱"}]
    ctx = build_digest_context("2026-01-01", db)
    assert {g["key"]: [x["uid"] for x in g["items"]] for g in ctx["groups"]} == {
        "paper": ["b"], "project": ["a", "c"]
    }
    for output in (render_html(ctx), _render_markdown(ctx)):
        assert "推荐的论文" in output and "有用的开源项目" in output


def test_title_classification_handles_bad_results():
    from unittest.mock import Mock
    from radar.llm import classify_titles
    from radar.digest import recommendation_kind

    client = Mock()
    client.chat.return_value = '{"0": [], "1":"project", "3":"paper"}'
    assert classify_titles(client, ["a", "b", "c"]) == {1: "project"}
    client.chat.return_value = "bad response"
    assert classify_titles(client, ["a"]) == {}
    both = [{"kind": "repo"}, {"kind": "paper"}]
    assert recommendation_kind({"resources": both, "title": "顶会论文开源"}) == "paper"
    assert recommendation_kind({"resources": both, "title": "开源框架"}) == "project"


def test_unlimited_reading_and_optional_limits(tmp_path, monkeypatch):
    from radar import digest
    db = Database(tmp_path / "reading.db")
    for i in range(19):
        db.insert_article(dict(_article(str(i), f"硬件设计指南 {i}"), tags=[]))
    settings = {"max_items": 0, "max_items_per_category": 0}
    monkeypatch.setattr(digest, "digest_settings", lambda: settings)
    ctx = build_digest_context("2026-01-01", db)
    assert ctx["stats"]["reading_items"] == 19
    assert "拓展阅读" in render_html(ctx)
    settings["max_items_per_category"] = 5
    assert len(digest.select_digest_articles("2026-01-01", db)) == 5
    settings.update(max_items=3, max_items_per_category=0)
    assert len(digest.select_digest_articles("2026-01-01", db)) == 3


def test_shared_link_keeps_article_with_new_resource(tmp_path):
    db = Database(tmp_path / "reading.db")
    for uid, score in [("one", 8), ("two", 7)]:
        db.insert_article(_article(uid, uid, score))
        db.upsert_resource({"uid": "shared", "kind": "repo"})
        db.link_article_resource(uid, "shared")
    db.upsert_resource({"uid": "extra", "kind": "paper"})
    db.link_article_resource("two", "extra")
    assert build_digest_context("2026-01-01", db)["stats"]["items"] == 2
