from __future__ import annotations

from radar.catalog import search_catalog


def test_catalog_search_partial():
    results = search_catalog("机器之心")
    assert results
    assert any(item["name"] == "机器之心" for item in results)
    assert all(item["feed_url"].startswith("https://") for item in results)


def test_catalog_search_empty():
    assert search_catalog("") == []
