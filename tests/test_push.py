"""문의 알림(웹 푸시): 셀러 구독 저장, 새 문의 → 셀러에게만 발송, 사라진 구독 정리, 셀러용 홈 화면 앱 설정"""
import base64

import pytest

import main
from conftest import make_item, buyer


def sub(n=1):
    return {"endpoint": f"https://push.example.com/send/{n}", "keys": {"p256dh": f"p256-{n}", "auth": f"auth-{n}"}}


@pytest.fixture
def sent(monkeypatch):
    """실제 발송 대신 기록만 한다. 결과 상태코드는 endpoint별로 바꿀 수 있다"""
    class Log(list):
        pass

    log, status = Log(), {}

    def fake(subscription, payload, subject):
        log.append((subscription["endpoint"], payload, subject))
        return status.get(subscription["endpoint"], 201)

    monkeypatch.setattr(main, "send_web_push", fake)
    log.status = status
    return log


def clear_subs():
    conn = main.get_db()
    conn.execute("DELETE FROM push_subscriptions")
    conn.commit()
    conn.close()


def other_seller(client):
    return client.post("/api/admin/sellers", json={
        "seller_name": "다른셀러", "booth_number": "8", "contact_link": "other"}).json()["token"]


def test_public_key_is_stable_p256_point(client):
    key = client.get("/api/push/public-key").json()["key"]
    raw = base64.urlsafe_b64decode(key + "=" * (-len(key) % 4))
    assert len(raw) == 65 and raw[0] == 4  # 압축 안 한 P-256 공개키
    assert client.get("/api/push/public-key").json()["key"] == key


def test_subscribe_requires_valid_seller_and_https(client, seller):
    clear_subs()
    assert client.post("/api/sellers/nope/push", json=sub()).status_code == 403
    bad = sub(); bad["endpoint"] = "http://evil.example.com/x"
    assert client.post(f"/api/sellers/{seller}/push", json=bad).status_code == 400
    assert client.post(f"/api/sellers/{seller}/push", json=sub()).status_code == 200
    assert client.post(f"/api/sellers/{seller}/push", json=sub()).status_code == 200  # 다시 눌러도 1건
    conn = main.get_db()
    assert conn.execute("SELECT COUNT(*) c FROM push_subscriptions").fetchone()["c"] == 1
    conn.close()


def test_new_inquiry_notifies_only_that_seller_with_open_count(client, seller, sent):
    clear_subs()
    other = other_seller(client)
    client.post(f"/api/sellers/{seller}/push", json=sub(1))
    client.post(f"/api/sellers/{other}/push", json=sub(2))
    item_id = make_item(client, seller, title="필름 카메라").json()["id"]

    assert client.post(f"/api/items/{item_id}/inquiries", json=buyer(1, message="필름 넣어서 테스트 되나요?")).status_code == 200
    assert client.post(f"/api/items/{item_id}/inquiries", json=buyer(2, message="예약 가능?")).status_code == 200

    assert [e for e, _, _ in sent] == ["https://push.example.com/send/1"] * 2
    first, second = sent[0][1], sent[1][1]
    assert first["title"] == "새 문의 · 필름 카메라"
    assert first["body"] == "필름 넣어서 테스트 되나요?"
    assert first["url"] == f"/my?token={seller}&tab=inquiries"
    assert (first["badge"], second["badge"]) == (1, 2)  # 아이콘 숫자 = 답을 기다리는 문의 수


def test_private_inquiry_hides_message_on_lock_screen(client, seller, sent):
    clear_subs()
    client.post(f"/api/sellers/{seller}/push", json=sub())
    item_id = make_item(client, seller).json()["id"]
    client.post(f"/api/items/{item_id}/inquiries",
                json=buyer(1, message="제 번호는 010-1234-5678 이에요", is_private=True))
    assert "010" not in sent[0][1]["body"]
    assert "셀러에게만" in sent[0][1]["body"]


def test_gone_subscription_is_removed_and_failure_does_not_block_inquiry(client, seller, sent, monkeypatch):
    clear_subs()
    client.post(f"/api/sellers/{seller}/push", json=sub(1))
    client.post(f"/api/sellers/{seller}/push", json=sub(2))
    sent.status["https://push.example.com/send/1"] = 410  # 셀러가 앱을 지움
    item_id = make_item(client, seller).json()["id"]
    assert client.post(f"/api/items/{item_id}/inquiries", json=buyer(1, message="안녕하세요")).status_code == 200
    conn = main.get_db()
    left = [r["endpoint"] for r in conn.execute("SELECT endpoint FROM push_subscriptions")]
    conn.close()
    assert left == ["https://push.example.com/send/2"]

    def boom(*a):
        raise RuntimeError("network down")
    monkeypatch.setattr(main, "send_web_push", boom)
    assert client.post(f"/api/items/{item_id}/inquiries", json=buyer(2, message="안녕하세요")).status_code == 200


def test_test_button_and_unsubscribe(client, seller, sent):
    clear_subs()
    assert client.post(f"/api/sellers/{seller}/push/test").status_code == 409  # 구독 없음
    client.post(f"/api/sellers/{seller}/push", json=sub())
    assert client.post(f"/api/sellers/{seller}/push/test").json() == {"sent": 1}
    assert sent[-1][1]["title"] == "🔔 알림 테스트"
    client.request("DELETE", f"/api/sellers/{seller}/push", json={"endpoint": sub()["endpoint"]})
    assert client.post(f"/api/sellers/{seller}/push/test").status_code == 409


def test_seller_pages_install_as_seller_inbox_app(client, seller):
    page = client.get(f"/my?token={seller}&tab=inquiries").text
    assert f'href="/manifest.webmanifest?seller={seller}"' in page
    manifest = client.get(f"/manifest.webmanifest?seller={seller}").json()
    assert manifest["start_url"] == f"/my?token={seller}&tab=inquiries"
    assert manifest["id"] == "/seller"
    assert f'href="/manifest.webmanifest?seller={seller}"' in client.get(f"/sell?token={seller}").text

    # 손님 화면·잘못된 토큰은 그대로 고객 메인으로 열린다
    assert 'href="/manifest.webmanifest"' in client.get("/").text
    assert client.get("/manifest.webmanifest?seller=nope").json()["start_url"] == "/"
    assert 'href="/manifest.webmanifest"' in client.get("/my?token=nope").text


def test_service_worker_served_from_root(client):
    res = client.get("/sw.js")
    assert res.status_code == 200
    assert "javascript" in res.headers["content-type"]
    assert "notificationclick" in res.text


def test_test_button_reports_failure_reason(client, seller, sent):
    clear_subs()
    res = client.post(f"/api/sellers/{seller}/push/test")
    assert res.json()["detail"]["reason"] == "구독 없음"
    client.post(f"/api/sellers/{seller}/push", json=sub())
    sent.status[sub()["endpoint"]] = 403  # 키가 안 맞을 때 구글이 주는 답
    res = client.post(f"/api/sellers/{seller}/push/test")
    assert res.status_code == 409 and res.json()["detail"]["reason"] == "403"
    sent.status[sub()["endpoint"]] = 410
    assert client.post(f"/api/sellers/{seller}/push/test").json()["detail"]["reason"] == "410"
    assert client.post(f"/api/sellers/{seller}/push/test").json()["detail"]["reason"] == "구독 없음"  # 410이면 지워짐


def test_reservation_notifies_seller_without_contact(client, seller, sent):
    clear_subs()
    client.post(f"/api/sellers/{seller}/push", json=sub())
    item_id = make_item(client, seller, title="필름 카메라", price=120000).json()["id"]
    assert client.post(f"/api/items/{item_id}/buy-now",
                       json=buyer(1, buyer_contact="010-1234-5678")).status_code == 200
    payload = sent[-1][1]
    assert payload["title"] == "📌 새 예약 · 필름 카메라"
    assert "구매자1" in payload["body"] and "120,000원" in payload["body"]
    assert "010" not in payload["body"]  # 연락처는 잠금화면에 안 보이게
    assert payload["url"] == f"/my?token={seller}&tab=items"


def test_auction_win_notifies_seller(client, seller, sent, monkeypatch):
    import threading
    from datetime import timedelta
    clear_subs()
    client.post(f"/api/sellers/{seller}/push", json=sub())
    item_id = make_item(client, seller, title="LP 경매", sale_type="auction", auction_minutes=10).json()["id"]
    assert client.post(f"/api/items/{item_id}/bids", json=buyer(2, amount=15000)).status_code == 200

    started = []
    monkeypatch.setattr(threading, "Thread", lambda target, args, daemon: type(
        "T", (), {"start": lambda self: (started.append(1), target(*args))})())
    real_now = main.now_utc
    monkeypatch.setattr(main, "now_utc", lambda: real_now() + timedelta(minutes=30))
    main.finalize_expired_auctions()
    assert started and sent[-1][1]["title"] == "🎉 낙찰 · LP 경매"
    assert "15,000원" in sent[-1][1]["body"]
