from __future__ import annotations

import pytest


@pytest.fixture()
def client():
    from radar.web import create_app

    app = create_app()
    app.config.update(TESTING=True)
    browser = app.test_client()
    browser.get("/discover")
    with browser.session_transaction() as session:
        browser.environ_base["HTTP_X_CSRF_TOKEN"] = session["_csrf"]
    return browser


def test_pages(client):
    for path in ("/", "/history", "/sources", "/discover", "/wechat", "/api-settings", "/library", "/pdf-viewer", "/api/status"):
        response = client.get(path)
        assert response.status_code == 200, path


def test_discover_catalog_search_without_login(client):
    response = client.get("/api/accounts/search?q=机器")
    assert response.status_code == 200
    data = response.get_json()
    assert data["ok"]
    assert any("机器" in item["name"] for item in data["catalog"])
    assert data["weread"] == []
    assert data["weread_error"]


def test_add_account_validation(client):
    response = client.post("/api/accounts/add", json={"name": "", "provider": "rss"})
    assert response.status_code == 400
    assert response.get_json()["ok"] is False


def test_api_settings_rejects_bad_protocol(client):
    response = client.post(
        "/api-settings",
        data={"enabled": "1", "protocol": "not-a-protocol"},
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "保存失败" in response.get_data(as_text=True) or "不支持" in response.get_data(as_text=True)


def test_run_api_validation(client):
    response = client.post("/api/run", json={"days": -1})
    assert response.status_code == 400
    assert response.get_json()["ok"] is False


def test_local_pdf_reader_url_has_no_duplicate_library_prefix(client, tmp_path, monkeypatch):
    from radar.web import _webify_item
    from radar import digest

    monkeypatch.setattr(digest, "LIBRARY_DIR", tmp_path)
    pdf = tmp_path / "papers/2026/Test Paper.pdf"
    pdf.parent.mkdir(parents=True)
    pdf.write_bytes(b"%PDF-")

    item = {
        "uid": "test-pdf-item",
        "resources": [
            {
                "kind": "paper",
                "title": "Test Paper",
                "meta": {"pdf_path": "library/papers/2026/Test Paper.pdf"},
                "links": [],
            }
        ],
    }
    with client.application.test_request_context("/"):
        _webify_item(item)
    reader_url = item["resources"][0]["reader_url"]
    assert reader_url.startswith("/library/papers/2026/")
    assert "/library/library/" not in reader_url
