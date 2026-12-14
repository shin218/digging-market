"""
메인 장소 → 지도 앱: 지도 검색용 주소(event_map_query).
"""
BLANK = {"event_date": "", "event_time": "", "event_place": "", "event_map_query": ""}


def test_market_defaults_have_map_address(client, monkeypatch):
    monkeypatch.setenv("MARKET", "25")
    assert client.get("/api/event").json()["event_map_query"] == "서울 서대문구 남가좌동 333-12"
    monkeypatch.setenv("MARKET", "26")
    assert client.get("/api/event").json()["event_map_query"] == "서울 은평구 응암로21가길 27"


def test_admin_can_set_map_address(client, monkeypatch):
    monkeypatch.setenv("MARKET", "25")
    client.post("/api/admin/event", json={**BLANK, "event_map_query": "서울 마포구 연남동 239-49"})
    try:
        data = client.get("/api/event").json()
        assert data["event_map_query"] == "서울 마포구 연남동 239-49"
        assert data["event_place"] == "남가좌동 333-12 F1, B1"  # 화면용 문구는 그대로
    finally:
        client.post("/api/admin/event", json=BLANK)


def test_map_address_falls_back_to_place_text(client, monkeypatch):
    monkeypatch.delenv("MARKET", raising=False)  # 기본값이 없는 마켓
    client.post("/api/admin/event", json={**BLANK, "event_place": "연남동 경의선숲길"})
    try:
        assert client.get("/api/event").json()["event_map_query"] == "연남동 경의선숲길"
    finally:
        client.post("/api/admin/event", json=BLANK)


def test_old_admin_payload_without_map_field_still_works(client):
    res = client.post("/api/admin/event", json={"event_date": "", "event_time": "", "event_place": ""})
    assert res.status_code == 200
