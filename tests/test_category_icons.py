"""
카테고리 이모지 AI 추천.
"""
import main


def test_clean_emoji_list_keeps_only_short_unique_emoji():
    raw = ["📷", "🎞️", "📷", "camera", "1", "", "📸", "🎥", "🎬"]
    assert main._clean_emoji_list(raw) == ["📷", "🎞️", "📸", "🎥"]
    assert main._clean_emoji_list("📷") == []


def test_no_api_key_returns_empty(client, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    res = client.post("/api/admin/categories/suggest-icons", json={"name": "필름카메라"})
    assert res.status_code == 200
    assert res.json() == {"icons": []}


def test_suggest_returns_ai_icons(client, monkeypatch):
    seen = {}

    def fake(name):
        seen["name"] = name
        return ["📷", "🎞️"]

    monkeypatch.setattr(main, "suggest_category_icons", fake)
    res = client.post("/api/admin/categories/suggest-icons", json={"name": "  필름카메라  "})
    assert res.json() == {"icons": ["📷", "🎞️"]}
    assert seen["name"] == "필름카메라"


def test_blank_name_skips_ai(client, monkeypatch):
    monkeypatch.setattr(main, "suggest_category_icons", lambda name: (_ for _ in ()).throw(AssertionError("called")))
    assert client.post("/api/admin/categories/suggest-icons", json={"name": "   "}).json() == {"icons": []}


def test_suggest_requires_admin_password(client, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD", "secret")
    assert client.post("/api/admin/categories/suggest-icons", json={"name": "LP"}).status_code == 401
