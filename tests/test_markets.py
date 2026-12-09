import main
from fastapi.testclient import TestClient

client = TestClient(main.app)


def test_default_market_keeps_digging_branding(monkeypatch):
    monkeypatch.delenv("MARKET", raising=False)
    page = client.get("/").text
    assert "<title>Digging Market</title>" in page
    assert "/static/themes/" not in page


def test_market_26_applies_name_theme_and_hero(monkeypatch):
    monkeypatch.setenv("MARKET", "26")
    page = client.get("/").text
    assert "<title>산타 퇴근 후, 플리마켓</title>" in page
    assert "/static/themes/26/theme.css" in page
    assert "hero-26" in page and "footer-26" in page
    assert "<!-- HERO -->" not in page
    assert 'content="#E8141B"' in page
    assert "Digging Market" not in client.get("/feed").text


def test_market_25_event_defaults_yield_to_admin_settings(monkeypatch):
    monkeypatch.setenv("MARKET", "25")
    assert client.get("/api/event").json()["event_date"] == "12.25 (금)"
    client.post("/api/admin/event", json={"event_date": "12.25 (금) 저녁", "event_time": "", "event_place": ""})
    try:
        assert client.get("/api/event").json()["event_date"] == "12.25 (금) 저녁"
    finally:
        client.post("/api/admin/event", json={"event_date": "", "event_time": "", "event_place": ""})


def test_manifest_follows_market(monkeypatch):
    monkeypatch.setenv("MARKET", "26")
    m = client.get("/manifest.webmanifest").json()
    assert m["name"] == "산타 퇴근 후, 플리마켓" and m["theme_color"] == "#E8141B"


def test_unknown_market_falls_back(monkeypatch):
    monkeypatch.setenv("MARKET", "99")
    assert main.current_market_id() == "digging"


def test_denied_page_is_themed_and_403(monkeypatch):
    monkeypatch.setenv("MARKET", "25")
    res = client.get("/sell?token=nope")
    assert res.status_code == 403 and "Macha Fleamarket" in res.text


def test_config_reports_market(monkeypatch):
    monkeypatch.setenv("MARKET", "25")
    assert client.get("/api/config").json()["market"] == "25"


def test_static_assets_have_version_for_cache_busting(monkeypatch):
    monkeypatch.setenv("MARKET", "25")
    page = client.get("/my?token=x").text
    assert f'/static/style.css?v={main.ASSET_VERSION}"' in page
    assert f'/static/themes/25/theme.css?v={main.ASSET_VERSION}"' in page
    assert f'/static/seller-tabs.js?v={main.ASSET_VERSION}"' in page


def test_each_market_has_its_own_favicon_and_app_icons(monkeypatch):
    monkeypatch.setenv("MARKET", "26")
    page = client.get("/").text
    assert 'href="/static/themes/26/icons/favicon.png"' in page
    assert 'href="/static/themes/26/icons/apple-touch-icon.png"' in page
    assert all("/static/themes/26/icons/" in i["src"] for i in client.get("/manifest.webmanifest").json()["icons"])
    assert client.get("/static/themes/26/icons/favicon.ico").status_code == 200
    monkeypatch.delenv("MARKET")
    assert 'href="/static/favicon.png"' in client.get("/").text  # 기본(디깅마켓)은 기존 아이콘
