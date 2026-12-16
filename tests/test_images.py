"""
줄인 사진(/img/{size}/{파일명})과 사진 캐시 헤더.
"""
import io

from PIL import Image

import main
from conftest import make_item


def upload_photo(client, seller, size=(3000, 4000), exif_rotate=False):
    buf = io.BytesIO()
    img = Image.new("RGB", size, (200, 30, 30))
    if exif_rotate:
        exif = Image.Exif()
        exif[0x0112] = 6  # 휴대폰 세로 사진: 90도 돌려서 보여줘야 함
        img.save(buf, "JPEG", quality=95, exif=exif)
    else:
        img.save(buf, "JPEG", quality=95)
    data = {"token": seller, "category": "LP", "title": "사진 테스트", "description": "", "price": "10000"}
    files = {"image": ("photo.jpg", io.BytesIO(buf.getvalue()), "image/jpeg")}
    res = client.post("/api/items", data=data, files=files)
    assert res.status_code == 200, res.text
    item = client.get(f"/api/items/{res.json()['id']}").json()
    return item["image_path"].rsplit("/", 1)[-1], len(buf.getvalue())


def test_thumb_is_small_webp_and_cached(client, seller):
    name, original_bytes = upload_photo(client, seller)
    res = client.get(f"/img/thumb/{name}")
    assert res.status_code == 200
    assert res.headers["content-type"] == "image/webp"
    assert "immutable" in res.headers["cache-control"]
    assert len(res.content) < original_bytes / 5
    w, h = Image.open(io.BytesIO(res.content)).size
    assert max(w, h) == main.IMAGE_SIZES["thumb"]
    assert (w, h) == (450, 600)  # 비율 유지
    # 두 번째 요청은 저장해 둔 파일을 그대로 준다
    assert client.get(f"/img/thumb/{name}").content == res.content


def test_large_respects_phone_rotation(client, seller):
    name, _ = upload_photo(client, seller, size=(4000, 3000), exif_rotate=True)
    w, h = Image.open(io.BytesIO(client.get(f"/img/large/{name}").content)).size
    assert (w, h) == (900, 1200)  # 가로로 저장된 세로 사진 → 세로로 줄어든다


def test_small_photo_is_not_enlarged(client, seller):
    name, _ = upload_photo(client, seller, size=(300, 200))
    w, h = Image.open(io.BytesIO(client.get(f"/img/large/{name}").content)).size
    assert (w, h) == (300, 200)


def test_unreadable_image_falls_back_to_original(client, seller):
    res = make_item(client, seller)  # 가짜 JPEG 바이트
    name = client.get(f"/api/items/{res.json()['id']}").json()["image_path"].rsplit("/", 1)[-1]
    res = client.get(f"/img/thumb/{name}")
    assert res.status_code == 200
    assert res.content == b"\xff\xd8fake"


def test_bad_requests_are_404(client, seller):
    name, _ = upload_photo(client, seller, size=(100, 100))
    assert client.get(f"/img/huge/{name}").status_code == 404
    assert client.get("/img/thumb/nope.jpg").status_code == 404
    assert client.get("/img/thumb/..%2Fmain.py").status_code == 404


def test_original_upload_has_cache_header(client, seller):
    name, _ = upload_photo(client, seller, size=(100, 100))
    res = client.get(f"/uploads/{name}")
    assert res.status_code == 200
    assert "immutable" in res.headers["cache-control"]


def test_delete_removes_resized_files(client, seller):
    name, _ = upload_photo(client, seller, size=(800, 800))
    item_id = name.split(".")[0]
    client.get(f"/img/thumb/{name}")
    thumb = main.resized_path("thumb", name)
    assert thumb.is_file()
    res = client.delete(f"/api/items/{item_id}", params={"token": seller})
    assert res.status_code == 200, res.text
    assert not thumb.is_file()
    assert not (main.UPLOAD_DIR / name).is_file()


def test_upload_prepares_resized_images(client, seller):
    name, _ = upload_photo(client, seller, size=(1600, 1200))
    # 등록 응답 직후 백그라운드로 만들어 두므로, 첫 요청 전에 이미 파일이 있다
    for size in ("thumb", "large"):
        assert main.resized_path(size, name).is_file()


def test_upload_is_stored_as_zoom_size_jpeg(client, seller):
    name, original_bytes = upload_photo(client, seller, size=(3000, 4000))
    assert name.endswith(".jpg")
    stored = main.UPLOAD_DIR / name
    with Image.open(stored) as img:
        assert img.size == (1920, 2560)  # 긴 변 2560으로 줄여서 보관 (원본은 남기지 않음)
    # 확대 보기는 보관 사진을 그대로 준다 (따로 만들지 않음)
    res = client.get(f"/img/zoom/{name}")
    assert res.status_code == 200
    assert res.content == stored.read_bytes()
    assert not main.resized_path("zoom", name).exists()


def test_small_upload_is_not_enlarged(client, seller):
    name, _ = upload_photo(client, seller, size=(800, 600))
    with Image.open(main.UPLOAD_DIR / name) as img:
        assert img.size == (800, 600)


def test_too_big_upload_is_rejected(client, seller, monkeypatch):
    monkeypatch.setattr(main, "MAX_UPLOAD_BYTES", 1000)
    data = {"token": seller, "category": "LP", "title": "큰 파일", "description": "", "price": "10000"}
    files = {"image": ("big.jpg", io.BytesIO(b"\xff\xd8" + b"0" * 5000), "image/jpeg")}
    res = client.post("/api/items", data=data, files=files)
    assert res.status_code == 413


def test_ai_image_is_shrunk_to_1024():
    buf = io.BytesIO()
    Image.new("RGB", (3000, 4000), (10, 20, 30)).save(buf, "JPEG")
    small = main.shrink_for_ai(buf.getvalue())
    with Image.open(io.BytesIO(small)) as img:
        assert max(img.size) == main.AI_IMAGE_SIDE
    assert main.shrink_for_ai(b"not an image") is None


def test_ai_receives_small_image(client, monkeypatch):
    sent = {}

    class FakeMessages:
        def create(self, **kw):
            img = kw["messages"][0]["content"][0]["source"]
            sent["media_type"] = img["media_type"]
            sent["bytes"] = __import__("base64").b64decode(img["data"])
            class R:  # noqa: D401
                content = [type("T", (), {"text": '{"category":"LP","title":"t","description":"d"}'})()]
            return R()

    class FakeClient:
        def __init__(self, **kw):
            self.messages = FakeMessages()

    import anthropic
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(anthropic, "Anthropic", FakeClient)
    buf = io.BytesIO()
    Image.new("RGB", (2560, 1920), (200, 10, 10)).save(buf, "JPEG")
    res = client.post("/api/analyze", files={"image": ("p.jpg", buf.getvalue(), "image/jpeg")})
    assert res.status_code == 200
    with Image.open(io.BytesIO(sent["bytes"])) as img:
        assert img.size == (1024, 768)
    assert sent["media_type"] == "image/jpeg"
