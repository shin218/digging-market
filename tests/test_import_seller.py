"""다른 마켓에서 셀러 가져오기: 손님용 QR 링크로 판매중 상품을 사진째 복사"""
import io
import json
import threading

import pytest
from PIL import Image

import main

ORIGIN = "https://christmas-market-2bjb.onrender.com"
KEY = "abcdef1234"


def jpeg(color="#c33"):
    buf = io.BytesIO()
    Image.new("RGB", (800, 600), color).save(buf, "JPEG")
    return buf.getvalue()


@pytest.fixture
def source(monkeypatch):
    items = [
        {"id": "a1", "seller_key": KEY, "seller_name": "눈사람 레코드", "category": "LP", "title": "최신 LP",
         "description": "설명", "price": 15000, "quantity": 2, "sale_type": "fixed",
         "image_path": "/uploads/a1.jpg", "images": ["/uploads/a1.jpg", "/uploads/a1-1.jpg"]},
        {"id": "a2", "seller_key": KEY, "seller_name": "눈사람 레코드", "category": "포스터", "title": "옛날 포스터",
         "description": "", "price": 8000, "sale_type": "fixed", "image_path": "/uploads/a2.jpg", "images": ["/uploads/a2.jpg"]},
        {"id": "b1", "seller_key": "ffffffffff", "seller_name": "다른 셀러", "category": "LP", "title": "남의 상품",
         "price": 1000, "sale_type": "fixed", "image_path": "/uploads/b1.jpg", "images": ["/uploads/b1.jpg"]},
    ]
    cats = [{"name": "LP", "icon": "💿"}, {"name": "포스터", "icon": "🖼️"}]

    def fake_fetch(url, limit=0):
        if url.startswith(f"{ORIGIN}/api/items"):
            return json.dumps(items).encode()
        if url == f"{ORIGIN}/api/categories":
            return json.dumps(cats).encode()
        if url.startswith(f"{ORIGIN}/uploads/"):
            return jpeg()
        raise AssertionError(url)

    monkeypatch.setattr(main, "_fetch", fake_fetch)
    # 백그라운드 스레드를 바로 실행
    monkeypatch.setattr(threading, "Thread", lambda target, args, daemon: type(
        "T", (), {"start": lambda self: target(*args)})())
    return items


def test_import_copies_only_that_sellers_items(client, source):
    res = client.post("/api/admin/import-seller", json={
        "source_url": f"{ORIGIN}/feed?seller={KEY}", "booth_number": "7", "contact_link": "snowman_rec"})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["seller_name"] == "눈사람 레코드" and body["total"] == 2
    job = client.get(f"/api/admin/import-seller/{body['job_id']}").json()
    assert job["done"] and job["imported"] == 2 and job["failed"] == 0
    assert job["new_categories"] == ["포스터"]  # 이 마켓에 없던 카테고리는 새로 만들어짐

    mine = client.get(f"/api/sellers/{body['token']}/items").json()
    mine = mine if isinstance(mine, list) else mine.get("items", mine)
    titles = {i["title"]: i for i in mine}
    assert set(titles) == {"최신 LP", "옛날 포스터"}  # 남의 상품은 안 옴
    lp = titles["최신 LP"]
    assert lp["quantity"] == 2 and len(lp["images"]) == 2 and lp["booth_number"] == "7"
    assert client.get(lp["image_path"]).status_code == 200  # 사진이 실제로 저장됨
    # 원래 순서 유지: 최근 등록(목록 첫 번째)이 더 최근
    assert lp["created_at"] > titles["옛날 포스터"]["created_at"]


def test_import_rejects_bad_links(client, source):
    for url in ["http://christmas-market-2bjb.onrender.com/feed?seller=abcdef1234",
                "https://evil.example.com/feed?seller=abcdef1234",
                f"{ORIGIN}/sell?token=abcdef1234",
                f"{ORIGIN}/feed?seller=nope"]:
        res = client.post("/api/admin/import-seller", json={"source_url": url, "booth_number": "7", "contact_link": "x"})
        assert res.status_code == 400, url


def test_import_unknown_seller(client, source):
    res = client.post("/api/admin/import-seller", json={
        "source_url": f"{ORIGIN}/feed?seller=0000000000", "booth_number": "7", "contact_link": "x"})
    assert res.status_code == 404
