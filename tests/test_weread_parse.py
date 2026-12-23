from __future__ import annotations

import pytest

from radar.weread import (
    SeenStore,
    WeReadClient,
    WeReadCredentials,
    WeReadRiskError,
    normalize_book_id,
    parse_articles_payload,
    parse_public_account_search,
)


def test_normalize_book_id():
    assert normalize_book_id("123456") == "MP_WXS_123456"
    assert normalize_book_id("MP_WXS_123456") == "MP_WXS_123456"


def test_parse_current_weread_payload():
    payload = {
        "data": [
            {
                "reviewId": "r1",
                "title": "论文解读",
                "createTime": 1700000000,
                "mpInfo": {
                    "title": "论文解读",
                    "content": "摘要",
                    "time": 1700000000,
                    "originalId": "AbCdEf123456",
                    "mp_name": "测试号",
                },
            }
        ]
    }
    articles = parse_articles_payload(payload, "MP_WXS_1")
    assert len(articles) == 1
    a = articles[0]
    assert a["review_id"] == "r1"
    assert a["url"] == "https://mp.weixin.qq.com/s/AbCdEf123456"
    assert a["fetch_url"] == a["url"]
    assert a["published_at"] == 1700000000


def test_parse_public_account_search_shapes():
    payload = {
        "books": [
            {"bookInfo": {"bookId": "MP_WXS_123", "title": "测试公众号", "intro": "介绍", "cover": "https://img"}},
            {"recordInfo": {"bookId": "MP_WXS_456", "title": "另一个号", "recordDesc": "描述"}},
            {"bookInfo": {"bookId": "MP_WXS_123", "title": "重复号"}},
            {"bookInfo": {"bookId": "3300000001", "title": "普通书"}},
        ]
    }
    accounts = parse_public_account_search(payload)
    assert [a["book_id"] for a in accounts] == ["MP_WXS_123", "MP_WXS_456"]
    assert accounts[0]["name"] == "测试公众号"
    assert accounts[1]["intro"] == "描述"


def test_parse_payload_restores_tilde_token():
    payload = {
        "data": [
            {
                "reviewId": "MP_WXS_42_fOA~lGhnopBNE6CSqFtzsw",
                "createTime": 1700000000,
                "mpInfo": {
                    "title": "带波浪号的短链",
                    "time": 1700000000,
                    "originalId": "fOA~lGhnopBNE6CSqFtzsw",
                },
            }
        ]
    }
    articles = parse_articles_payload(payload, "MP_WXS_42")
    assert len(articles) == 1
    assert articles[0]["url"] == "https://mp.weixin.qq.com/s/fOA_lGhnopBNE6CSqFtzsw"
    assert articles[0]["fetch_url"] == articles[0]["url"]


def test_get_articles_falls_back_to_cover_when_chapters_deprecated(monkeypatch):
    creds = WeReadCredentials(vid="123456", accessToken="token", skey="token")
    client = WeReadClient(creds, min_interval=0)
    calls = []

    def fake_get_json(path, params):
        calls.append(path)
        raise WeReadRiskError("微信读书返回错误 -2041")

    monkeypatch.setattr(client, "_get_json", fake_get_json)
    monkeypatch.setattr(
        client,
        "_get_web_json",
        lambda path, params: {
            "bookId": "MP_WXS_42",
            "name": "测试号",
            "title": "最新文章",
            "pic": "https://img/cover.jpg",
            "reviewId": "MP_WXS_42_AbC~dEf123456",
        },
    )
    monkeypatch.setattr(
        client,
        "get_review_single",
        lambda review_id: {
            "review": {
                "reviewId": review_id,
                "createTime": 1700000000,
                "mpInfo": {
                    "title": "最新文章",
                    "time": 1700000000,
                    "originalId": "AbC~dEf123456",
                    "mp_name": "测试号",
                    "content": "摘要",
                },
            }
        },
    )
    articles = client.get_articles("MP_WXS_42")
    assert calls == ["/mp/chapters"]
    assert len(articles) == 1
    article = articles[0]
    assert article["review_id"] == "MP_WXS_42_AbC~dEf123456"
    assert article["url"] == "https://mp.weixin.qq.com/s/AbC_dEf123456"
    assert article["published_at"] == 1700000000

    # 同一客户端后续公众号直接走封面接口，不重复探测已下线的目录接口
    articles = client.get_articles("MP_WXS_42")
    assert len(articles) == 1
    assert calls == ["/mp/chapters"]


def test_get_articles_empty_cover(monkeypatch):
    creds = WeReadCredentials(vid="123456", accessToken="token", skey="token")
    client = WeReadClient(creds, min_interval=0)
    client._chapters_deprecated = True
    monkeypatch.setattr(client, "_get_web_json", lambda path, params: {})
    assert client.get_articles("MP_WXS_42") == []


def test_seen_store_roundtrip(tmp_path):
    store = SeenStore(tmp_path / "seen.json")
    assert store.load() == {}
    data = {"chapters_deprecated": True, "accounts": {"a": {"review_id": "MP_WXS_1_x"}}}
    store.save(data)
    assert store.load() == data


def test_get_articles_skips_review_single_for_known_entry(monkeypatch):
    creds = WeReadCredentials(vid="123456", accessToken="token", skey="token")
    client = WeReadClient(creds, min_interval=0)
    client._chapters_deprecated = True
    review_id = "MP_WXS_42_AbC~dEf123456"

    def fail_review_single(review_id):
        raise AssertionError("已入库文章不应再请求 /review/single")

    monkeypatch.setattr(client, "_get_web_json", lambda path, params: {
        "bookId": "MP_WXS_42",
        "name": "测试号",
        "title": "旧文章",
        "reviewId": review_id,
    })
    monkeypatch.setattr(client, "get_review_single", fail_review_single)
    articles = client.get_articles(
        "MP_WXS_42",
        known_entries={
            review_id: {
                "url": "https://mp.weixin.qq.com/s/AbC_dEf123456",
                "title": "旧文章",
                "published_at": "2026-12-14T16:26:44+08:00",
            }
        },
    )
    assert len(articles) == 1
    article = articles[0]
    assert article["review_id"] == review_id
    assert article["url"] == "https://mp.weixin.qq.com/s/AbC_dEf123456"
    assert article["fetch_url"] == "https://mp.weixin.qq.com/s/AbC_dEf123456"
    assert article["published_at"] == 1797236804
