"""离线验证凭证边界、资料库真实路由和每轮抓取统计。"""
import json
from unittest.mock import Mock

import pytest
import requests
from bs4 import BeautifulSoup

from radar import digest, llm, pipeline, web
from radar.config import Account
from radar.db import Database
from radar.trace import Tracer
from radar.weread import WeReadRiskError


@pytest.fixture()
def sandbox(tmp_path, monkeypatch):
    db = Database(tmp_path / "test.db")
    monkeypatch.setattr(web, "Database", lambda: db)
    monkeypatch.setattr(web, "RUN_STATUS_PATH", tmp_path / "status.json")
    monkeypatch.setattr(web, "DATA_DIR", tmp_path)
    monkeypatch.setattr(llm, "SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.setattr(digest, "DIGEST_DIR", tmp_path)
    monkeypatch.setattr(web, "DIGEST_DIR", tmp_path)
    monkeypatch.setattr(digest, "LIBRARY_DIR", tmp_path)
    monkeypatch.setattr(web, "LIBRARY_DIR", tmp_path)
    monkeypatch.setattr(pipeline.CredentialStore, "load", lambda self: None)
    return db, web.create_app().test_client()


def test_github_auth_is_scoped(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "fixture")
    tracer = Tracer(None, {})
    monkeypatch.setattr(tracer, "_wait", lambda: None)
    response = Mock(headers={}, status_code=200)
    send = Mock(return_value=response)
    monkeypatch.setattr(tracer.session, "get", send)
    tracer._github_get("https://api.github.com/repos/org/repo")
    assert "Authorization" in send.call_args.kwargs["headers"]
    assert "Authorization" not in tracer.session.headers
    tracer._github_get("https://example.org/repos/org/repo")
    assert send.call_count == 1


def test_api_switch_and_zero_limit(sandbox, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture")
    llm.save_settings({"api_key": "fixture", "max_calls_per_run": "0", "temperature": "0"})
    assert llm.load_settings().max_calls_per_run == 0
    assert llm.load_settings().temperature == 0
    with pytest.raises(llm.LLMError):
        llm.save_settings({"base_url": "https://example.org/v1"})
    assert llm.load_settings().base_url == "https://api.deepseek.com"
    llm.save_settings({"base_url": "https://example.org/v1", "clear_key": True})
    assert not llm.LLMClient().api_key
    llm.save_settings({"protocol": "ollama"})
    assert not llm.LLMClient().api_key


@pytest.mark.parametrize("protocol", llm.PROTOCOL_DEFAULTS)
def test_protocol_auth_and_temperature(protocol, monkeypatch):
    settings = llm.LLMSettings(**llm.PROTOCOL_DEFAULTS[protocol], enabled=True, protocol=protocol,
                               temperature=0.7, api_key="" if protocol == "ollama" else "fixture")
    client = llm.LLMClient(settings)
    response = Mock(status_code=200)
    body = json.dumps({"summary": "这是一个足够长的测试摘要，用来验证正常响应。"})
    response.json.return_value = {"choices": [{"message": {"content": body}}],
                                  "content": [{"type": "text", "text": body}],
                                  "candidates": [{"content": {"parts": [{"text": body}]}}],
                                  "message": {"content": body}}
    post = Mock(return_value=response)
    monkeypatch.setattr(client.session, "post", post)
    assert llm.summarize_article_with_llm(title="测试", feed_summary="", article_text="", client=client)
    request = post.call_args
    assert request.kwargs["allow_redirects"] is False
    assert "key=" not in request.args[0]
    payload = request.kwargs["json"]
    assert payload.get("options", payload.get("generationConfig", payload))["temperature"] == 0.7
    if protocol == "gemini":
        assert "x-goog-api-key" in request.kwargs["headers"]
    if protocol == "ollama":
        assert "Authorization" not in request.kwargs["headers"]
    for status in (302, 401):
        response.status_code = status
        response.json.return_value = {"error": {"message": "private-marker"}}
        with pytest.raises(llm.LLMError) as error:
            client.chat([])
        assert "private-marker" not in str(error.value)
    post.side_effect = requests.ConnectionError("private-marker")
    with pytest.raises(llm.LLMError) as error:
        client.chat([])
    assert "private-marker" not in str(error.value)


def test_write_session_and_origin(sandbox, monkeypatch):
    _, browser = sandbox
    page = browser.get("/discover")
    assert page.headers["Referrer-Policy"] == "same-origin"
    html = BeautifulSoup(page.data, "html.parser")
    token = html.select_one("meta[name=csrf-token]")["content"]
    assert browser.post("/api/run").status_code == 403
    headers = {"X-CSRF-Token": token}
    assert browser.post("/api/run", headers={**headers, "Origin": "https://example.org"}).status_code == 403
    assert browser.application.test_client().post("/api/run", headers=headers).status_code == 403
    assert browser.get("/", headers={"Host": "example.org"}).status_code == 403
    assert browser.post("/api/run", headers=headers, json={"days": -1}).status_code == 400
    form = {"_csrf": token, "protocol": "ollama"}
    assert browser.post("/api-settings", data=form, headers={"Origin": "null"}).status_code == 403
    assert browser.post("/api-settings", data=form, headers={"Origin": "http://localhost"}).status_code == 302
    monkeypatch.setattr(web.QRLoginManager, "start", lambda self: {"status": "waiting"})
    assert browser.post("/api/weread/qr/start", headers=headers).get_json()["ok"]
    assert browser.post("/api/weread/qr/cancel", headers=headers).get_json()["ok"]


def test_add_and_bind_with_session(sandbox, monkeypatch):
    _, browser = sandbox
    accounts = []
    monkeypatch.setattr(web, "load_accounts", lambda: list(accounts))
    monkeypatch.setattr(web, "save_accounts", lambda rows: accounts.__setitem__(slice(None), rows))
    monkeypatch.setattr(web, "resolve_book_id_from_url", lambda url: {"book_id": "MP_WXS_42"})
    browser.get("/discover")
    with browser.session_transaction() as session:
        token = session["_csrf"]
    headers = {"X-CSRF-Token": token, "Origin": "http://localhost"}
    added = browser.post("/api/accounts/add", headers=headers, json={
        "provider": "rss", "name": "测试源", "feed_url": "https://example.org/rss"})
    assert added.get_json()["ok"] and len(accounts) == 1
    accounts.append(Account("demo", "待绑定", provider="weread"))
    bound = browser.post("/sources/demo/bind", data={"_csrf": token, "article_url": "https://example.org"})
    assert bound.status_code == 302 and accounts[-1].weread_book_id == "MP_WXS_42"


def test_library_real_links_and_missing_files(sandbox, tmp_path):
    db, browser = sandbox
    for name in ("空 格.pdf", "metadata.json", "README.md", "code.zip"):
        (tmp_path / name).write_bytes(b"test")
    for name, kind, status, meta in [
        ("空 格.pdf", "paper", "downloaded", {}),
        ("metadata.json", "repo", "skipped_too_large", {"readme_path": "library/README.md"}),
        ("code.zip", "repo", "downloaded", {}),
        ("missing.pdf", "pdf", "downloaded", {}),
    ]:
        db.upsert_resource(dict(uid=name, kind=kind, status=status, meta=meta,
                                local_path="library/" + name, url="https://example.org"))
    page = BeautifulSoup(browser.get("/library").data, "html.parser")
    assert "文件缺失" in page.text and "超过下载上限" in page.text and "PDF / ZIP 2 个" in page.text
    assert len(page.select("[data-pdf-src]")) == 1
    links = page.select("a.local")
    assert len(links) == 4
    for link in links:
        assert "/library/library/" not in link["href"]
        assert browser.get(link["href"]).status_code == 200
    assert browser.get(page.select_one("[data-pdf-src]")["data-pdf-src"]).status_code == 200


def test_library_file_view_has_back_button_and_local_pdf_is_external(sandbox, tmp_path, monkeypatch):
    db, browser = sandbox
    (tmp_path / "papers").mkdir()
    pdf = tmp_path / "papers" / "demo.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    (tmp_path / "README.md").write_text("# 项目说明\n这是 README 内容", encoding="utf-8")
    (tmp_path / "meta.json").write_text('{"name":"demo","stars":3}', encoding="utf-8")
    db.upsert_resource({
        "uid": "arxiv:1234.5678", "kind": "paper", "url": "https://arxiv.org/abs/1234.5678",
        "title": "Demo Paper", "summary": "", "status": "downloaded",
        "local_path": "library/papers/demo.pdf",
        "meta": {"pdf_path": "library/papers/demo.pdf"},
    })
    db.upsert_resource({
        "uid": "repo:demo/repo", "kind": "repo", "url": "https://github.com/demo/repo",
        "title": "demo/repo", "summary": "", "status": "skipped_too_large",
        "local_path": "library/meta.json",
        "meta": {"readme_path": "library/README.md", "metadata_path": "library/meta.json"},
    })

    page = BeautifulSoup(browser.get("/library").data, "html.parser")
    readme = next(a for a in page.select("a.local") if a.get_text(strip=True) == "README")
    meta = next(a for a in page.select("a.local") if a.get_text(strip=True) == "元数据")
    assert readme["href"].startswith("/library/view/README.md")
    assert meta["href"].startswith("/library/view/meta.json")

    view = BeautifulSoup(browser.get(readme["href"]).data, "html.parser")
    assert "README 内容" in view.get_text()
    back = view.select_one(".back-link")
    assert back and back["href"] == "/library" and "返回资料库" in back.get_text()

    referred = BeautifulSoup(
        browser.get(readme["href"], headers={"Referer": "http://localhost/library?kind=repo"}).data,
        "html.parser",
    )
    assert referred.select_one(".back-link")["href"] == "/library?kind=repo"

    pdf_link = next(a for a in page.select("a.local") if a.get_text(strip=True) == "本地 PDF")
    assert pdf_link.has_attr("data-open-local-pdf")
    assert pdf_link["data-local-path"] == "papers/demo.pdf"
    assert pdf_link["href"].startswith("/library/papers/demo.pdf")
    assert browser.get(pdf_link["href"]).status_code == 200

    browser.get("/discover")
    with browser.session_transaction() as session:
        token = session["_csrf"]
    headers = {"X-CSRF-Token": token, "Origin": "http://localhost"}
    calls = []
    monkeypatch.setattr(web.os, "name", "nt")
    monkeypatch.setattr(web.os, "startfile", lambda path: calls.append(path), raising=False)
    opened = browser.post("/api/open-local-file", headers=headers, json={"path": "papers/demo.pdf"})
    assert opened.status_code == 200 and opened.get_json()["ok"] and calls == [str(pdf.resolve())]
    assert browser.post("/api/open-local-file", headers=headers, json={"path": "meta.json"}).status_code == 400
    assert browser.post("/api/open-local-file", headers=headers, json={"path": "../flask_secret.txt"}).status_code == 404


def test_digest_local_pdf_link_marked_external_and_reader_kept(sandbox, tmp_path):
    db, browser = sandbox
    (tmp_path / "papers").mkdir()
    (tmp_path / "papers" / "demo.pdf").write_bytes(b"%PDF-1.4 test")
    from radar.util import local_now
    today = local_now().strftime("%Y-%m-%d")
    db.insert_article({
        "uid": "u-demo", "source_id": "s1", "source_name": "测试源", "category": "ai",
        "title": "Demo Paper", "url": "https://example.com/demo", "summary": "摘要",
        "article_text": "正文", "content_path": "", "published_at": "", "first_seen_at": "",
        "digest_date": today, "score": 9.0, "qualifies": True, "top_venue": "", "tags": [], "status": "ok",
    })
    db.upsert_resource({
        "uid": "arxiv:1234.5678", "kind": "paper", "url": "https://arxiv.org/abs/1234.5678",
        "title": "Demo Paper", "summary": "", "status": "downloaded",
        "local_path": "library/papers/demo.pdf",
        "meta": {"pdf_path": "library/papers/demo.pdf"},
    })
    db.link_article_resource("u-demo", "arxiv:1234.5678")
    page = BeautifulSoup(browser.get("/").data, "html.parser")
    reader = page.select_one("button[data-pdf-reader]")
    local_pdf = next(a for a in page.select("a.local") if a.get_text(strip=True) == "本地 PDF")
    assert reader and reader.get_text(strip=True) == "右侧阅读 PDF"
    assert local_pdf.has_attr("data-open-local-pdf")
    assert local_pdf["data-local-path"] == "papers/demo.pdf"
    assert local_pdf["href"].startswith("/library/papers/demo.pdf")


def test_legacy_background_run(sandbox):
    db, browser = sandbox
    stats = {"sources": 18, "processed": 6, "qualified": 1, "downloads": 2,
             "source_errors": [{"source": str(i), "error": "未扫码登录 private-marker"} for i in range(12)]}
    db.finish_run(db.start_run(), "ok", stats)
    snap = browser.get("/api/status").get_json()
    assert "private-marker" not in str(snap)
    assert snap["status"] == "partial" and snap["health"]["successful"] == 6
    assert snap["stats"]["processed"] == 6
    assert "部分成功" in browser.get("/").get_data(as_text=True)


@pytest.mark.parametrize("mode,expected", [("mixed", "partial"), ("offline", "failed"), ("empty", "ok")])
def test_pipeline_health(sandbox, monkeypatch, mode, expected):
    db, browser = sandbox
    task = pipeline.Pipeline(db=db)
    task.accounts = [Account("one", "RSS", feed_url="https://example.org")]
    if mode == "mixed":
        task.accounts.extend([Account("two", "待绑定", provider="weread"),
                              Account("three", "待扫码", provider="weread", weread_book_id="MP_WXS_1")])
    def entries(*args, **kwargs):
        if mode == "offline":
            raise requests.ConnectionError("private-marker")
        return []
    monkeypatch.setattr(pipeline, "rss_entries", entries)
    stats = task.run(use_llm=False)
    assert stats["outcome"] == expected
    assert db.recent_runs(1)[0]["status"] == expected
    snap = browser.get("/api/status").get_json()
    assert "private-marker" not in str(snap)
    assert snap["status"] == {"failed": "error", "partial": "partial", "ok": "success"}[expected]
    if mode == "mixed":
        assert [r["status"] for r in stats["source_results"].values()] == ["empty", "unbound", "login"]


def test_limited_results_stop_weread(sandbox, monkeypatch):
    db, _ = sandbox
    task = pipeline.Pipeline(db=db)
    task.weread_client = Mock()
    task.accounts = [Account(k, k, provider="weread", weread_book_id="MP_WXS_1") for k in ("a", "b")]
    fetch = Mock(side_effect=WeReadRiskError("private-marker"))
    monkeypatch.setattr(pipeline, "weread_entries", fetch)
    stats = task.run(use_llm=False)
    assert fetch.call_count == 1
    assert all(row["status"] == "limited" for row in stats["source_results"].values())
    assert "private-marker" not in str(stats)


def test_active_and_abandoned_runs(sandbox):
    db, browser = sandbox
    with db.run_lock() as acquired:
        assert acquired
        run_id = db.start_run("2020-01-01T00:00:00+08:00")
        db.update_progress(run_id, {"phase": "preview", "resource_total": 3})
        another = web.create_app().test_client()
        assert another.get("/api/status").get_json()["running"]
        with pytest.raises(RuntimeError, match="已有抓取"):
            pipeline.Pipeline(db=db).run(use_llm=False)
    # 模拟进程退出，保留 running 行，锁已释放。
    state = browser.get("/api/status").get_json()
    assert not state["running"] and "中断" in state["message"]
    assert db.recent_runs(1)[0]["status"] == "interrupted"
    assert not BeautifulSoup(browser.get("/").data, "html.parser").select_one("#runButton").has_attr("disabled")


def test_preview_and_parallel_resources(sandbox, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event, Barrier
    from radar import trace, util

    db, browser = sandbox
    monkeypatch.setattr(pipeline, "LIBRARY_DIR", tmp_path / "library")
    monkeypatch.setattr(trace, "LIBRARY_DIR", tmp_path / "library")
    monkeypatch.setattr(util, "ROOT", tmp_path)
    monkeypatch.setattr(digest, "LIBRARY_DIR", tmp_path / "library")
    monkeypatch.setattr(web, "LIBRARY_DIR", tmp_path / "library")
    task = pipeline.Pipeline(db=db, settings={"max_downloads_per_run": 2, "save_repo_readme": False})
    task.accounts = [Account("a", "RSS")]
    html = ('<a href="https://arxiv.org/abs/2601.12345">论文</a>'
            '<a href="https://github.com/demo/repo">代码</a>' + "研究方法" * 200)
    entries = [{"uid": uid, "source_id": "a", "title": "测试论文", "content_html": html}
               for uid in ("one", "two", "one")]
    monkeypatch.setattr(pipeline, "rss_entries", lambda *a, **kw: entries)
    monkeypatch.setattr(Tracer, "_fetch_arxiv_meta", lambda *a: {"2601.12345": {"venue": "ICLR"}})
    monkeypatch.setattr(Tracer, "_github_repo_info", lambda *a: {"full_name": "demo/repo"})
    barrier = Barrier(3, timeout=8)
    release = Event()
    calls = []

    def download(self, url, dest, **kwargs):
        calls.append(url)
        barrier.wait()
        assert release.wait(8)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"x" * 1500)
        return {"ok": True}

    monkeypatch.setattr(Tracer, "_download_pdf", download)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(task.run, use_llm=False)
        try:
            barrier.wait()
            state = browser.get("/api/status").get_json()
            assert state["running"] and state["phase"] == "preview"
            assert state["stats"]["resource_total"] == 2
            home = BeautifulSoup(browser.get("/").data, "html.parser")
            assert len(home.select(".item-card")) == 1
            assert home.select_one('a[href="https://github.com/demo/repo"]')
            assert home.select_one('a[href="https://arxiv.org/abs/2601.12345"]')
            assert "等待处理" in home.get_text()
        finally:
            release.set()
        stats = future.result(timeout=8)
    assert stats["downloads"] == len(calls) == 2
    assert stats["processed"] == 2 and stats["skipped_existing"] == 1
    assert stats["preview_seconds"] <= stats["elapsed_seconds"]
    assert not browser.get("/api/status").get_json()["running"]
    for uid in ("one", "two"):
        assert db.get_article(uid)["top_venue"] == "ICLR"
        assert [r["status"] for r in db.get_resources(uid)] == ["downloaded", "downloaded"]
    assert "PDF 已下载" in browser.get("/").get_data(as_text=True)


def test_pending_link_survives_restart_without_snapshot(sandbox, monkeypatch):
    from radar.trace import preview_resource
    from radar.extract import classify_url

    db, _ = sandbox
    candidate = classify_url("https://github.com/demo/test")
    db.insert_article({"uid": "a", "title": "开源项目"}, previews=[preview_resource(candidate)])
    task = pipeline.Pipeline(db=db)
    task.accounts = [Account("one", "RSS")]
    monkeypatch.setattr(pipeline, "rss_entries", lambda *a, **kw: [])
    send = Mock(return_value={"not_found": True})
    monkeypatch.setattr(Tracer, "_github_repo_info", send)
    task.run(no_downloads=True, use_llm=False)
    assert not send.called
    stats = task.run(use_llm=False)
    assert send.call_count == stats["pending_retried"] == 1
    assert db.get_resources("a")[0]["status"] == "not_found"


def test_shared_download_budget():
    from concurrent.futures import ThreadPoolExecutor
    from radar.trace import TraceLimits

    limits = TraceLimits({"max_downloads_per_run": 3})
    workers = [Tracer(None, {}, limits) for _ in range(8)]
    with ThreadPoolExecutor(8) as pool:
        assert sum(pool.map(lambda worker: worker.budget.take(), workers)) == 3


def test_all_articles_and_profile_entry(sandbox):
    from radar.weread import wechat_profile_url
    db, browser = sandbox
    url = "https://mp.weixin.qq.com/s?__biz=MzIzMTcyMjM0MQ%3D%3D&mid=123"
    profile = wechat_profile_url(url)
    assert profile.startswith("https://mp.weixin.qq.com/mp/profile_ext?action=home&__biz=")
    assert profile == wechat_profile_url("", "MP_WXS_3231722341")
    assert not wechat_profile_url("https://example.org/s?__biz=MzIzMTcyMjM0MQ==")
    assert not wechat_profile_url("", "invalid")
    for uid, qualified in [("featured", True), ("other", False)]:
        db.insert_article({"uid": uid, "title": "标题" + uid, "source_name": "人工智能学社",
                           "digest_date": "2026-12-19", "url": url,
                           "qualifies": qualified, "score": 4.0})
    page = BeautifulSoup(browser.get("/?date=2026-12-19").data, "html.parser")
    assert len(page.select(".item-card")) == 1
    assert len(page.select(".article-index-row")) == 2
    assert page.select_one(".profile-link")["href"] == profile
    detail = BeautifulSoup(browser.get("/article/other").data, "html.parser")
    assert detail.select_one(".profile-link")["data-profile-qr"].startswith("data:image/png;base64,")
