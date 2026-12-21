"""수량: 2개 이상이면 즉시구매 없이 문의로 거래하고, 셀러가 −/+로 줄인다. 0이면 판매완료"""
from conftest import make_item, buyer


def get_item(client, item_id):
    return client.get(f"/api/items/{item_id}").json()


def set_qty(client, item_id, token, quantity):
    return client.patch(f"/api/items/{item_id}/quantity", json={"token": token, "quantity": quantity})


def test_default_quantity_is_one_and_buy_now_still_works(client, seller):
    item_id = make_item(client, seller).json()["id"]
    item = get_item(client, item_id)
    assert item["quantity"] == 1 and item["buy_now_available"] is True
    assert client.post(f"/api/items/{item_id}/buy-now", json=buyer(1)).status_code == 200


def test_many_items_have_no_buy_now(client, seller):
    item_id = make_item(client, seller, quantity=3).json()["id"]
    item = get_item(client, item_id)
    assert item["quantity"] == 3 and item["buy_now_available"] is False
    res = client.post(f"/api/items/{item_id}/buy-now", json=buyer(1))
    assert res.status_code == 409 and "문의" in res.json()["detail"]
    assert get_item(client, item_id)["status"] == "available"  # 아무도 전체를 잠그지 못함


def test_quantity_validation_and_auction_forced_to_one(client, seller):
    assert make_item(client, seller, quantity=0).status_code == 400
    assert make_item(client, seller, quantity=1000).status_code == 400
    auction = make_item(client, seller, sale_type="auction", auction_minutes=60, quantity=5).json()["id"]
    assert get_item(client, auction)["quantity"] == 1
    assert set_qty(client, auction, seller, 3).status_code == 400


def test_seller_steps_down_to_sold_out_and_back(client, seller):
    item_id = make_item(client, seller, quantity=2).json()["id"]
    assert set_qty(client, item_id, "nope", 1).status_code == 403
    assert set_qty(client, item_id, seller, 1).json()["quantity"] == 1
    assert get_item(client, item_id)["buy_now_available"] is True  # 1개 남으면 다시 즉시구매 가능
    res = set_qty(client, item_id, seller, 0).json()
    assert (res["quantity"], res["status"]) == (0, "sold_out")
    res = set_qty(client, item_id, seller, 2).json()
    assert (res["quantity"], res["status"]) == (2, "available")


def test_status_back_to_available_restores_at_least_one(client, seller):
    item_id = make_item(client, seller, quantity=2).json()["id"]
    set_qty(client, item_id, seller, 0)
    client.patch(f"/api/items/{item_id}/status", json={"token": seller, "status": "available"})
    item = get_item(client, item_id)
    assert (item["status"], item["quantity"]) == ("available", 1)


def test_quantity_locked_while_buy_now_order_pending(client, seller):
    item_id = make_item(client, seller).json()["id"]
    client.post(f"/api/items/{item_id}/buy-now", json=buyer(1))
    assert set_qty(client, item_id, seller, 3).status_code == 409


def test_edit_form_can_change_quantity(client, seller):
    item_id = make_item(client, seller).json()["id"]
    res = client.patch(f"/api/items/{item_id}", json={
        "token": seller, "category": "LP", "title": "Abbey Road", "description": "", "price": 10000, "quantity": 4})
    assert res.status_code == 200 and res.json()["quantity"] == 4
    res = client.patch(f"/api/items/{item_id}", json={
        "token": seller, "category": "LP", "title": "Abbey Road", "description": "", "price": 10000})
    assert res.json()["quantity"] == 4  # 안 보내면 그대로
