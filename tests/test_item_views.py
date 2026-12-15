"""
조회수: 상세 조회(GET)는 세지 않고, 손님이 상세를 열 때 POST /view로 센다.
"""
from conftest import make_item


def views(client, item_id):
    return client.get(f"/api/items/{item_id}").json()["views"]


def test_get_does_not_count_and_view_counts(client, seller):
    item_id = make_item(client, seller).json()["id"]
    assert views(client, item_id) == 0
    assert views(client, item_id) == 0  # 단순 조회는 몇 번 해도 그대로
    assert client.post(f"/api/items/{item_id}/view").status_code == 200
    client.post(f"/api/items/{item_id}/view")
    assert views(client, item_id) == 2


def test_view_unknown_item_is_404(client):
    assert client.post("/api/items/nope/view").status_code == 404


def test_likes_never_go_below_zero(client, seller):
    item_id = make_item(client, seller).json()["id"]
    assert client.post(f"/api/items/{item_id}/like", json={"liked": False}).json() == {"likes": 0}
    assert client.post(f"/api/items/{item_id}/like", json={"liked": True}).json() == {"likes": 1}
