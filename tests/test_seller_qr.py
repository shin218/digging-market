"""손님용 QR: 셀러 토큰 대신 되돌릴 수 없는 공개 키로 그 셀러 상품만 보여준다"""
from conftest import make_item

import main


def test_public_key_is_stable_and_not_the_token(client, seller):
    key = main.seller_public_key(seller)
    assert key == main.seller_public_key(seller) and len(key) == 10
    assert seller not in key and key not in seller


def test_items_carry_seller_key_but_never_token(client, seller):
    item_id = make_item(client, seller).json()["id"]
    item = client.get(f"/api/items/{item_id}").json()
    assert item["seller_key"] == main.seller_public_key(seller)
    assert "seller_token" not in item
    assert all(seller not in str(v) for v in item.values())


def test_admin_list_gives_guest_qr_key(client, seller):
    sellers = client.get("/api/admin/sellers", auth=("admin", "test-admin")).json()
    mine = next(s for s in sellers if s["token"] == seller)
    assert mine["public_key"] == main.seller_public_key(seller)


def test_guest_qr_page_loads(client, seller):
    res = client.get(f"/feed?seller={main.seller_public_key(seller)}")
    assert res.status_code == 200 and 'id="seller-filter"' in res.text
