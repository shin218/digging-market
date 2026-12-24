"""상품 공유 링크 /i/{id}: 카톡이 읽는 미리보기 태그(사진·이름·가격) + 상세로 이동"""
import re

from conftest import make_item


def og(html, key):
    m = re.search(rf'<meta property="og:{key}" content="([^"]*)"', html)
    return m.group(1) if m else None


def test_share_page_has_preview_and_redirect(client, seller):
    item_id = make_item(client, seller, title="필름 카메라 <Trip 35>", price=120000).json()["id"]
    res = client.get(f"/i/{item_id}")
    assert res.status_code == 200
    page = res.text
    assert og(page, "title") == "필름 카메라 &lt;Trip 35&gt; · 120,000원"  # 이름이 HTML로 깨지지 않게
    assert og(page, "image").endswith(".jpg") and "/og/item/" in og(page, "image")
    assert og(page, "url").endswith(f"/i/{item_id}")
    assert f"/feed?item={item_id}" in page  # 열면 상세로


def test_share_title_marks_sold_and_reserved(client, seller):
    item_id = make_item(client, seller, title="LP").json()["id"]
    client.patch(f"/api/items/{item_id}/status", json={"token": seller, "status": "sold_out"})
    assert og(client.get(f"/i/{item_id}").text, "title").startswith("[판매완료] ")


def test_unknown_item_goes_to_feed(client):
    res = client.get("/i/nope", follow_redirects=False)
    assert res.status_code == 302 and res.headers["location"] == "/feed"


def test_og_images_are_jpeg(client, seller):
    from PIL import Image
    import main
    item_id = make_item(client, seller).json()["id"]
    name = client.get(f"/api/items/{item_id}").json()["image_path"].rsplit("/", 1)[-1]
    Image.new("RGB", (1600, 1200), "#c33").save(main.UPLOAD_DIR / name, "JPEG")  # 진짜 사진으로 바꿔치기
    image = og(client.get(f"/i/{item_id}").text, "image")
    path = image[image.index("/og/"):]
    res = client.get(path)
    assert res.status_code == 200 and res.content[:3] == b"\xff\xd8\xff"  # JPEG
    res = client.get("/og/market.jpg")
    assert res.status_code == 200 and res.headers["content-type"].startswith("image/")


def test_market_home_has_preview_tags(client):
    page = client.get("/").text
    assert og(page, "title") and og(page, "image").endswith("/og/market.jpg")


def test_share_count(client, seller):
    item_id = make_item(client, seller).json()["id"]
    assert client.get(f"/api/items/{item_id}").json()["shares"] == 0
    for _ in range(3):
        assert client.post(f"/api/items/{item_id}/share").status_code == 200
    assert client.get(f"/api/items/{item_id}").json()["shares"] == 3
    assert client.post("/api/items/nope/share").status_code == 404
    mine = client.get(f"/api/sellers/{seller}/items").json()
    mine = mine if isinstance(mine, list) else mine.get("items", mine)
    assert next(i for i in mine if i["id"] == item_id)["shares"] == 3
