"""둘러보기 정렬: sort=recent면 상태와 상관없이 등록순 (예약중·판매완료가 섞임). 기본은 판매중 우선 그대로"""
import main
from conftest import make_item

FEED = {"status": "available,reserved,sold_out"}


def test_recent_sort_mixes_statuses(client, seller):
    old = make_item(client, seller, title="먼저").json()["id"]
    mid = make_item(client, seller, title="중간").json()["id"]
    new = make_item(client, seller, title="나중").json()["id"]
    conn = main.get_db()  # 같은 초에 만들어지므로 등록 시각을 벌려 둔다
    for i, item_id in enumerate((old, mid, new)):
        conn.execute("UPDATE items SET created_at = ? WHERE id = ?", (f"2026-12-0{i + 1} 10:00:00", item_id))
    conn.commit()
    conn.close()
    client.patch(f"/api/items/{new}/status", json={"token": seller, "status": "sold_out"})
    client.patch(f"/api/items/{mid}/status", json={"token": seller, "status": "reserved"})

    recent = [i["id"] for i in client.get("/api/items", params={**FEED, "sort": "recent"}).json()]
    assert [x for x in recent if x in (old, mid, new)] == [new, mid, old]  # 등록순 그대로

    default = [i["id"] for i in client.get("/api/items", params=FEED).json()]
    assert [x for x in default if x in (old, mid, new)] == [old, mid, new]  # 판매중 → 예약중 → 판매완료
