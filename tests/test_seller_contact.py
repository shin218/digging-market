"""
셀러 연락 수단: 인스타그램 아이디와 연락처(전화번호) 중 하나는 필수.
둘 다 있으면 구매자 화면은 인스타를 우선 보여준다(프론트), 서버는 둘 다 내려준다.
"""
from conftest import make_item, buyer


def create(client, booth, insta="", phone=""):
    return client.post("/api/admin/sellers", json={
        "seller_name": f"셀러{booth}", "booth_number": booth, "contact_link": insta, "contact_phone": phone,
    })


def test_registration_requires_instagram_or_phone(client):
    res = create(client, "1")
    assert res.status_code == 400
    assert "인스타그램 아이디나 연락처" in res.json()["detail"]
    assert create(client, "2", insta="only_insta").status_code == 200
    assert create(client, "3", phone="010-1111-2222").status_code == 200


def test_phone_is_normalized_and_validated(client):
    token = create(client, "1", phone="01012345678").json()["token"]
    sellers = {s["token"]: s for s in client.get("/api/admin/sellers").json()}
    assert sellers[token]["contact_phone"] == "010-1234-5678"
    assert create(client, "2", phone="연락주세요").status_code == 400
    assert create(client, "3", phone="123").status_code == 400


def test_duplicate_phone_is_warning_only(client):
    create(client, "1", phone="010-5555-6666")
    res = create(client, "2", phone="01055556666")
    assert res.status_code == 200
    assert any("같은 연락처" in w for w in res.json()["warnings"])


def test_seller_and_admin_cannot_remove_both_contacts(client):
    token = create(client, "1", insta="minji").json()["token"]
    assert client.patch(f"/api/sellers/{token}", json={"seller_name": "민지", "contact_link": ""}).status_code == 400
    res = client.patch(f"/api/sellers/{token}", json={"seller_name": "민지", "contact_link": "", "contact_phone": "010-2222-3333"})
    assert res.status_code == 200 and res.json()["contact_phone"] == "010-2222-3333"
    bad = client.patch(f"/api/admin/sellers/{token}", json={"seller_name": "민지", "booth_number": "1"})
    assert bad.status_code == 400


def test_buyer_sees_seller_phone_on_item_and_after_purchase(client):
    token = create(client, "1", phone="010-7777-8888").json()["token"]
    item_id = make_item(client, token).json()["id"]
    assert client.get(f"/api/items/{item_id}").json()["contact_phone"] == "010-7777-8888"
    res = client.post(f"/api/items/{item_id}/buy-now", json=buyer(1))
    assert res.status_code == 200
    assert res.json()["contact_phone"] == "010-7777-8888"
    assert res.json()["contact_link"] == ""
