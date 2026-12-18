"""ADMIN_PASSWORD가 있으면 관리자 화면·API는 비밀번호가 필요하고, 고객·셀러 화면은 그대로 열려 있다"""
import base64
import main
from fastapi.testclient import TestClient

client = TestClient(main.app)


def basic(password, user="admin"):
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()}


def test_no_password_keeps_admin_open(monkeypatch):
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    assert client.get("/admin").status_code == 200
    assert client.get("/api/admin/sellers").status_code == 200


def test_password_protects_admin_pages_and_apis(monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD", "santa-1226")
    for path in ["/admin", "/dashboard", "/api/admin/sellers", "/api/admin/inquiries", "/api/stats"]:
        res = client.get(path)
        assert res.status_code == 401, path
        assert res.headers["www-authenticate"].startswith("Basic")
    assert client.get("/admin", headers=basic("wrong")).status_code == 401
    assert client.get("/admin", headers=basic("santa-1226")).status_code == 200
    assert client.get("/api/admin/sellers", headers=basic("santa-1226", user="누구든")).status_code == 200
    assert client.delete("/api/admin/inquiries").status_code == 401


def test_public_and_seller_pages_stay_open(monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD", "santa-1226")
    for path in ["/", "/feed", "/api/items", "/api/event", "/api/categories", "/sell?token=nope"]:
        assert client.get(path).status_code != 401, path


def test_admin_items_lists_all_and_requires_password(client, seller, monkeypatch):
    from conftest import make_item
    item_id = make_item(client, seller).json()["id"]
    ids = [i["id"] for i in client.get("/api/admin/items").json()]
    assert item_id in ids
    monkeypatch.setenv("ADMIN_PASSWORD", "secret")
    assert client.get("/api/admin/items").status_code == 401
