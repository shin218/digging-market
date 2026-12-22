"""손님 예약 취소: 예약한 기기에서만, 판매완료 전까지. 취소하면 바로 판매중 + 셀러 알림"""
import main
from conftest import make_item, buyer


def reserve(client, seller, n=1):
    item_id = make_item(client, seller).json()["id"]
    assert client.post(f"/api/items/{item_id}/buy-now", json=buyer(n)).status_code == 200
    return item_id


def cancel(client, item_id, n=1):
    return client.post(f"/api/items/{item_id}/cancel-reservation", json={"buyer_token": buyer(n)["buyer_token"]})


def test_buyer_cancels_and_item_is_available_again(client, seller, monkeypatch):
    sent = []
    monkeypatch.setattr(main, "notify_seller", lambda *a: sent.append(a))
    item_id = reserve(client, seller)
    assert client.get(f"/api/items/{item_id}").json()["status"] == "reserved"
    assert cancel(client, item_id).json() == {"status": "available"}
    assert client.get(f"/api/items/{item_id}").json()["status"] == "available"
    assert sent[-1][1].startswith("↩️ 예약 취소")
    # 다른 손님이 바로 다시 예약할 수 있다
    assert client.post(f"/api/items/{item_id}/buy-now", json=buyer(2)).status_code == 200


def test_only_the_reserving_buyer_can_cancel(client, seller):
    item_id = reserve(client, seller, n=1)
    assert cancel(client, item_id, n=2).status_code == 404
    assert client.get(f"/api/items/{item_id}").json()["status"] == "reserved"


def test_cannot_cancel_after_seller_marks_sold(client, seller):
    item_id = reserve(client, seller)
    client.patch(f"/api/items/{item_id}/status", json={"token": seller, "status": "sold_out"})
    res = cancel(client, item_id)
    assert res.status_code == 409
    assert client.get(f"/api/items/{item_id}").json()["status"] == "sold_out"


def test_cancel_twice_is_rejected(client, seller):
    item_id = reserve(client, seller)
    assert cancel(client, item_id).status_code == 200
    assert cancel(client, item_id).status_code == 404
