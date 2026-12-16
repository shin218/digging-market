"""
상품 사진 여러 장 (최대 5장, 보낸 순서 = 보여줄 순서, 첫 장이 대표).
"""
import io

from PIL import Image

import main

FORM = {"category": "LP", "title": "여러 장", "description": "", "price": "10000"}


def jpeg(color, size=(400, 300)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "JPEG")
    return buf.getvalue()


def post_photos(client, seller, n, field="images"):
    files = [(field, (f"p{i}.jpg", io.BytesIO(jpeg((i * 40, 0, 0))), "image/jpeg")) for i in range(n)]
    return client.post("/api/items", data={**FORM, "token": seller}, files=files)


def test_multiple_photos_keep_order_and_cover(client, seller):
    res = post_photos(client, seller, 3)
    assert res.status_code == 200, res.text
    item = client.get(f"/api/items/{res.json()['id']}").json()
    assert len(item["images"]) == 3
    assert item["image_path"] == item["images"][0]  # 대표 사진 = 첫 장
    # 보낸 순서대로 저장됐는지: 각 사진의 색으로 확인
    reds = []
    for path in item["images"]:
        with Image.open(main.UPLOAD_DIR / path.rsplit("/", 1)[-1]) as img:
            reds.append(img.convert("RGB").getpixel((10, 10))[0])
    assert reds == sorted(reds)


def test_more_than_five_is_rejected(client, seller):
    res = post_photos(client, seller, 6)
    assert res.status_code == 400
    assert "5장" in res.json()["detail"]


def test_old_single_image_field_still_works(client, seller):
    res = post_photos(client, seller, 1, field="image")
    assert res.status_code == 200
    item = client.get(f"/api/items/{res.json()['id']}").json()
    assert item["images"] == [item["image_path"]]


def test_no_photo_is_rejected(client, seller):
    res = client.post("/api/items", data={**FORM, "token": seller})
    assert res.status_code == 400


def test_delete_removes_every_photo(client, seller):
    item_id = post_photos(client, seller, 3).json()["id"]
    paths = client.get(f"/api/items/{item_id}").json()["images"]
    files = [main.UPLOAD_DIR / p.rsplit("/", 1)[-1] for p in paths]
    assert all(f.is_file() for f in files)
    assert client.delete(f"/api/items/{item_id}", params={"token": seller}).status_code == 200
    assert not any(f.exists() for f in files)


def test_list_includes_images(client, seller):
    item_id = post_photos(client, seller, 2).json()["id"]
    listed = {i["id"]: i for i in client.get("/api/items").json()}
    assert len(listed[item_id]["images"]) == 2
