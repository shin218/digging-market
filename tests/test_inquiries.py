"""문의 남기기: 구매자 → 셀러 단방향, 셀러에게만 구매자 연락처가 보인다"""
from conftest import make_item, buyer


def ask(client, item_id, n=1, message="사이즈 몇인가요?"):
    return client.post(f"/api/items/{item_id}/inquiries", json=buyer(n, message=message))


def test_buyer_leaves_inquiry_and_only_that_seller_sees_it(client, seller):
    item_id = make_item(client, seller).json()["id"]
    assert ask(client, item_id).status_code == 200

    inbox = client.get(f"/api/sellers/{seller}/inquiries").json()
    assert len(inbox) == 1
    assert inbox[0]["message"] == "사이즈 몇인가요?"
    assert inbox[0]["buyer_contact"] == "insta_1"
    assert inbox[0]["item_title"] == "Abbey Road"

    other = client.post("/api/admin/sellers", json={"seller_name": "다른셀러", "booth_number": "8", "contact_link": "other"}).json()["token"]
    assert client.get(f"/api/sellers/{other}/inquiries").json() == []
    assert client.get("/api/sellers/not-a-token/inquiries").status_code == 403
    assert "insta_1" not in client.get(f"/api/items/{item_id}").text  # 공개 상품 정보에는 안 나감


def test_message_is_validated(client, seller):
    item_id = make_item(client, seller).json()["id"]
    assert ask(client, item_id, message="   ").status_code == 400
    assert ask(client, item_id, message="가" * 301).status_code == 400


def test_cooldown_and_open_limit(client, seller, clock):
    item_id = make_item(client, seller).json()["id"]
    assert ask(client, item_id).status_code == 200
    assert ask(client, item_id).status_code == 429  # 30초 안에 또 보냄
    for _ in range(2):
        clock.advance(seconds=31)
        assert ask(client, item_id).status_code == 200
    clock.advance(seconds=31)
    assert ask(client, item_id).status_code == 429  # 답을 기다리는 문의가 3건
    assert ask(client, item_id, n=2).status_code == 200  # 다른 구매자는 상관없음


def test_seller_marks_answered(client, seller):
    item_id = make_item(client, seller).json()["id"]
    inquiry_id = ask(client, item_id).json()["id"]
    res = client.patch(f"/api/sellers/{seller}/inquiries/{inquiry_id}", json={"status": "answered"})
    assert res.status_code == 200
    assert client.get(f"/api/sellers/{seller}/inquiries").json()[0]["status"] == "answered"
    assert client.patch(f"/api/sellers/someone-else/inquiries/{inquiry_id}", json={"status": "open"}).status_code == 404


def test_cannot_ask_about_sold_out_item(client, seller):
    item_id = make_item(client, seller).json()["id"]
    client.post(f"/api/items/{item_id}/buy-now", json=buyer(9))
    client.patch(f"/api/items/{item_id}/status", json={"token": seller, "status": "sold_out"})
    assert ask(client, item_id).status_code == 409


def test_seller_replies_in_app_and_buyer_sees_it(client, seller):
    item_id = make_item(client, seller).json()["id"]
    inquiry_id = ask(client, item_id).json()["id"]
    token = buyer(1)["buyer_token"]

    mine = client.get(f"/api/buyers/{token}/inquiries").json()
    assert mine[0]["reply"] is None
    assert "buyer_contact" not in mine[0]
    activity = client.get(f"/api/buyers/{token}/activity").json()
    assert activity[0]["id"] == item_id and activity[0]["my_inquiry"] == "waiting" and activity[0]["my_state"] is None

    assert client.post(f"/api/sellers/{seller}/inquiries/{inquiry_id}/reply", json={"reply": " "}).status_code == 400
    assert client.post(f"/api/sellers/other/inquiries/{inquiry_id}/reply", json={"reply": "네"}).status_code == 404
    res = client.post(f"/api/sellers/{seller}/inquiries/{inquiry_id}/reply", json={"reply": "M 사이즈예요"})
    assert res.status_code == 200

    assert client.get(f"/api/buyers/{token}/inquiries").json()[0]["reply"] == "M 사이즈예요"
    assert client.get(f"/api/buyers/{token}/activity").json()[0]["my_inquiry"] == "replied"
    assert client.get(f"/api/sellers/{seller}/inquiries").json()[0]["status"] == "answered"
    assert client.get(f"/api/buyers/{buyer(2)['buyer_token']}/inquiries").json() == []  # 다른 구매자는 못 봄


def test_public_qna_hides_contact_and_masks_name(client, seller):
    item_id = make_item(client, seller).json()["id"]
    ask(client, item_id, n=1, message="사이즈 몇인가요?")
    inquiry_id = client.get(f"/api/sellers/{seller}/inquiries").json()[0]["id"]
    client.post(f"/api/sellers/{seller}/inquiries/{inquiry_id}/reply", json={"reply": "M이에요"})

    qna = client.get(f"/api/items/{item_id}/inquiries").json()  # 아무나(토큰 없이) 조회
    assert len(qna) == 1
    assert qna[0]["asker"] == "구***" and qna[0]["reply"] == "M이에요" and qna[0]["mine"] is False
    assert "insta_1" not in client.get(f"/api/items/{item_id}/inquiries").text
    assert "buyer_token" not in qna[0]


def test_private_inquiry_only_visible_to_asker(client, seller):
    item_id = make_item(client, seller).json()["id"]
    res = client.post(f"/api/items/{item_id}/inquiries", json=buyer(1, message="5천원 깎아주실 수 있나요?", is_private=True))
    assert res.status_code == 200
    assert client.get(f"/api/items/{item_id}/inquiries").json() == []
    mine = client.get(f"/api/items/{item_id}/inquiries", params={"buyer_token": buyer(1)["buyer_token"]}).json()
    assert len(mine) == 1 and mine[0]["is_private"] and mine[0]["mine"]
    assert client.get(f"/api/sellers/{seller}/inquiries").json()[0]["is_private"] == 1


def test_phone_number_blocked_in_public_inquiry_only(client, seller):
    item_id = make_item(client, seller).json()["id"]
    for text in ["연락주세요 010-1234-5678", "01012345678로 문자 주세요", "02 123 4567"]:
        res = client.post(f"/api/items/{item_id}/inquiries", json=buyer(1, message=text))
        assert res.status_code == 400 and "셀러에게만 보이기" in res.json()["detail"]
    assert ask(client, item_id, message="3시에 가면 2024년 버전도 있나요? 가격 15000원 맞죠?").status_code == 200
    assert client.post(f"/api/items/{item_id}/inquiries",
                       json=buyer(2, message="010-1234-5678로 연락 부탁해요", is_private=True)).status_code == 200


def test_seller_hides_and_admin_deletes(client, seller):
    item_id = make_item(client, seller).json()["id"]
    inquiry_id = ask(client, item_id, message="장난 글").json()["id"]
    assert client.patch(f"/api/sellers/other/inquiries/{inquiry_id}/hidden", json={"hidden": True}).status_code == 404
    assert client.patch(f"/api/sellers/{seller}/inquiries/{inquiry_id}/hidden", json={"hidden": True}).status_code == 200
    assert client.get(f"/api/items/{item_id}/inquiries").json() == []

    ids = [q["id"] for q in client.get("/api/admin/inquiries").json()]
    assert inquiry_id in ids  # 숨겨도 운영자에겐 보임
    assert client.delete(f"/api/admin/inquiries/{inquiry_id}").status_code == 200
    assert inquiry_id not in [q["id"] for q in client.get("/api/admin/inquiries").json()]
    ask(client, item_id, n=3)
    assert client.delete("/api/admin/inquiries").json()["deleted"] >= 1
    assert client.get("/api/admin/inquiries").json() == []
