"""
관리자 카테고리 순서 바꾸기.
"""


def names(client):
    return [c["name"] for c in client.get("/api/categories").json()]


def ids_by_name(client):
    return {c["name"]: c["id"] for c in client.get("/api/categories").json()}


def test_default_order_and_new_category_goes_last(client):
    before = names(client)
    assert {"LP", "카세트", "의류", "기타"} <= set(before)
    name = f"필름카메라-{len(before)}"
    assert client.post("/api/admin/categories", json={"name": name, "icon": "📷"}).status_code == 200
    assert names(client)[-1] == name


def test_reorder_saves_and_applies(client):
    ids = ids_by_name(client)
    order = list(reversed(list(ids.values())))
    res = client.put("/api/admin/categories/order", json={"ids": order})
    assert res.status_code == 200
    assert [c["id"] for c in client.get("/api/categories").json()] == order


def test_reorder_rejects_stale_or_partial_list(client):
    ids = list(ids_by_name(client).values())
    assert client.put("/api/admin/categories/order", json={"ids": ids[:-1]}).status_code == 409
    assert client.put("/api/admin/categories/order", json={"ids": ids + ["nope"]}).status_code == 409
    assert client.put("/api/admin/categories/order", json={"ids": ids + ids[:1]}).status_code == 409


def test_reorder_requires_admin_password(client, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD", "secret")
    ids = list(ids_by_name(client).values())
    assert client.put("/api/admin/categories/order", json={"ids": ids}).status_code == 401
