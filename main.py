"""
Digging Market — 셀러/소비자용 경량 웹 서비스
FastAPI + SQLite, 결제 기능 없음 (외부 채널 연결 방식)
경매(입찰) / 즉시구매 지원 — 낙찰·구매 확정 후 거래는 셀러 연락처로 앱 밖에서 진행
"""
import os
import re
import sqlite3
import threading
import uuid
import base64
import json
import hashlib
import secrets
import html
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from fastapi import FastAPI, UploadFile, File, Form, HTTPException, Request, BackgroundTasks
from fastapi.responses import Response, FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

BASE_DIR = Path(__file__).parent
# DATA_DIR: Render에서 Persistent Disk를 마운트할 경로 (예: /var/data).
# 환경변수가 없으면 로컬 개발 시 프로젝트 폴더를 그대로 사용.
DATA_DIR = Path(os.environ.get("DATA_DIR", BASE_DIR))
DB_PATH = DATA_DIR / "digging_market.db"
UPLOAD_DIR = DATA_DIR / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="Digging Market API")

# ---------------------------------------------------------------------------
# 마켓 설정 — 같은 코드를 MARKET 환경변수로 25일/26일 서비스에 각각 배포한다.
# 서비스마다 Render Disk(DATA_DIR)가 따로라서 DB도 자동으로 분리된다.
# ---------------------------------------------------------------------------
MARKETS = {
    "digging": {
        "name": "Digging Market",
        "short_name": "Digging",
        "description": "Curated Vinyl & Vintage Market",
        "theme_color": "#A85A45",
        "background_color": "#F6EFE7",
        "event_defaults": {},
    },
    "25": {
        "name": "Macha Fleamarket",
        "short_name": "Macha",
        "description": "Macha Fleamarket 12/25",
        "theme_color": "#3A322E",
        "background_color": "#F6F0E6",
        "event_defaults": {
            "event_date": "12.25 (금)",
            "event_time": "13:00 – 18:00",
            "event_place": "남가좌동 333-12 F1, B1",
            "event_map_query": "서울 서대문구 남가좌동 333-12",
        },
    },
    "26": {
        "name": "산타 퇴근 후, 플리마켓",
        "short_name": "산타 퇴근 후",
        "description": "Santa Off the Clock - Flea Market",
        "theme_color": "#E8141B",
        "background_color": "#FFFBF1",
        "event_defaults": {
            "event_date": "12.26 (토)",
            "event_time": "13:00 – 22:00",
            "event_place": "은평구 응암로21가길 27",
            "event_map_query": "서울 은평구 응암로21가길 27",
        },
    },
}


# ---------------------------------------------------------------------------
# 관리자 보호: ADMIN_PASSWORD 환경변수가 있으면 관리자 화면·API에 브라우저 로그인 창(Basic 인증)을 띄운다.
# 아이디는 아무거나, 비밀번호만 맞으면 통과. 환경변수가 없으면(로컬 개발·테스트) 지금처럼 열려 있다.
# ---------------------------------------------------------------------------
ADMIN_PATH_PREFIXES = ("/admin", "/dashboard", "/api/admin/", "/api/stats")


def _admin_password_ok(header: str, password: str) -> bool:
    if not header.startswith("Basic "):
        return False
    try:
        decoded = base64.b64decode(header[6:]).decode("utf-8")
    except Exception:
        return False
    _, _, given = decoded.partition(":")
    return secrets.compare_digest(given.encode("utf-8"), password.encode("utf-8"))


# 업로드 사진은 상품마다 새 파일 이름으로 저장되고 덮어쓰지 않으므로 브라우저가 오래 보관해도 된다
IMMUTABLE_CACHE = "public, max-age=31536000, immutable"


@app.middleware("http")
async def cache_images(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path
    if response.status_code == 200 and (path.startswith("/uploads/") or path.startswith("/img/")):
        response.headers["Cache-Control"] = IMMUTABLE_CACHE
    return response


@app.middleware("http")
async def protect_admin(request: Request, call_next):
    password = os.environ.get("ADMIN_PASSWORD", "")
    path = request.url.path
    if password and (path == "/admin" or path == "/dashboard" or path.startswith(ADMIN_PATH_PREFIXES[2:])):
        if not _admin_password_ok(request.headers.get("authorization", ""), password):
            return Response(
                "관리자 비밀번호가 필요해요",
                status_code=401,
                headers={"WWW-Authenticate": 'Basic realm="Market Admin", charset="UTF-8"'},
                media_type="text/plain; charset=utf-8",
            )
    return await call_next(request)


def current_market_id() -> str:
    market_id = os.environ.get("MARKET", "").strip()
    return market_id if market_id in MARKETS else "digging"


def current_market() -> dict:
    return MARKETS[current_market_id()]

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------------------------------------------------------------------------
# DB
# ---------------------------------------------------------------------------
def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


@contextmanager
def write_tx():
    """
    상태를 바꾸는 쓰기 트랜잭션 (입찰/즉시구매/마감/상태변경).

    BEGIN IMMEDIATE로 시작해 트랜잭션 시작 시점에 쓰기 락을 먼저 잡는다.
    SQLite는 쓰기가 DB 단위로 직렬화되므로 '읽기 → 검증 → 쓰기' 사이에 다른 쓰기가 끼어들 수 없다.
    추가로 UPDATE마다 version 조건을 걸어 두었기 때문에, 행 단위 락을 쓰는 DB(Postgres 등)로
    옮겨도 같은 코드가 낙관적 락으로 동작해 '두 명이 동시에 낙찰/구매'되는 상황을 막는다.
    """
    conn = sqlite3.connect(DB_PATH, timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


# items 테이블에 경매/즉시구매용으로 추가된 컬럼.
# 이미 운영 중인 DB(Render Persistent Disk)에도 적용되도록 CREATE가 아니라 ALTER로 붙인다.
ITEM_SALE_COLUMNS = {
    "sale_type": "TEXT NOT NULL DEFAULT 'fixed'",  # fixed(고정가) | auction(경매)
    "buy_now_price": "INTEGER",  # 경매 즉시구매가 (선택). 고정가 상품은 price가 곧 즉시구매가
    "auction_end_at": "TEXT",  # UTC 'YYYY-MM-DD HH:MM:SS'
    "current_price": "INTEGER",  # 현재 최고 입찰가 (입찰 없으면 NULL, 시작가는 price)
    "bid_count": "INTEGER NOT NULL DEFAULT 0",
    "highest_bid_id": "TEXT",
    "version": "INTEGER NOT NULL DEFAULT 0",  # 낙관적 락용
}


def init_db():
    conn = get_db()
    # WAL: 쓰기 중에도 읽기(피드 조회)가 막히지 않게
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS items (
            id TEXT PRIMARY KEY,
            seller_token TEXT NOT NULL,
            seller_name TEXT NOT NULL,
            booth_number TEXT,
            category TEXT NOT NULL,
            title TEXT NOT NULL,
            description TEXT,
            price INTEGER NOT NULL,
            image_path TEXT,
            status TEXT DEFAULT 'available',
            likes INTEGER DEFAULT 0,
            views INTEGER DEFAULT 0,
            contact_link TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS feedback (
            id TEXT PRIMARY KEY,
            visited_time TEXT,
            interest_category TEXT,
            revisit_intent INTEGER,
            comment TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sellers (
            token TEXT PRIMARY KEY,
            seller_name TEXT NOT NULL,
            booth_number TEXT,
            contact_link TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS categories (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            icon TEXT NOT NULL DEFAULT '📦',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    # 기존에 하드코딩되어 있던 카테고리를 초기값으로 시드 (최초 1회만)
    existing = conn.execute("SELECT COUNT(*) c FROM categories").fetchone()["c"]
    if existing == 0:
        default_categories = [
            ("LP", "💿"),
            ("카세트", "📼"),
            ("의류", "👕"),
            ("기타", "📦"),
        ]
        for name, icon in default_categories:
            conn.execute(
                "INSERT INTO categories (id, name, icon) VALUES (?, ?, ?)",
                (str(uuid.uuid4())[:8], name, icon),
            )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS event_settings (
            key TEXT PRIMARY KEY,
            value TEXT
        )
        """
    )

    # ---- 카테고리 표시 순서 (관리자가 끌어서 바꿈) ----
    category_cols = {row["name"] for row in conn.execute("PRAGMA table_info(categories)").fetchall()}
    if "sort_order" not in category_cols:
        conn.execute("ALTER TABLE categories ADD COLUMN sort_order INTEGER")
    unordered = conn.execute("SELECT COUNT(*) c FROM categories WHERE sort_order IS NULL").fetchone()["c"]
    if unordered:
        # 지금까지의 등록 순서를 그대로 이어받는다 (이미 순서가 있는 것 뒤에 붙임)
        start = conn.execute("SELECT COALESCE(MAX(sort_order), -1) m FROM categories").fetchone()["m"] + 1
        rows = conn.execute(
            "SELECT id FROM categories WHERE sort_order IS NULL ORDER BY created_at ASC, rowid ASC"
        ).fetchall()
        for i, row in enumerate(rows):
            conn.execute("UPDATE categories SET sort_order = ? WHERE id = ?", (start + i, row["id"]))

    # ---- 셀러 연락처(전화번호): 인스타가 없는 셀러의 연락 수단 ----
    seller_cols = {row["name"] for row in conn.execute("PRAGMA table_info(sellers)").fetchall()}
    if "contact_phone" not in seller_cols:
        conn.execute("ALTER TABLE sellers ADD COLUMN contact_phone TEXT")

    # ---- 경매/즉시구매 ----
    existing_cols = {row["name"] for row in conn.execute("PRAGMA table_info(items)").fetchall()}
    for col, ddl in ITEM_SALE_COLUMNS.items():
        if col not in existing_cols:
            conn.execute(f"ALTER TABLE items ADD COLUMN {col} {ddl}")
    # 상품 사진 여러 장 (JSON 배열, 첫 장이 대표 = image_path). 예전 상품은 비어 있고 image_path 한 장만 있다
    if "images" not in existing_cols:
        conn.execute("ALTER TABLE items ADD COLUMN images TEXT")
    # 남은 수량 (고정가만). 2개 이상이면 즉시구매 없이 문의로 거래하고, 셀러가 팔릴 때마다 직접 줄인다
    if "quantity" not in existing_cols:
        conn.execute("ALTER TABLE items ADD COLUMN quantity INTEGER NOT NULL DEFAULT 1")
    # 상품 공유 버튼으로 공유(또는 링크 복사)한 횟수 — 관리자·셀러에게 보여준다
    if "shares" not in existing_cols:
        conn.execute("ALTER TABLE items ADD COLUMN shares INTEGER NOT NULL DEFAULT 0")

    # 입찰 기록은 insert-only (수정/취소 없음)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS bids (
            id TEXT PRIMARY KEY,
            item_id TEXT NOT NULL,
            buyer_token TEXT NOT NULL,
            buyer_name TEXT NOT NULL,
            buyer_contact TEXT NOT NULL,
            amount INTEGER NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_bids_item ON bids(item_id, amount DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_bids_buyer ON bids(buyer_token)")

    # 낙찰/즉시구매로 생긴 거래. 결제는 앱 밖에서 하므로 '누가 얼마에 사기로 했는지'만 기록
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS orders (
            id TEXT PRIMARY KEY,
            item_id TEXT NOT NULL,
            buyer_token TEXT NOT NULL,
            buyer_name TEXT NOT NULL,
            buyer_contact TEXT NOT NULL,
            price INTEGER NOT NULL,
            order_type TEXT NOT NULL,              -- buy_now | auction_win
            status TEXT NOT NULL DEFAULT 'pending', -- pending | completed | canceled
            created_at TEXT NOT NULL
        )
        """
    )
    # 최후 방어선: 한 상품에 유효한 거래는 DB 차원에서 1건만 존재할 수 있다
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_orders_active_item "
        "ON orders(item_id) WHERE status != 'canceled'"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_orders_buyer ON orders(buyer_token)")

    # ---- 문의 알림(웹 푸시): 셀러 폰(브라우저)마다 구독 1건 ----
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS push_subscriptions (
            endpoint TEXT PRIMARY KEY,
            seller_token TEXT NOT NULL,
            p256dh TEXT NOT NULL,
            auth TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_push_seller ON push_subscriptions(seller_token)")

    # ---- 문의 남기기: 구매자 → 셀러 단방향. 셀러는 구매자가 남긴 연락처로 앱 밖에서 답한다 ----
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS inquiries (
            id TEXT PRIMARY KEY,
            item_id TEXT NOT NULL,
            seller_token TEXT NOT NULL,
            buyer_token TEXT NOT NULL,
            buyer_name TEXT NOT NULL,
            buyer_contact TEXT NOT NULL,
            message TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL
        )
        """
    )
    inquiry_cols = {row["name"] for row in conn.execute("PRAGMA table_info(inquiries)").fetchall()}
    inquiry_extra = {
        "reply": "TEXT",  # 셀러가 앱 안에서 남기는 답변
        "replied_at": "TEXT",
        "is_private": "INTEGER NOT NULL DEFAULT 0",  # 1이면 셀러와 문의한 본인만 봄
        "hidden": "INTEGER NOT NULL DEFAULT 0",  # 셀러가 숨긴 문의 (욕설·장난 등)
    }
    for col, ddl in inquiry_extra.items():
        if col not in inquiry_cols:
            conn.execute(f"ALTER TABLE inquiries ADD COLUMN {col} {ddl}")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_inquiries_seller ON inquiries(seller_token, status)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_inquiries_buyer ON inquiries(buyer_token)")

    create_item_view(conn)
    conn.commit()
    conn.close()


# 상품에는 등록 시점의 셀러명/부스/인스타가 복사돼 있지만(과거 구조), 화면에 보여줄 땐 항상
# 셀러 테이블의 '현재 값'을 쓴다. 셀러가 이름을 바꾸거나 관리자가 부스를 바꾸면 기존 상품에도 바로 반영.
# 셀러 행이 없을 때(이론상)만 상품에 복사된 값으로 대체한다.
SELLER_JOINED_COLUMNS = ("seller_name", "booth_number", "contact_link")


def create_item_view(conn):
    """items 컬럼이 마이그레이션으로 늘어날 수 있어서 서버 시작 때마다 view를 다시 만든다"""
    columns = [row["name"] for row in conn.execute("PRAGMA table_info(items)").fetchall()]
    select_list = ",\n    ".join(
        f"COALESCE(s.{c}, i.{c}) AS {c}" if c in SELLER_JOINED_COLUMNS else f"i.{c} AS {c}"
        for c in columns
    )
    select_list += ",\n    s.contact_phone AS contact_phone"  # 연락처는 셀러 테이블에만 있다
    conn.execute("DROP VIEW IF EXISTS item_view")
    conn.execute(
        f"CREATE VIEW item_view AS SELECT\n    {select_list}\n"
        "FROM items i LEFT JOIN sellers s ON s.token = i.seller_token"
    )


init_db()


# ---------------------------------------------------------------------------
# 경매/즉시구매 규칙 — 판정 로직은 전부 서버에서 (클라이언트 값은 신뢰하지 않음)
# ---------------------------------------------------------------------------
TIME_FMT = "%Y-%m-%d %H:%M:%S"  # SQLite CURRENT_TIMESTAMP와 같은 UTC 포맷
AUCTION_DURATIONS_MIN = (10, 30, 60, 120, 240, 1440, 4320)  # 10분 ~ 3일
ANTI_SNIPING_WINDOW = timedelta(minutes=3)  # 마감 3분 안에 입찰이 들어오면 마감을 3분 뒤로 연장
MAX_PRICE = 100_000_000
MAX_QUANTITY = 999


def now_utc() -> datetime:
    """테스트에서 시간을 바꿔 끼울 수 있도록 한 곳에서만 현재 시각을 만든다."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def fmt_time(dt: datetime) -> str:
    return dt.strftime(TIME_FMT)


def parse_time(value: str) -> datetime:
    return datetime.strptime(value, TIME_FMT)


def min_increment(price: int) -> int:
    """현재가 구간별 최소 입찰 단위"""
    if price < 10_000:
        return 500
    if price < 50_000:
        return 1_000
    if price < 100_000:
        return 2_000
    return 5_000


def next_min_bid(item: dict) -> int:
    if item["bid_count"] == 0:
        return item["price"]  # 첫 입찰은 시작가부터
    return item["current_price"] + min_increment(item["current_price"])


def is_auction_open(item: dict, now: datetime) -> bool:
    return (
        item["sale_type"] == "auction"
        and item["status"] == "available"
        and parse_time(item["auction_end_at"]) > now
    )


def can_buy_now(item: dict, now: datetime) -> bool:
    if item["status"] != "available":
        return False
    if item["sale_type"] == "fixed":
        # 수량이 여러 개면 한 사람이 눌러도 전체가 예약되지 않도록 즉시구매를 막는다 (문의로 거래)
        return (item.get("quantity") or 1) <= 1
    # 경매: 즉시구매가가 있고, 아직 아무도 입찰하지 않았을 때만 (첫 입찰이 들어오면 즉시구매 마감)
    return bool(item["buy_now_price"]) and item["bid_count"] == 0 and is_auction_open(item, now)


PRIVATE_ITEM_FIELDS = ("seller_token", "highest_bid_id", "version")


def item_image_paths(item) -> list:
    """상품 사진 목록 (대표 사진이 첫 번째). 예전 상품은 image_path 한 장."""
    try:
        paths = json.loads(item.get("images") or "[]")
    except (TypeError, ValueError):
        paths = []
    paths = [p for p in paths if isinstance(p, str) and p]
    return paths or ([item["image_path"]] if item.get("image_path") else [])


def seller_public_key(token: str) -> str:
    """손님용 QR·링크에 쓰는 셀러 식별자. 토큰을 되돌릴 수 없게 줄인 값이라 공개해도 관리 권한이 없다.
    셀러 이름·부스가 바뀌어도 그대로라 이미 인쇄한 QR이 계속 맞는다."""
    return hashlib.sha256(("seller-key:" + token).encode()).hexdigest()[:10]


def public_item(row, now: Optional[datetime] = None) -> dict:
    """
    외부에 내보내는 상품 응답.
    seller_token은 상품 수정/삭제 권한 그 자체라서 절대 공개 응답에 포함하면 안 된다.
    """
    now = now or now_utc()
    item = dict(row)
    item["buy_now_available"] = can_buy_now(item, now)
    if item["sale_type"] == "auction":
        item["display_price"] = item["current_price"] if item["bid_count"] else item["price"]
        item["min_next_bid"] = next_min_bid(item)
        item["auction_open"] = is_auction_open(item, now)
    else:
        item["display_price"] = item["price"]
    item["images"] = item_image_paths(item)
    if item.get("seller_token"):
        item["seller_key"] = seller_public_key(item["seller_token"])
    for field in PRIVATE_ITEM_FIELDS:
        item.pop(field, None)
    return item


def mask_name(name: str) -> str:
    name = (name or "").strip()
    if len(name) <= 1:
        return "*"
    return name[0] + "*" * (len(name) - 1)


def _close_expired(conn, now: datetime, wins: Optional[list] = None) -> int:
    """
    마감 시각이 지난 경매를 확정한다 (write_tx 안에서만 호출).
    입찰이 있으면 최고 입찰자에게 낙찰(reserved + 주문 생성), 없으면 유찰(unsold).
    wins를 넘기면 낙찰된 건을 담아준다 (트랜잭션이 끝난 뒤 셀러에게 알림을 보내려고).
    """
    rows = conn.execute(
        "SELECT * FROM items WHERE sale_type = 'auction' AND status = 'available' AND auction_end_at <= ?",
        (fmt_time(now),),
    ).fetchall()
    closed = 0
    for item in rows:
        if item["bid_count"] > 0:
            bid = conn.execute("SELECT * FROM bids WHERE id = ?", (item["highest_bid_id"],)).fetchone()
            cur = conn.execute(
                "UPDATE items SET status = 'reserved', version = version + 1 "
                "WHERE id = ? AND version = ? AND status = 'available'",
                (item["id"], item["version"]),
            )
            if cur.rowcount == 1:
                conn.execute(
                    """
                    INSERT INTO orders (id, item_id, buyer_token, buyer_name, buyer_contact, price, order_type, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, 'auction_win', ?)
                    """,
                    (
                        str(uuid.uuid4())[:8],
                        item["id"],
                        bid["buyer_token"],
                        bid["buyer_name"],
                        bid["buyer_contact"],
                        bid["amount"],
                        fmt_time(now),
                    ),
                )
                closed += 1
                if wins is not None:
                    wins.append({"seller_token": item["seller_token"], "title": item["title"],
                                 "buyer_name": bid["buyer_name"], "price": bid["amount"]})
        else:
            cur = conn.execute(
                "UPDATE items SET status = 'unsold', version = version + 1 "
                "WHERE id = ? AND version = ? AND status = 'available'",
                (item["id"], item["version"]),
            )
            closed += cur.rowcount
    return closed


def finalize_expired_auctions() -> int:
    """
    지연 마감(lazy close). 백그라운드 스케줄러 대신 조회/입찰 요청이 들어올 때 마감을 확정한다.
    Render 무료/Starter 인스턴스는 잠들거나 재시작될 수 있어 앱 내부 타이머를 믿을 수 없기 때문.
    대부분의 요청에서는 락 없이 '마감할 게 있는지'만 확인하고 바로 빠진다.
    """
    now = now_utc()
    conn = get_db()
    pending = conn.execute(
        "SELECT 1 FROM items WHERE sale_type = 'auction' AND status = 'available' AND auction_end_at <= ? LIMIT 1",
        (fmt_time(now),),
    ).fetchone()
    conn.close()
    if not pending:
        return 0
    wins: list = []
    with write_tx() as tx:
        closed = _close_expired(tx, now, wins)
    if wins:
        # 요청 처리와 무관하게 보내도록 별도 스레드 (알림이 느려도 화면 응답은 바로)
        threading.Thread(target=notify_auction_wins, args=(wins, push_subject(None)), daemon=True).start()
    return closed


# ---------------------------------------------------------------------------
# AI 이미지 분석 (Claude Vision) — ANTHROPIC_API_KEY 환경변수 필요
# 키가 없거나 호출 실패 시 빈 값으로 폴백 (셀러가 직접 입력)
# ---------------------------------------------------------------------------


AI_IMAGE_SIDE = 1024  # AI 분석용 사진 긴 변 (1024px ≈ 사진 한 장 1,400 토큰, 2560px의 약 1/3)


def shrink_for_ai(data: bytes) -> Optional[bytes]:
    """AI 분석용으로 긴 변 AI_IMAGE_SIDE px JPEG로 줄인다. 못 읽는 형식이면 None (받은 그대로 보냄)."""
    try:
        from PIL import Image, ImageOps
        import io as _io
        with Image.open(_io.BytesIO(data)) as img:
            img.draft("RGB", (AI_IMAGE_SIDE, AI_IMAGE_SIDE))
            img = ImageOps.exif_transpose(img)
            if img.mode != "RGB":
                img = img.convert("RGB")
            img.thumbnail((AI_IMAGE_SIDE, AI_IMAGE_SIDE), Image.LANCZOS)
            out = _io.BytesIO()
            img.save(out, "JPEG", quality=85)
            return out.getvalue()
    except Exception:
        return None


def analyze_image_with_ai(image_bytes: bytes, filename: str) -> dict:
    """
    이미지를 분석해 카테고리/제목/설명 초안을 생성한다.
    ANTHROPIC_API_KEY가 설정되어 있으면 Claude Vision을 사용하고,
    없거나 호출에 실패하면 빈 값으로 폴백한다 (셀러가 직접 채우면 됨).
    """
    api_key = os.environ.get("ANTHROPIC_API_KEY")

    if api_key:
        try:
            import anthropic

            client = anthropic.Anthropic(api_key=api_key)
            # AI에는 작은 사진이면 충분하다: 큰 사진은 토큰(비용)만 늘고 상품명·설명 품질은 거의 같다
            small = shrink_for_ai(image_bytes)
            if small is not None:
                image_bytes, media_type = small, "image/jpeg"
            else:
                media_type = "image/png" if filename.lower().endswith(".png") else "image/jpeg"
            b64_image = base64.b64encode(image_bytes).decode("utf-8")

            conn = get_db()
            category_names = [
                row["name"]
                for row in conn.execute("SELECT name FROM categories ORDER BY created_at ASC").fetchall()
            ]
            conn.close()
            category_list = ", ".join(category_names) if category_names else "기타"

            prompt = (
                "이 사진은 플리마켓에서 판매할 중고 물건입니다. "
                "다음 JSON 형식으로만 답하세요 (다른 텍스트 없이):\n"
                f'{{"category": "다음 중 하나: {category_list}", '
                '"title": "짧은 상품명", '
                '"description": "상태와 특징을 담은 한 줄 설명 (30자 이내)"}'
            )

            message = client.messages.create(
                model="claude-sonnet-5",
                max_tokens=300,
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "image",
                                "source": {
                                    "type": "base64",
                                    "media_type": media_type,
                                    "data": b64_image,
                                },
                            },
                            {"type": "text", "text": prompt},
                        ],
                    }
                ],
            )
            text = message.content[0].text.strip()
            # 마크다운 코드펜스 제거
            text = text.replace("```json", "").replace("```", "").strip()
            result = json.loads(text)
            return {
                "category": result.get("category", ""),
                "title": result.get("title", ""),
                "description": result.get("description", ""),
                "ai_used": True,
            }
        except Exception as e:
            # AI 호출 실패는 서버 로그에 명확히 남김 (Render Logs 탭에서 확인 가능)
            print(f"[AI 분석 실패] {type(e).__name__}: {e}", flush=True)

    # ------------------- 폴백 (AI 미설정/실패 시 — 빈 값으로 셀러가 직접 입력) -------------------
    return {
        "category": "",
        "title": "",
        "description": "",
        "ai_used": False,
    }


# ---------------------------------------------------------------------------
# API 모델
# ---------------------------------------------------------------------------
class LikeToggle(BaseModel):
    liked: bool


class FeedbackIn(BaseModel):
    visited_time: Optional[str] = None
    interest_category: Optional[str] = None
    revisit_intent: Optional[int] = None
    comment: Optional[str] = None


# ---------------------------------------------------------------------------
# 카테고리 관리 — admin이 관리하고, 랜딩/피드/셀러등록/내상품관리가 여기서 끌어옴
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# 클라이언트 설정 — 방문 분석(PostHog) 키는 환경변수로만 받는다
# ---------------------------------------------------------------------------
DEFAULT_POSTHOG_HOST = "https://us.i.posthog.com"


@app.get("/api/config")
def get_client_config():
    key = os.environ.get("POSTHOG_KEY", "").strip()
    host = os.environ.get("POSTHOG_HOST", "").strip().rstrip("/") or DEFAULT_POSTHOG_HOST
    market = current_market_id()
    if not key or not host.startswith("https://"):
        return {"posthog_key": "", "posthog_host": "", "market": market}
    return {"posthog_key": key, "posthog_host": host, "market": market}


# ---------------------------------------------------------------------------
# 행사 정보 (날짜/시간/장소) — admin이 설정하고 랜딩 페이지가 끌어옴
# ---------------------------------------------------------------------------
# event_map_query: 지도 앱(네이버·카카오)에 넘길 검색용 주소. 화면용 장소 문구(층수 등 포함)와 따로 둔다.
EVENT_SETTING_KEYS = ("event_date", "event_time", "event_place", "event_map_query")


@app.get("/api/event")
def get_event_settings():
    conn = get_db()
    rows = conn.execute("SELECT key, value FROM event_settings").fetchall()
    conn.close()
    settings = {row["key"]: row["value"] for row in rows}
    defaults = current_market()["event_defaults"]
    result = {k: settings.get(k) or defaults.get(k, "") for k in EVENT_SETTING_KEYS}
    # 검색용 주소를 따로 안 정했으면 화면용 장소 문구로 검색한다
    result["event_map_query"] = result["event_map_query"] or result["event_place"]
    return result


class EventSettingsUpdate(BaseModel):
    event_date: str = ""
    event_time: str = ""
    event_place: str = ""
    event_map_query: str = ""


@app.post("/api/admin/event")
def update_event_settings(payload: EventSettingsUpdate):
    conn = get_db()
    for key in EVENT_SETTING_KEYS:
        value = getattr(payload, key)
        conn.execute(
            "INSERT INTO event_settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
    conn.commit()
    conn.close()
    return get_event_settings()


@app.get("/api/categories")
def list_categories():
    conn = get_db()
    rows = conn.execute("SELECT * FROM categories ORDER BY sort_order ASC, created_at ASC, rowid ASC").fetchall()
    conn.close()
    return [dict(row) for row in rows]


class CategoryCreate(BaseModel):
    name: str
    icon: str = "📦"


@app.post("/api/admin/categories")
def create_category(payload: CategoryCreate):
    name = payload.name.strip()
    icon = payload.icon.strip() or "📦"
    if not name:
        raise HTTPException(status_code=400, detail="카테고리 이름을 입력해주세요")
    conn = get_db()
    existing = conn.execute("SELECT id FROM categories WHERE name = ?", (name,)).fetchone()
    if existing:
        conn.close()
        raise HTTPException(status_code=400, detail="이미 있는 카테고리예요")
    cat_id = str(uuid.uuid4())[:8]
    next_order = conn.execute("SELECT COALESCE(MAX(sort_order), -1) + 1 n FROM categories").fetchone()["n"]
    conn.execute(
        "INSERT INTO categories (id, name, icon, sort_order) VALUES (?, ?, ?, ?)", (cat_id, name, icon, next_order)
    )
    conn.commit()
    conn.close()
    return {"id": cat_id, "name": name, "icon": icon}


class CategoryOrder(BaseModel):
    ids: list[str]


class IconSuggestRequest(BaseModel):
    name: str


def _clean_emoji_list(values, limit: int = 4) -> list:
    """AI 응답에서 이모지처럼 보이는 짧은 값만 남긴다 (글자·숫자·중복 제거)."""
    out = []
    for v in values if isinstance(values, list) else []:
        v = str(v).strip()
        if not v or len(v) > 8 or any(ch.isalnum() for ch in v) or v in out:
            continue
        out.append(v)
        if len(out) >= limit:
            break
    return out


def suggest_category_icons(name: str) -> list:
    """카테고리 이름에 어울리는 이모지 최대 4개. 키가 없거나 실패하면 빈 목록 (관리자가 직접 고름)."""
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        return []
    try:
        import anthropic

        client = anthropic.Anthropic(api_key=api_key, timeout=15.0)
        prompt = (
            "플리마켓 상품 카테고리 이름에 어울리는 이모지를 골라주세요.\n"
            f"카테고리 이름: {json.dumps(name, ensure_ascii=False)}\n"
            "가장 잘 어울리는 것부터 서로 다른 이모지 4개를 JSON 배열로만 답하세요 (다른 텍스트 없이). "
            '예: ["📷", "🎞️", "📸", "🎥"]'
        )
        message = client.messages.create(
            model="claude-sonnet-5",
            max_tokens=60,
            messages=[{"role": "user", "content": prompt}],
        )
        text = message.content[0].text.strip().replace("```json", "").replace("```", "").strip()
        return _clean_emoji_list(json.loads(text))
    except Exception as e:
        print(f"[이모지 추천 실패] {type(e).__name__}: {e}", flush=True)
        return []


@app.post("/api/admin/categories/suggest-icons")
def suggest_icons(payload: IconSuggestRequest):
    name = payload.name.strip()[:30]
    if not name:
        return {"icons": []}
    return {"icons": suggest_category_icons(name)}


@app.put("/api/admin/categories/order")
def reorder_categories(payload: CategoryOrder):
    conn = get_db()
    current = {row["id"] for row in conn.execute("SELECT id FROM categories").fetchall()}
    if len(payload.ids) != len(set(payload.ids)) or set(payload.ids) != current:
        conn.close()
        # 다른 창에서 추가·삭제된 경우 등: 화면을 새로 불러오게 한다
        raise HTTPException(status_code=409, detail="카테고리 목록이 바뀌었어요. 새로고침 후 다시 시도해주세요")
    for i, cat_id in enumerate(payload.ids):
        conn.execute("UPDATE categories SET sort_order = ? WHERE id = ?", (i, cat_id))
    conn.commit()
    conn.close()
    return {"message": "순서를 저장했어요"}


@app.delete("/api/admin/categories/{category_id}")
def delete_category(category_id: str):
    conn = get_db()
    row = conn.execute("SELECT * FROM categories WHERE id = ?", (category_id,)).fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="카테고리를 찾을 수 없어요")

    category = dict(row)
    if category["name"] == "기타":
        conn.close()
        raise HTTPException(
            status_code=400, detail="'기타' 카테고리는 삭제할 수 없어요 (삭제된 카테고리의 기본값으로 쓰여요)"
        )

    # 이 카테고리를 쓰던 기존 상품들은 '기타'로 재할당
    conn.execute("UPDATE items SET category = '기타' WHERE category = ?", (category["name"],))
    conn.execute("DELETE FROM categories WHERE id = ?", (category_id,))
    conn.commit()
    conn.close()
    return {"message": "삭제되었어요. 이 카테고리로 등록됐던 상품은 '기타'로 이동됐어요."}


# ---------------------------------------------------------------------------
# 셀러 토큰 검증 (QR로 들어온 셀러만 등록 가능하게)
# ---------------------------------------------------------------------------
def get_seller_by_token(token: str):
    conn = get_db()
    row = conn.execute("SELECT * FROM sellers WHERE token = ?", (token,)).fetchone()
    conn.close()
    return dict(row) if row else None


@app.get("/api/sellers/verify")
def verify_seller_token(token: str):
    """QR로 들어왔을 때 토큰이 유효한 셀러인지 확인하고, 사전 등록된 정보를 돌려준다."""
    seller = get_seller_by_token(token)
    if not seller:
        raise HTTPException(status_code=403, detail="유효하지 않은 접근입니다. 셀러용 QR코드로 접속해주세요.")
    return seller


# ---------------------------------------------------------------------------
# 셀러 중복 체크 — 이름 / 부스 번호 / 인스타 아이디
# 표기만 다른 같은 값("7"과 "7번", "@Minji"와 "minji")도 같은 값으로 본다.
# ---------------------------------------------------------------------------
def normalize_name(value: str) -> str:
    return re.sub(r"\s+", "", value or "").lower()


def normalize_booth(value: str) -> str:
    v = re.sub(r"\s+", "", value or "").lower()
    return re.sub(r"번$", "", v)


def normalize_instagram(value: str) -> str:
    """프론트와 같은 규칙: URL/@ 제거 후 아이디만. 인스타 아이디는 대소문자 구분이 없다."""
    v = (value or "").strip()
    v = re.sub(r"^https?://", "", v, flags=re.I)
    v = re.sub(r"^(www\.)?instagram\.com/", "", v, flags=re.I)
    v = v.lstrip("@")
    v = v.split("/")[0].split("?")[0]
    return v.strip().lower()


def normalize_phone(value: str) -> str:
    """비교용: 숫자만 남긴다 (010-1234-5678 = 01012345678)"""
    return re.sub(r"\D", "", value or "")


def format_phone(value: str) -> str:
    """저장용: 숫자/하이픈/공백/+ 만 허용하고, 휴대폰 번호는 010-1234-5678 꼴로 맞춘다"""
    v = (value or "").strip()
    if not v:
        return ""
    if re.search(r"[^\d\s\-+()]", v):
        raise HTTPException(status_code=400, detail="연락처는 숫자와 하이픈(-)만 입력해주세요")
    digits = normalize_phone(v)
    if not 8 <= len(digits) <= 13:
        raise HTTPException(status_code=400, detail="연락처 번호를 다시 확인해주세요")
    m = re.fullmatch(r"(01\d)(\d{3,4})(\d{4})", digits)
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else v


SELLER_FIELD_LABELS = {  # 받침에 따라 '이에요/예요'가 달라서 문장째로 둔다
    "seller_name": "셀러 이름이에요",
    "booth_number": "부스 번호예요",
    "contact_link": "인스타그램 아이디예요",
    "contact_phone": "연락처예요",
}

# 셀러 데이터 모델
# - token(내부 ID): 시스템 식별자이자 셀러 화면 접속 열쇠. 바뀌지 않음
# - 부스 번호: 사람이 부르는 업무 식별자 → 필수 + 중복 불가, 관리자만 변경
# - 인스타 ID: 같으면 사실상 같은 사람 → 중복 불가 (비어 있으면 검사 안 함)
# - 셀러명: 표시용 이름. 부스로 구분되므로 중복 허용, 대신 경고만
# - 연락처(전화번호): 가족·팀이 같은 번호를 쓸 수 있어서 경고만
# - 인스타와 연락처 중 하나는 필수 (구매자가 셀러에게 연락할 수단). 둘 다 있으면 구매자에겐 인스타를 우선 보여준다
BLOCKING_FIELDS = ("booth_number", "contact_link")
SELLER_NORMALIZERS = {
    "seller_name": normalize_name,
    "booth_number": normalize_booth,
    "contact_link": normalize_instagram,
    "contact_phone": normalize_phone,
}
WARNING_MESSAGES = {
    "seller_name": "같은 이름의 셀러가 이미 있어요 ({who}). 다른 셀러라면 그대로 저장해도 돼요",
    "contact_phone": "같은 연락처를 쓰는 셀러가 있어요 ({who}). 맞다면 그대로 저장해도 돼요",
}


def find_seller_conflicts(conn, seller_name: str, booth_number: str, contact_link: str,
                          exclude_token: Optional[str] = None, contact_phone: str = "") -> list:
    """
    같은 값을 이미 쓰고 있는 다른 셀러 목록.
    blocking=True(부스/인스타)면 저장 불가, False(셀러명)면 경고만.
    """
    targets = {
        "seller_name": normalize_name(seller_name),
        "booth_number": normalize_booth(booth_number),
        "contact_link": normalize_instagram(contact_link),
        "contact_phone": normalize_phone(contact_phone),
    }
    conflicts, seen = [], set()
    rows = conn.execute("SELECT token, seller_name, booth_number, contact_link, contact_phone FROM sellers").fetchall()
    for row in rows:
        if exclude_token and row["token"] == exclude_token:
            continue
        for field, target in targets.items():
            if field in seen or not target or SELLER_NORMALIZERS[field](row[field]) != target:
                continue
            seen.add(field)  # 같은 필드에서 여러 셀러와 겹치면 첫 번째만
            blocking = field in BLOCKING_FIELDS
            booth = f" · {normalize_booth(row['booth_number'])}번 부스" if normalize_booth(row["booth_number"]) else ""
            conflicts.append({
                "field": field,
                "blocking": blocking,
                "existing_seller": row["seller_name"],
                "message": (
                    f"이미 등록된 {SELLER_FIELD_LABELS[field]} ({row['seller_name']}{booth})"
                    if blocking
                    else WARNING_MESSAGES[field].format(who=f"{row['seller_name']}{booth}")
                ),
            })
    return conflicts


def check_seller_conflicts(conn, seller_name: str, booth_number: str, contact_link: str,
                           exclude_token: Optional[str] = None, contact_phone: str = "") -> list:
    """차단 대상이 있으면 409, 없으면 경고 메시지 목록을 돌려준다"""
    conflicts = find_seller_conflicts(conn, seller_name, booth_number, contact_link, exclude_token, contact_phone)
    blocking = [c for c in conflicts if c["blocking"]]
    if blocking:
        raise HTTPException(status_code=409, detail=" / ".join(c["message"] for c in blocking))
    return [c["message"] for c in conflicts]


def clean_seller_fields(seller_name: str, booth_number: Optional[str], contact_link: str,
                        contact_phone: str = "") -> tuple:
    """공통 입력 정리 + 필수값 검사. booth_number=None이면 부스는 검사하지 않음(셀러 본인 수정)"""
    seller_name = (seller_name or "").strip()
    contact_link = normalize_instagram(contact_link)
    contact_phone = format_phone(contact_phone)
    if not seller_name:
        raise HTTPException(status_code=400, detail="셀러 이름을 입력해주세요")
    if len(seller_name) > 40:
        raise HTTPException(status_code=400, detail="셀러 이름은 40자 이내로 입력해주세요")
    if booth_number is not None:
        booth_number = booth_number.strip()
        if not normalize_booth(booth_number):
            raise HTTPException(status_code=400, detail="부스 번호를 입력해주세요")
    if not contact_link and not contact_phone:
        raise HTTPException(status_code=400, detail="인스타그램 아이디나 연락처 중 하나는 입력해주세요")
    return seller_name, booth_number, contact_link, contact_phone


class SellerUpdate(BaseModel):
    seller_name: str
    contact_link: str = ""
    contact_phone: str = ""


@app.patch("/api/sellers/{token}")
def update_seller_info(token: str, payload: SellerUpdate):
    """셀러 본인: 셀러명/인스타/연락처 수정 가능. 부스 번호는 관리자만 변경 가능."""
    seller_name, _, contact_link, contact_phone = clean_seller_fields(
        payload.seller_name, None, payload.contact_link, payload.contact_phone
    )
    with write_tx() as tx:
        if not tx.execute("SELECT 1 FROM sellers WHERE token = ?", (token,)).fetchone():
            raise HTTPException(status_code=403, detail="유효하지 않은 셀러 토큰입니다")
        warnings = check_seller_conflicts(tx, seller_name, "", contact_link, token, contact_phone)
        tx.execute(
            "UPDATE sellers SET seller_name = ?, contact_link = ?, contact_phone = ? WHERE token = ?",
            (seller_name, contact_link, contact_phone, token),
        )
    return {**get_seller_by_token(token), "warnings": warnings}


# ---------------------------------------------------------------------------
# 관리자: 셀러 사전 등록 / 전체 항목 수정 (본인만 사용 — QR 발급 전 미리 셀러 목록을 입력)
# ---------------------------------------------------------------------------
class SellerCreate(BaseModel):
    seller_name: str
    booth_number: str = ""
    contact_link: str = ""
    contact_phone: str = ""


@app.get("/api/admin/sellers/check")
def check_seller_duplicates(seller_name: str = "", booth_number: str = "", contact_link: str = "",
                            exclude_token: str = "", contact_phone: str = ""):
    """관리자 화면에서 입력하는 동안 실시간으로 중복을 알려주기 위한 조회용 API (수정 중엔 자기 자신 제외)"""
    conn = get_db()
    conflicts = find_seller_conflicts(conn, seller_name, booth_number, contact_link, exclude_token or None,
                                      contact_phone)
    conn.close()
    return {"conflicts": conflicts}


@app.post("/api/admin/sellers")
def create_seller(payload: SellerCreate):
    seller_name, booth_number, contact_link, contact_phone = clean_seller_fields(
        payload.seller_name, payload.booth_number, payload.contact_link, payload.contact_phone
    )
    token = str(uuid.uuid4())[:10]
    # 검사와 저장을 한 트랜잭션에서 — 동시에 같은 부스/인스타로 두 번 등록하는 경우도 막힘
    with write_tx() as tx:
        warnings = check_seller_conflicts(tx, seller_name, booth_number, contact_link, None, contact_phone)
        tx.execute(
            "INSERT INTO sellers (token, seller_name, booth_number, contact_link, contact_phone) VALUES (?, ?, ?, ?, ?)",
            (token, seller_name, booth_number, contact_link, contact_phone),
        )
    return {"token": token, "sell_url": f"/sell?token={token}", "warnings": warnings}


# ---------------- 다른 마켓에서 셀러 가져오기 ----------------
# 25일 마켓에 참여한 셀러가 26일에도 나올 때: 25일 '손님용 QR 링크'만 붙여넣으면
# 그 셀러의 판매중 상품을 사진째 이 마켓으로 복사한다. 상대 마켓의 공개 목록·사진만 읽으므로 그쪽은 건드리지 않는다.
IMPORT_HOST_SUFFIXES = (".onrender.com",)  # 가져올 수 있는 사이트 (아무 주소나 서버가 받아오지 않도록)
_import_jobs: dict = {}


def _fetch(url: str, limit: int = 30 * 1024 * 1024) -> bytes:
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "digging-market-import/1.0"})
    with urllib.request.urlopen(req, timeout=30) as res:
        data = res.read(limit + 1)
    if len(data) > limit:
        raise ValueError("too large")
    return data


def parse_import_source(source_url: str) -> tuple:
    """'https://xxx.onrender.com/feed?seller=abcdef1234' → (출처 주소, 셀러 공개 키)"""
    from urllib.parse import urlparse, parse_qs
    u = urlparse((source_url or "").strip())
    key = (parse_qs(u.query).get("seller") or [""])[0]
    host = (u.hostname or "").lower()
    if os.environ.get("DM_ALLOW_LOCAL_IMPORT") == "1" and host in ("localhost", "127.0.0.1") and re.fullmatch(r"[0-9a-f]{10}", key):
        return f"http://{host}:{u.port}", key  # 로컬 개발용 (운영 서버엔 이 환경변수를 넣지 않는다)
    if u.scheme != "https" or not host.endswith(IMPORT_HOST_SUFFIXES) or not re.fullmatch(r"[0-9a-f]{10}", key):
        raise HTTPException(status_code=400, detail="가져올 마켓의 '손님용 QR 링크'를 그대로 붙여넣어 주세요")
    return f"https://{host}", key


class SellerImportIn(BaseModel):
    source_url: str
    booth_number: str
    contact_link: str = ""
    contact_phone: str = ""
    seller_name: str = ""  # 비우면 가져오는 마켓의 이름 그대로


@app.post("/api/admin/import-seller")
def import_seller(payload: SellerImportIn):
    origin, key = parse_import_source(payload.source_url)
    if origin.rstrip("/") == os.environ.get("RENDER_EXTERNAL_URL", "").rstrip("/"):
        raise HTTPException(status_code=400, detail="지금 이 마켓의 링크예요. 다른 마켓의 손님용 QR 링크를 넣어주세요")
    try:
        all_items = json.loads(_fetch(f"{origin}/api/items?status=available&sort=recent"))
        categories = {c["name"]: c.get("icon") or "📦" for c in json.loads(_fetch(f"{origin}/api/categories"))}
    except Exception:
        raise HTTPException(status_code=502, detail="가져올 마켓에 연결하지 못했어요. 링크를 확인하거나 잠시 후 다시 해주세요")
    # 판매중인 고정가 상품만 (판매완료·예약중·경매는 옮기지 않는다)
    items = [i for i in all_items if i.get("seller_key") == key and i.get("sale_type", "fixed") != "auction"]
    if not items:
        raise HTTPException(status_code=404, detail="그 셀러의 판매중 상품을 찾지 못했어요")
    seller_name, booth_number, contact_link, contact_phone = clean_seller_fields(
        payload.seller_name or items[0].get("seller_name") or "", payload.booth_number,
        payload.contact_link, payload.contact_phone,
    )
    token = str(uuid.uuid4())[:10]
    with write_tx() as tx:
        warnings = check_seller_conflicts(tx, seller_name, booth_number, contact_link, None, contact_phone)
        tx.execute(
            "INSERT INTO sellers (token, seller_name, booth_number, contact_link, contact_phone) VALUES (?, ?, ?, ?, ?)",
            (token, seller_name, booth_number, contact_link, contact_phone),
        )
    job_id = uuid.uuid4().hex[:8]
    _import_jobs[job_id] = {"total": len(items), "imported": 0, "failed": 0, "done": False,
                            "token": token, "seller_name": seller_name, "new_categories": []}
    threading.Thread(target=_run_import, args=(job_id, origin, items, categories, token), daemon=True).start()
    return {"job_id": job_id, "token": token, "seller_name": seller_name, "total": len(items), "warnings": warnings}


@app.get("/api/admin/import-seller/{job_id}")
def import_seller_status(job_id: str):
    job = _import_jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="가져오기 작업을 찾을 수 없어요")
    return job


def _run_import(job_id: str, origin: str, items: list, source_categories: dict, token: str):
    job = _import_jobs[job_id]
    seller = get_seller_by_token(token)
    base_time = now_utc()
    try:
        conn = get_db()
        existing_cats = {r["name"] for r in conn.execute("SELECT name FROM categories")}
        conn.close()
        for n, src in enumerate(items):
            try:
                category = src.get("category") or "기타"
                if category not in existing_cats:
                    # 이 마켓에 없는 카테고리면 같은 이름·아이콘으로 만들어 준다 (맨 뒤에)
                    with write_tx() as tx:
                        nxt = tx.execute("SELECT COALESCE(MAX(sort_order), -1) + 1 m FROM categories").fetchone()["m"]
                        tx.execute("INSERT OR IGNORE INTO categories (id, name, icon, sort_order) VALUES (?, ?, ?, ?)",
                                   (uuid.uuid4().hex[:8], category, source_categories.get(category, "📦"), nxt))
                    existing_cats.add(category)
                    job["new_categories"].append(category)

                item_id = str(uuid.uuid4())[:8]
                names = []
                for k, path in enumerate((src.get("images") or [src.get("image_path")])[:MAX_PHOTOS]):
                    if not path or not str(path).startswith("/uploads/"):
                        continue
                    master = make_master_jpeg(_fetch(origin + path))
                    if master is None:
                        continue
                    name = f"{item_id}.jpg" if k == 0 else f"{item_id}-{k}.jpg"
                    (UPLOAD_DIR / name).write_bytes(master)
                    prepare_resized_images(name)
                    names.append(name)
                if not names:
                    raise ValueError("no photo")
                # 원래 순서(최근 등록이 위)를 지키도록 등록 시각을 1초씩 벌린다
                created = (base_time - timedelta(seconds=n)).strftime("%Y-%m-%d %H:%M:%S")
                with write_tx() as tx:
                    tx.execute(
                        """
                        INSERT INTO items
                        (id, seller_token, seller_name, booth_number, category, title, description, price, image_path,
                         contact_link, sale_type, buy_now_price, auction_end_at, images, quantity, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'fixed', NULL, NULL, ?, ?, ?)
                        """,
                        (item_id, token, seller["seller_name"], seller["booth_number"], category,
                         (src.get("title") or "")[:100], src.get("description") or "", int(src.get("price") or 0),
                         f"/uploads/{names[0]}", seller["contact_link"],
                         json.dumps([f"/uploads/{x}" for x in names]), max(1, int(src.get("quantity") or 1)), created),
                    )
                job["imported"] += 1
            except Exception as e:
                job["failed"] += 1
                print(f"[가져오기] 상품 실패 {src.get('id')}: {type(e).__name__}: {e}", flush=True)
    finally:
        job["done"] = True
        print(f"[가져오기] {job['seller_name']}: {job['imported']}/{job['total']}개 완료, 실패 {job['failed']}", flush=True)


class SellerAdminUpdate(BaseModel):
    seller_name: str
    booth_number: str
    contact_link: str = ""
    contact_phone: str = ""


@app.patch("/api/admin/sellers/{token}")
def admin_update_seller(token: str, payload: SellerAdminUpdate):
    """
    관리자: 모든 항목 수정. 부스 필수화 이전에 부스 없이 등록된 셀러에게 부스를 배정하는 용도이기도 하다.
    상품 화면은 셀러 정보를 셀러 테이블에서 JOIN해 가져오므로, 여기서 바꾸면 기존 상품에도 바로 반영된다.
    """
    seller_name, booth_number, contact_link, contact_phone = clean_seller_fields(
        payload.seller_name, payload.booth_number, payload.contact_link, payload.contact_phone
    )
    with write_tx() as tx:
        if not tx.execute("SELECT 1 FROM sellers WHERE token = ?", (token,)).fetchone():
            raise HTTPException(status_code=404, detail="셀러를 찾을 수 없어요")
        warnings = check_seller_conflicts(tx, seller_name, booth_number, contact_link, token, contact_phone)
        tx.execute(
            "UPDATE sellers SET seller_name = ?, booth_number = ?, contact_link = ?, contact_phone = ? WHERE token = ?",
            (seller_name, booth_number, contact_link, contact_phone, token),
        )
    return {**get_seller_by_token(token), "warnings": warnings}


@app.get("/api/admin/items")
def admin_list_items():
    """관리자 '상품 현황' 탭: 모든 상품(유찰 포함)을 최신 등록순으로. 보기 전용."""
    finalize_expired_auctions()
    conn = get_db()
    rows = conn.execute("SELECT * FROM item_view ORDER BY created_at DESC, id").fetchall()
    conn.close()
    return [public_item(row) for row in rows]


@app.get("/api/admin/sellers")
def list_sellers():
    conn = get_db()
    rows = conn.execute("SELECT * FROM sellers ORDER BY created_at DESC, rowid DESC").fetchall()
    item_counts = {
        r["seller_token"]: r["n"]
        for r in conn.execute("SELECT seller_token, COUNT(*) n FROM items GROUP BY seller_token").fetchall()
    }
    conn.close()
    sellers = [dict(row) for row in rows]
    for s in sellers:
        s["item_count"] = item_counts.get(s["token"], 0)  # 관리자 '상품 적은 순' 정렬·표시용
        s["public_key"] = seller_public_key(s["token"])  # 손님용 QR (/feed?seller=)

    # 규칙 도입 전에 이미 들어간 중복 데이터(부스/인스타)를 관리자가 알아볼 수 있게 표시
    counts = {field: {} for field in BLOCKING_FIELDS}
    for s in sellers:
        for field in BLOCKING_FIELDS:
            key = SELLER_NORMALIZERS[field](s[field])
            if key:
                counts[field][key] = counts[field].get(key, 0) + 1
    for s in sellers:
        s["duplicate_fields"] = [
            field for field in BLOCKING_FIELDS
            if SELLER_NORMALIZERS[field](s[field]) and counts[field][SELLER_NORMALIZERS[field](s[field])] > 1
        ]
    return sellers


# ---------------------------------------------------------------------------
# 셀러: 이미지 업로드 → AI 분석 (등록 전 미리보기용)
# ---------------------------------------------------------------------------
@app.post("/api/analyze")
async def analyze(image: UploadFile = File(...)):
    image_bytes = await image.read()
    result = analyze_image_with_ai(image_bytes, image.filename or "upload.jpg")
    return result


# ---------------------------------------------------------------------------
# 셀러: 상품 등록 (토큰 필수 — 사전 등록된 셀러만 가능)
# ---------------------------------------------------------------------------
@app.post("/api/items")
async def create_item(
    token: str = Form(...),
    category: str = Form(...),
    title: str = Form(...),
    description: str = Form(""),
    price: int = Form(...),
    images: Optional[list[UploadFile]] = File(None),  # 사진 여러 장 (보낸 순서 = 보여줄 순서, 첫 장이 대표)
    image: Optional[UploadFile] = File(None),         # 예전 화면 호환: 사진 한 장
    sale_type: str = Form("fixed"),  # fixed | auction
    buy_now_price: Optional[int] = Form(None),  # 경매일 때만, 선택
    auction_minutes: Optional[int] = Form(None),  # 경매일 때만, 필수
    quantity: int = Form(1),  # 고정가만. 경매는 항상 1
    background_tasks: BackgroundTasks = None,
):
    seller = get_seller_by_token(token)
    if not seller:
        raise HTTPException(status_code=403, detail="유효하지 않은 셀러 토큰입니다")
    if not normalize_booth(seller["booth_number"]):
        raise HTTPException(
            status_code=403, detail="부스 번호가 배정되지 않아 상품을 등록할 수 없어요. 운영진에게 문의해주세요"
        )

    # 이미지 저장 전에 판매 조건부터 검증 (잘못된 요청에 파일만 남는 걸 방지)
    if price <= 0 or price > MAX_PRICE:
        raise HTTPException(status_code=400, detail="가격을 다시 확인해주세요")
    auction_end_at = None
    if sale_type == "auction":
        if auction_minutes not in AUCTION_DURATIONS_MIN:
            raise HTTPException(status_code=400, detail="경매 기간을 선택해주세요")
        if buy_now_price is not None and buy_now_price <= price:
            raise HTTPException(status_code=400, detail="즉시구매가는 시작가보다 높아야 해요")
        if buy_now_price is not None and buy_now_price > MAX_PRICE:
            raise HTTPException(status_code=400, detail="즉시구매가를 다시 확인해주세요")
        auction_end_at = fmt_time(now_utc() + timedelta(minutes=auction_minutes))
    elif sale_type == "fixed":
        buy_now_price = None  # 고정가 상품은 price로 즉시구매
        if not 1 <= quantity <= MAX_QUANTITY:
            raise HTTPException(status_code=400, detail="수량을 다시 확인해주세요")
    else:
        raise HTTPException(status_code=400, detail="잘못된 판매 방식입니다")
    if sale_type == "auction":
        quantity = 1

    seller_name = seller["seller_name"]
    booth_number = seller["booth_number"]
    contact_link = seller["contact_link"]

    item_id = str(uuid.uuid4())[:8]
    uploads = [f for f in (images or []) if f is not None] or ([image] if image is not None else [])
    if not uploads:
        raise HTTPException(status_code=400, detail="사진을 1장 이상 올려주세요")
    if len(uploads) > MAX_PHOTOS:
        raise HTTPException(status_code=400, detail=f"사진은 최대 {MAX_PHOTOS}장까지 올릴 수 있어요")

    # 먼저 전부 읽고 크기를 확인한 뒤 저장한다 (중간에 실패하면 아무것도 남기지 않음)
    raw = []
    for upload in uploads:
        contents = await upload.read()
        if len(contents) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail=f"사진이 너무 커요 (장당 {MAX_UPLOAD_BYTES // (1024 * 1024)}MB 이하로 올려주세요)")
        raw.append((upload.filename, contents))

    saved_names = []
    for n, (original_name, contents) in enumerate(raw):
        base = item_id if n == 0 else f"{item_id}-{n}"
        # 원본 대신 '확대용 고화질'(긴 변 MASTER_SIDE px JPEG)로 줄여서 보관한다 → 사진 한 장 ~1MB.
        # 줄이지 못하는 형식이면 받은 그대로 저장한다.
        master = make_master_jpeg(contents)
        if master is not None:
            filename, contents = f"{base}.jpg", master
        else:
            filename = f"{base}{Path(original_name or 'jpg').suffix or '.jpg'}"
        with open(UPLOAD_DIR / filename, "wb") as f:
            f.write(contents)
        saved_names.append(filename)
    image_filename = saved_names[0]
    image_paths = [f"/uploads/{name}" for name in saved_names]
    # 응답을 보낸 뒤 줄인 사진을 미리 만들어 둔다 → 첫 손님도 만드는 시간을 기다리지 않음
    if background_tasks is not None:
        for name in saved_names:
            background_tasks.add_task(prepare_resized_images, name)

    conn = get_db()
    conn.execute(
        """
        INSERT INTO items
        (id, seller_token, seller_name, booth_number, category, title, description, price, image_path, contact_link,
         sale_type, buy_now_price, auction_end_at, images, quantity)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            item_id,
            token,
            seller_name,
            booth_number,
            category,
            title,
            description,
            price,
            f"/uploads/{image_filename}",
            contact_link,
            sale_type,
            buy_now_price,
            auction_end_at,
            json.dumps(image_paths),
            quantity,
        ),
    )
    conn.commit()
    conn.close()

    return {"id": item_id, "message": "등록되었습니다"}


# ---------------------------------------------------------------------------
# 소비자: 상품 목록 (카테고리 필터)
# ---------------------------------------------------------------------------
@app.get("/api/items")
def list_items(category: Optional[str] = None, status: Optional[str] = "available", sort: Optional[str] = None):
    """
    status는 쉼표로 여러 개 지정 가능 (예: available,reserved,sold_out).
    판매중 → 예약중 → 판매완료 순으로, 같은 상태 안에서는 최신순.
    """
    finalize_expired_auctions()
    conn = get_db()
    query = "SELECT * FROM item_view WHERE 1=1"
    params = []
    if category and category != "전체":
        query += " AND category = ?"
        params.append(category)
    statuses = [s.strip() for s in (status or "").split(",") if s.strip()]
    if statuses:
        query += f" AND status IN ({','.join('?' * len(statuses))})"
        params.extend(statuses)
    if sort == "recent":
        # 둘러보기: 상태와 상관없이 등록순 → 예약중·판매완료가 중간중간 섞여 '팔리고 있다'는 느낌을 준다
        query += " ORDER BY created_at DESC, id"
    else:
        query += """
            ORDER BY CASE status
                       WHEN 'available' THEN 0
                       WHEN 'reserved' THEN 1
                       WHEN 'sold_out' THEN 2
                       ELSE 3
                     END,
                     created_at DESC
        """
    rows = conn.execute(query, params).fetchall()
    conn.close()
    now = now_utc()
    return [public_item(row, now) for row in rows]


@app.get("/api/items/{item_id}")
def get_item(item_id: str):
    # 조회만 한다. 조회수는 손님이 상세를 열 때 /view로 따로 센다 (셀러 미리보기·새로고침은 제외)
    finalize_expired_auctions()
    conn = get_db()
    row = conn.execute("SELECT * FROM item_view WHERE id = ?", (item_id,)).fetchone()
    conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="상품을 찾을 수 없습니다")
    return public_item(row)


@app.post("/api/items/{item_id}/view")
def count_item_view(item_id: str):
    conn = get_db()
    cur = conn.execute("UPDATE items SET views = views + 1 WHERE id = ?", (item_id,))
    conn.commit()
    conn.close()
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="상품을 찾을 수 없습니다")
    return {"ok": True}


@app.post("/api/items/{item_id}/share")
def count_item_share(item_id: str):
    """손님이 상세의 [공유]로 공유창을 열어 보냈거나 링크를 복사했을 때 1 증가"""
    conn = get_db()
    cur = conn.execute("UPDATE items SET shares = shares + 1 WHERE id = ?", (item_id,))
    conn.commit()
    conn.close()
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="상품을 찾을 수 없습니다")
    return {"ok": True}


@app.post("/api/items/{item_id}/like")
def toggle_like(item_id: str, payload: LikeToggle):
    conn = get_db()
    delta = 1 if payload.liked else -1
    conn.execute("UPDATE items SET likes = MAX(likes + ?, 0) WHERE id = ?", (delta, item_id))  # 0 아래로는 안 내려감
    conn.commit()
    row = conn.execute("SELECT likes FROM items WHERE id = ?", (item_id,)).fetchone()
    conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="상품을 찾을 수 없습니다")
    return {"likes": row["likes"]}


def check_item_ownership(item_id: str, token: str) -> dict:
    conn = get_db()
    row = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
    conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="상품을 찾을 수 없습니다")
    item = dict(row)
    if item["seller_token"] != token:
        raise HTTPException(status_code=403, detail="본인이 등록한 상품만 관리할 수 있어요")
    return item


class ItemStatusUpdate(BaseModel):
    token: str
    status: str  # available | reserved | sold_out


@app.patch("/api/items/{item_id}/status")
def update_status(item_id: str, payload: ItemStatusUpdate):
    if payload.status not in ("available", "reserved", "sold_out"):
        raise HTTPException(status_code=400, detail="잘못된 상태값입니다")
    finalize_expired_auctions()
    with write_tx() as tx:
        row = tx.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="상품을 찾을 수 없습니다")
        item = dict(row)
        if item["seller_token"] != payload.token:
            raise HTTPException(status_code=403, detail="본인이 등록한 상품만 관리할 수 있어요")

        if item["sale_type"] == "auction":
            # 진행 중/유찰된 경매를 셀러가 임의로 바꾸면 입찰자 입장에서 결과가 뒤집힌다
            if item["status"] in ("available", "unsold"):
                raise HTTPException(status_code=400, detail="경매 상품은 낙찰 후에만 상태를 바꿀 수 있어요")
            if payload.status == "available":
                raise HTTPException(status_code=400, detail="낙찰된 경매는 다시 판매중으로 돌릴 수 없어요")

        order_status = {"available": "canceled", "reserved": "pending", "sold_out": "completed"}[payload.status]
        # 고정가 상품을 '판매중'으로 되돌리면 = 즉시구매자가 거래를 안 한 것 → 해당 거래를 취소 처리
        tx.execute(
            "UPDATE orders SET status = ? WHERE item_id = ? AND status != 'canceled'",
            (order_status, item_id),
        )
        tx.execute(
            "UPDATE items SET status = ?, version = version + 1 WHERE id = ?",
            (payload.status, item_id),
        )
        if payload.status != "sold_out" and (item.get("quantity") or 0) == 0:
            # 수량 0(판매완료)에서 다시 판매중/예약중으로 돌리면 최소 1개는 있는 것으로
            tx.execute("UPDATE items SET quantity = 1 WHERE id = ?", (item_id,))
    return {"status": payload.status}


class ItemUpdate(BaseModel):
    token: str
    category: str
    title: str
    description: str = ""
    price: int
    quantity: Optional[int] = None  # 안 보내면 그대로 (예전 화면 호환)


@app.patch("/api/items/{item_id}")
def edit_item(item_id: str, payload: ItemUpdate):
    if payload.price <= 0 or payload.price > MAX_PRICE:
        raise HTTPException(status_code=400, detail="가격을 다시 확인해주세요")
    with write_tx() as tx:
        row = tx.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="상품을 찾을 수 없습니다")
        item = dict(row)
        if item["seller_token"] != payload.token:
            raise HTTPException(status_code=403, detail="본인이 등록한 상품만 관리할 수 있어요")
        if item["sale_type"] == "auction" and payload.price != item["price"]:
            if item["bid_count"] > 0:
                raise HTTPException(status_code=400, detail="입찰이 들어온 경매는 시작가를 바꿀 수 없어요")
            if item["buy_now_price"] and payload.price >= item["buy_now_price"]:
                raise HTTPException(status_code=400, detail="시작가는 즉시구매가보다 낮아야 해요")
        tx.execute(
            "UPDATE items SET category = ?, title = ?, description = ?, price = ?, version = version + 1 WHERE id = ?",
            (payload.category, payload.title, payload.description, payload.price, item_id),
        )
        if payload.quantity is not None and payload.quantity != (item.get("quantity") or 1):
            apply_quantity(tx, item, payload.quantity)
        row = tx.execute("SELECT * FROM item_view WHERE id = ?", (item_id,)).fetchone()
    return public_item(row)


def apply_quantity(tx, item: dict, quantity: int):
    """수량을 바꾸고 상태를 맞춘다: 0개 → 판매완료, 판매완료였다가 다시 늘리면 → 판매중.
    즉시구매로 예약된 거래가 걸려 있으면(한 사람 = 상품 전체) 수량을 바꾸지 않는다."""
    if item["sale_type"] != "fixed":
        raise HTTPException(status_code=400, detail="경매 상품은 수량을 바꿀 수 없어요")
    if not 0 <= quantity <= MAX_QUANTITY:
        raise HTTPException(status_code=400, detail="수량을 다시 확인해주세요")
    active = tx.execute(
        "SELECT 1 FROM orders WHERE item_id = ? AND status = 'pending'", (item["id"],)
    ).fetchone()
    if active and quantity != (item.get("quantity") or 1):
        raise HTTPException(status_code=409, detail="예약된 거래가 있어요. 거래를 먼저 마무리해주세요")
    status = item["status"]
    if quantity == 0:
        status = "sold_out"
    elif status == "sold_out":
        status = "available"
        # 판매완료로 닫혔던 즉시구매 거래가 있으면 그대로 둔다 (그 1개는 이미 팔림)
    tx.execute(
        "UPDATE items SET quantity = ?, status = ?, version = version + 1 WHERE id = ?",
        (quantity, status, item["id"]),
    )


class ItemQuantityUpdate(BaseModel):
    token: str
    quantity: int


@app.patch("/api/items/{item_id}/quantity")
def update_quantity(item_id: str, payload: ItemQuantityUpdate):
    """셀러 '내 상품'의 −/+ 버튼. 팔릴 때마다 셀러가 줄이고, 0이 되면 판매완료"""
    with write_tx() as tx:
        row = tx.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="상품을 찾을 수 없습니다")
        item = dict(row)
        if item["seller_token"] != payload.token:
            raise HTTPException(status_code=403, detail="본인이 등록한 상품만 관리할 수 있어요")
        apply_quantity(tx, item, payload.quantity)
        updated = tx.execute("SELECT * FROM item_view WHERE id = ?", (item_id,)).fetchone()
    return public_item(updated)


@app.delete("/api/items/{item_id}")
def delete_item(item_id: str, token: str):
    item = check_item_ownership(item_id, token)
    with write_tx() as tx:
        row = tx.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="상품을 찾을 수 없습니다")
        if row["sale_type"] == "auction" and row["status"] == "available" and row["bid_count"] > 0:
            raise HTTPException(status_code=400, detail="입찰이 진행 중인 경매는 삭제할 수 없어요")
        tx.execute("DELETE FROM bids WHERE item_id = ?", (item_id,))
        tx.execute("DELETE FROM orders WHERE item_id = ?", (item_id,))
        tx.execute("DELETE FROM items WHERE id = ?", (item_id,))
    # 업로드된 이미지 파일(모든 사진 + 줄인 사진)도 같이 정리
    for path in item_image_paths(dict(item)):
        remove_image_files(path)
    return {"message": "삭제되었습니다"}


@app.get("/api/sellers/{token}/items")
def my_items(token: str):
    """셀러 본인 토큰으로 본인이 등록한 상품 목록 조회"""
    if not get_seller_by_token(token):
        raise HTTPException(status_code=403, detail="유효하지 않은 셀러 토큰입니다")
    finalize_expired_auctions()
    conn = get_db()
    rows = conn.execute(
        "SELECT * FROM item_view WHERE seller_token = ? ORDER BY created_at DESC", (token,)
    ).fetchall()
    now = now_utc()
    result = []
    for row in rows:
        item = public_item(row, now)
        # 셀러 본인에게만 구매자(낙찰자) 연락처를 보여준다 — 거래는 앱 밖에서 진행
        order = conn.execute(
            "SELECT buyer_name, buyer_contact, price, order_type, status, created_at "
            "FROM orders WHERE item_id = ? AND status != 'canceled'",
            (row["id"],),
        ).fetchone()
        item["order"] = dict(order) if order else None
        result.append(item)
    conn.close()
    return result


# ---------------------------------------------------------------------------
# 구매자: 입찰 / 즉시구매
# 소비자는 로그인이 없으므로, 브라우저에서 만든 익명 토큰(buyer_token) + 닉네임 + 연락처로 식별한다.
# buyer_token은 본인 브라우저만 알고 있고, 공개 응답에는 절대 내보내지 않는다.
# ---------------------------------------------------------------------------
class BuyerIn(BaseModel):
    buyer_token: str
    buyer_name: str
    buyer_contact: str


class BidIn(BuyerIn):
    amount: int


def validate_buyer(payload: BuyerIn) -> dict:
    token = payload.buyer_token.strip()
    name = payload.buyer_name.strip()
    contact = payload.buyer_contact.strip()
    if not (16 <= len(token) <= 64):
        raise HTTPException(status_code=400, detail="구매자 정보가 올바르지 않아요. 새로고침 후 다시 시도해주세요")
    if not (1 <= len(name) <= 20):
        raise HTTPException(status_code=400, detail="닉네임을 1~20자로 입력해주세요")
    if not (1 <= len(contact) <= 50):
        raise HTTPException(status_code=400, detail="연락처를 입력해주세요")
    return {"buyer_token": token, "buyer_name": name, "buyer_contact": contact}


@app.post("/api/items/{item_id}/bids")
def place_bid(item_id: str, payload: BidIn):
    buyer = validate_buyer(payload)
    finalize_expired_auctions()
    now = now_utc()
    extended = False

    with write_tx() as tx:
        row = tx.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="상품을 찾을 수 없습니다")
        item = dict(row)
        if item["sale_type"] != "auction":
            raise HTTPException(status_code=400, detail="경매 상품이 아니에요")
        if not is_auction_open(item, now):
            raise HTTPException(status_code=409, detail="이미 종료된 경매예요")
        if buyer["buyer_token"] == item["seller_token"]:
            raise HTTPException(status_code=403, detail="본인 상품에는 입찰할 수 없어요")

        amount = payload.amount
        required = next_min_bid(item)
        if amount < required:
            raise HTTPException(
                status_code=409, detail=f"{required:,}원 이상부터 입찰할 수 있어요 (그새 다른 입찰이 들어왔을 수 있어요)"
            )
        if amount > MAX_PRICE:
            raise HTTPException(status_code=400, detail="입찰 금액을 다시 확인해주세요")
        if item["bid_count"] == 0 and item["buy_now_price"] and amount >= item["buy_now_price"]:
            raise HTTPException(status_code=400, detail="즉시구매가 이상이라면 즉시구매를 이용해주세요")

        # 스나이핑 방지: 마감 직전 입찰이면 마감을 뒤로 민다
        end_at = parse_time(item["auction_end_at"])
        if end_at - now <= ANTI_SNIPING_WINDOW:
            end_at = now + ANTI_SNIPING_WINDOW
            extended = True

        bid_id = str(uuid.uuid4())[:12]
        tx.execute(
            "INSERT INTO bids (id, item_id, buyer_token, buyer_name, buyer_contact, amount, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (bid_id, item_id, buyer["buyer_token"], buyer["buyer_name"], buyer["buyer_contact"], amount, fmt_time(now)),
        )
        cur = tx.execute(
            """
            UPDATE items
               SET current_price = ?, highest_bid_id = ?, bid_count = bid_count + 1,
                   auction_end_at = ?, version = version + 1
             WHERE id = ? AND version = ? AND status = 'available'
            """,
            (amount, bid_id, fmt_time(end_at), item_id, item["version"]),
        )
        if cur.rowcount != 1:
            # 읽은 뒤에 누군가 먼저 반영함 → 이 트랜잭션 전체(입찰 insert 포함) 롤백
            raise HTTPException(status_code=409, detail="다른 입찰이 먼저 반영됐어요. 다시 시도해주세요")
        updated = tx.execute("SELECT * FROM item_view WHERE id = ?", (item_id,)).fetchone()

    return {"bid_id": bid_id, "extended": extended, "item": public_item(updated, now)}


@app.post("/api/items/{item_id}/buy-now")
def buy_now(item_id: str, payload: BuyerIn, request: Request, background: BackgroundTasks):
    buyer = validate_buyer(payload)
    finalize_expired_auctions()
    now = now_utc()

    with write_tx() as tx:
        row = tx.execute("SELECT * FROM item_view WHERE id = ?", (item_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="상품을 찾을 수 없습니다")
        item = dict(row)
        if buyer["buyer_token"] == item["seller_token"]:
            raise HTTPException(status_code=403, detail="본인 상품은 구매할 수 없어요")
        if item["status"] != "available":
            raise HTTPException(status_code=409, detail="이미 판매됐거나 예약된 상품이에요")
        if item["sale_type"] == "auction":
            if not item["buy_now_price"]:
                raise HTTPException(status_code=400, detail="즉시구매가 없는 경매예요")
            if not is_auction_open(item, now):
                raise HTTPException(status_code=409, detail="이미 종료된 경매예요")
            if item["bid_count"] > 0:
                raise HTTPException(status_code=409, detail="입찰이 시작돼서 즉시구매가 마감됐어요")
            price = item["buy_now_price"]
        else:
            if (item.get("quantity") or 1) > 1:
                raise HTTPException(status_code=409, detail="수량이 여러 개인 상품은 문의로 거래해주세요")
            price = item["price"]

        # 조건부 UPDATE: 입찰/다른 즉시구매가 먼저 반영됐다면 version이 달라져 0건 갱신
        cur = tx.execute(
            "UPDATE items SET status = 'reserved', version = version + 1 "
            "WHERE id = ? AND version = ? AND status = 'available' AND bid_count = 0",
            (item_id, item["version"]),
        )
        if cur.rowcount != 1:
            raise HTTPException(status_code=409, detail="한발 늦었어요. 다른 분이 먼저 구매했어요")

        order_id = str(uuid.uuid4())[:8]
        tx.execute(
            """
            INSERT INTO orders (id, item_id, buyer_token, buyer_name, buyer_contact, price, order_type, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 'buy_now', ?)
            """,
            (order_id, item_id, buyer["buyer_token"], buyer["buyer_name"], buyer["buyer_contact"], price, fmt_time(now)),
        )

    background.add_task(
        notify_new_order, item["seller_token"], item["title"], buyer["buyer_name"], price,
        item["sale_type"] == "auction", push_subject(request),
    )
    return {
        "order_id": order_id,
        "price": price,
        "seller_name": item["seller_name"],
        "booth_number": item["booth_number"],
        "contact_link": item["contact_link"],
        "contact_phone": item["contact_phone"],
    }


class CancelReservationIn(BaseModel):
    buyer_token: str


@app.post("/api/items/{item_id}/cancel-reservation")
def cancel_reservation(item_id: str, payload: CancelReservationIn, request: Request, background: BackgroundTasks):
    """손님이 '예약하기'로 잡은 고정가 상품을 스스로 취소한다.
    예약한 그 기기(buyer_token)에서만, 셀러가 아직 판매완료로 닫지 않았을 때만. 상품은 바로 판매중으로 돌아간다."""
    with write_tx() as tx:
        row = tx.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="상품을 찾을 수 없습니다")
        item = dict(row)
        order = tx.execute(
            "SELECT * FROM orders WHERE item_id = ? AND buyer_token = ? AND status != 'canceled'",
            (item_id, payload.buyer_token),
        ).fetchone()
        if not order or item["sale_type"] == "auction" or order["order_type"] != "buy_now":
            raise HTTPException(status_code=404, detail="이 기기에서 예약한 상품이 아니에요")
        if order["status"] == "completed" or item["status"] == "sold_out":
            raise HTTPException(status_code=409, detail="이미 거래가 끝난 상품이라 취소할 수 없어요. 셀러에게 연락해주세요")
        tx.execute("UPDATE orders SET status = 'canceled' WHERE id = ?", (order["id"],))
        tx.execute(
            "UPDATE items SET status = 'available', version = version + 1 WHERE id = ? AND status = 'reserved'",
            (item_id,),
        )
    background.add_task(
        notify_seller, item["seller_token"], f"↩️ 예약 취소 · {item['title']}",
        f"{order['buyer_name']} 님이 예약을 취소했어요. 다시 판매중으로 바뀌었어요",
        seller_items_url(item["seller_token"]), "order", push_subject(request),
    )
    return {"status": "available"}


@app.get("/api/items/{item_id}/bids")
def item_bids(item_id: str, buyer_token: Optional[str] = None):
    """
    경매 상세 화면 폴링용. 조회수를 올리지 않는다.
    입찰자 이름은 마스킹하고 연락처는 내보내지 않는다. buyer_token을 주면 '내 입찰' 여부만 표시.
    """
    finalize_expired_auctions()
    conn = get_db()
    row = conn.execute("SELECT * FROM item_view WHERE id = ?", (item_id,)).fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="상품을 찾을 수 없습니다")
    bids = conn.execute(
        "SELECT id, buyer_token, buyer_name, amount, created_at FROM bids "
        "WHERE item_id = ? ORDER BY amount DESC LIMIT 20",
        (item_id,),
    ).fetchall()
    order = conn.execute(
        "SELECT buyer_token, order_type FROM orders WHERE item_id = ? AND status != 'canceled'", (item_id,)
    ).fetchone()
    conn.close()

    mine = lambda token: bool(buyer_token) and token == buyer_token  # noqa: E731
    return {
        "item": public_item(row),
        "bids": [
            {
                "bidder": mask_name(b["buyer_name"]),
                "amount": b["amount"],
                "created_at": b["created_at"],
                "is_mine": mine(b["buyer_token"]),
            }
            for b in bids
        ],
        "i_am_highest": bool(bids) and mine(bids[0]["buyer_token"]),
        "i_won": bool(order) and mine(order["buyer_token"]),
    }


@app.get("/api/buyers/{buyer_token}/activity")
def buyer_activity(buyer_token: str):
    """내가 입찰했거나 구매한 상품 목록 + 각 상품에서의 내 상태"""
    finalize_expired_auctions()
    conn = get_db()
    rows = conn.execute(
        """
        SELECT * FROM item_view
         WHERE id IN (SELECT item_id FROM bids WHERE buyer_token = ?)
            OR id IN (SELECT item_id FROM orders WHERE buyer_token = ? AND status != 'canceled')
            OR id IN (SELECT item_id FROM inquiries WHERE buyer_token = ?)
         ORDER BY created_at DESC
        """,
        (buyer_token, buyer_token, buyer_token),
    ).fetchall()
    now = now_utc()
    result = []
    for row in rows:
        my_max = conn.execute(
            "SELECT MAX(amount) m FROM bids WHERE item_id = ? AND buyer_token = ?", (row["id"], buyer_token)
        ).fetchone()["m"]
        highest = conn.execute(
            "SELECT buyer_token FROM bids WHERE id = ?", (row["highest_bid_id"],)
        ).fetchone() if row["highest_bid_id"] else None
        order = conn.execute(
            "SELECT buyer_token, order_type, price FROM orders WHERE item_id = ? AND status != 'canceled'",
            (row["id"],),
        ).fetchone()

        if order and order["buyer_token"] == buyer_token:
            my_state = "won" if order["order_type"] == "auction_win" else "bought"
        elif my_max is None:
            my_state = None  # 문의만 남긴 상품
        elif row["sale_type"] == "auction" and is_auction_open(dict(row), now):
            my_state = "leading" if highest and highest["buyer_token"] == buyer_token else "outbid"
        else:
            my_state = "lost"

        item = public_item(row, now)
        item["my_max_bid"] = my_max
        item["my_state"] = my_state  # leading | outbid | won | bought | lost | None(문의만)
        replies = conn.execute(
            "SELECT COUNT(*) total, COUNT(reply) replied FROM inquiries WHERE item_id = ? AND buyer_token = ? AND hidden = 0",
            (row["id"], buyer_token),
        ).fetchone()
        item["my_inquiry"] = None if not replies["total"] else ("replied" if replies["replied"] else "waiting")
        item["my_price"] = order["price"] if my_state in ("won", "bought") else None
        result.append(item)
    conn.close()
    return result


# ---------------------------------------------------------------------------
# 피드백 (시장성 검증용 — 목표 2와 직결)
# ---------------------------------------------------------------------------
@app.post("/api/feedback")
def submit_feedback(fb: FeedbackIn):
    conn = get_db()
    fb_id = str(uuid.uuid4())[:8]
    conn.execute(
        """
        INSERT INTO feedback (id, visited_time, interest_category, revisit_intent, comment)
        VALUES (?, ?, ?, ?, ?)
        """,
        (fb_id, fb.visited_time, fb.interest_category, fb.revisit_intent, fb.comment),
    )
    conn.commit()
    conn.close()
    return {"message": "피드백이 저장되었습니다"}


@app.get("/api/stats")
def get_stats():
    """검증항목 대시보드: 재고소진율, 조회/찜, 피드백 요약"""
    conn = get_db()
    total_items = conn.execute("SELECT COUNT(*) c FROM items").fetchone()["c"]
    sold_items = conn.execute(
        "SELECT COUNT(*) c FROM items WHERE status = 'sold_out'"
    ).fetchone()["c"]
    total_views = conn.execute("SELECT SUM(views) v FROM items").fetchone()["v"] or 0
    total_likes = conn.execute("SELECT SUM(likes) l FROM items").fetchone()["l"] or 0
    feedback_count = conn.execute("SELECT COUNT(*) c FROM feedback").fetchone()["c"]
    avg_revisit = conn.execute(
        "SELECT AVG(revisit_intent) a FROM feedback WHERE revisit_intent IS NOT NULL"
    ).fetchone()["a"]
    auction_items = conn.execute("SELECT COUNT(*) c FROM items WHERE sale_type = 'auction'").fetchone()["c"]
    total_bids = conn.execute("SELECT COUNT(*) c FROM bids").fetchone()["c"]
    buy_now_orders = conn.execute(
        "SELECT COUNT(*) c FROM orders WHERE order_type = 'buy_now' AND status != 'canceled'"
    ).fetchone()["c"]
    auction_wins = conn.execute(
        "SELECT COUNT(*) c FROM orders WHERE order_type = 'auction_win' AND status != 'canceled'"
    ).fetchone()["c"]
    conn.close()
    return {
        "total_items": total_items,
        "sold_items": sold_items,
        "sell_through_rate": round(sold_items / total_items * 100, 1) if total_items else 0,
        "total_views": total_views,
        "total_likes": total_likes,
        "feedback_count": feedback_count,
        "avg_revisit_intent": round(avg_revisit, 1) if avg_revisit else None,
        "auction_items": auction_items,
        "total_bids": total_bids,
        "buy_now_orders": buy_now_orders,
        "auction_wins": auction_wins,
    }


# ---------------------------------------------------------------------------
# 줄인 사진 (모바일 목록·진열대·상세용)
#   셀러가 올린 원본(수 MB)을 그대로 보내면 휴대폰에서 늦게 뜬다.
#   /img/{size}/{파일명} 으로 요청하면 처음 한 번 줄여서 uploads/resized/에 저장해 두고 그 파일을 준다.
#   줄이지 못하는 형식이면 원본을 그대로 준다.
# ---------------------------------------------------------------------------
IMAGE_SIZES = {"thumb": 600, "large": 1200, "zoom": 2560}  # 긴 변 기준 px (목록 / 상세 / 확대 보기)
MASTER_SIDE = IMAGE_SIZES["zoom"]       # 업로드 사진은 이 크기로 줄여서 보관 (원본은 남기지 않음)
MAX_UPLOAD_BYTES = 20 * 1024 * 1024     # 장당. 프로RAW 같은 초대형 파일 방지
MAX_PHOTOS = 5                          # 상품당 사진 수
RESIZED_DIR = UPLOAD_DIR / "resized"
SAFE_IMAGE_NAME = re.compile(r"^[A-Za-z0-9_-]+\.[A-Za-z0-9]+$")


def make_master_jpeg(data: bytes) -> Optional[bytes]:
    """업로드 사진을 긴 변 MASTER_SIDE px JPEG로 줄인다 (회전 정보 반영). 못 읽는 형식이면 None."""
    try:
        from PIL import Image, ImageOps
        import io as _io
    except ImportError:
        return None
    try:
        with Image.open(_io.BytesIO(data)) as img:
            img.draft("RGB", (MASTER_SIDE, MASTER_SIDE))
            img = ImageOps.exif_transpose(img)
            if img.mode != "RGB":
                img = img.convert("RGB")
            img.thumbnail((MASTER_SIDE, MASTER_SIDE), Image.LANCZOS)
            out = _io.BytesIO()
            img.save(out, "JPEG", quality=88, optimize=False, progressive=True)
            return out.getvalue()
    except Exception:
        return None


def resized_path(size: str, filename: str) -> Path:
    return RESIZED_DIR / size / f"{Path(filename).stem}.webp"


def make_resized(src: Path, dest: Path, max_side: int) -> bool:
    try:
        from PIL import Image, ImageOps
    except ImportError:
        return False
    try:
        with Image.open(src) as img:
            img.draft("RGB", (max_side, max_side))  # JPEG은 디코딩 단계에서 미리 줄여 메모리·시간 절약
            img = ImageOps.exif_transpose(img)  # 휴대폰 사진의 회전 정보 반영
            if img.mode not in ("RGB", "RGBA"):
                img = img.convert("RGBA" if "A" in img.getbands() else "RGB")
            img.thumbnail((max_side, max_side), Image.LANCZOS)
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(f".{dest.name}.{uuid.uuid4().hex[:6]}.tmp")
            img.save(tmp, "WEBP", quality=80, method=4)
            tmp.replace(dest)
        return True
    except Exception:
        return False


def prepare_resized_images(filename: str) -> None:
    src = UPLOAD_DIR / filename
    for size, max_side in IMAGE_SIZES.items():
        if size == "zoom":
            continue  # 확대용은 보관 사진을 그대로 쓴다
        dest = resized_path(size, filename)
        if src.is_file() and not dest.is_file():
            make_resized(src, dest, max_side)


def _fits(src: Path, max_side: int) -> bool:
    try:
        from PIL import Image
        with Image.open(src) as img:
            return max(img.size) <= max_side and img.format in ("JPEG", "WEBP", "PNG")
    except Exception:
        return False


@app.get("/img/{size}/{filename}")
def resized_image(size: str, filename: str):
    if size not in IMAGE_SIZES or not SAFE_IMAGE_NAME.match(filename):
        raise HTTPException(status_code=404, detail="Not Found")
    src = UPLOAD_DIR / filename
    if not src.is_file():
        raise HTTPException(status_code=404, detail="Not Found")
    if size == "zoom" and _fits(src, IMAGE_SIZES["zoom"]):
        return FileResponse(src)  # 이미 확대용 크기로 보관된 사진이면 그대로 (중복 저장 안 함)
    dest = resized_path(size, filename)
    if dest.is_file() or make_resized(src, dest, IMAGE_SIZES[size]):
        return FileResponse(dest, media_type="image/webp")
    return FileResponse(src)


def remove_image_files(image_path: str) -> None:
    name = Path(image_path or "").name
    if not name:
        return
    og_copy = UPLOAD_DIR / "resized" / "og" / (Path(name).stem + ".jpg")  # 공유 미리보기용 JPEG
    for path in [UPLOAD_DIR / name, og_copy] + [resized_path(size, name) for size in IMAGE_SIZES]:
        try:
            if path.is_file():
                path.unlink()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 정적 파일 서빙 (업로드 이미지 + 프론트엔드)
# ---------------------------------------------------------------------------
app.mount("/uploads", StaticFiles(directory=str(UPLOAD_DIR)), name="uploads")
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")


# ---------------------------------------------------------------------------
# 문의 남기기
# - 구매자: 질문 + 자기 연락처를 남긴다 (로그인 없이 buyer_token으로 연속 전송만 제한)
# - 셀러: 본인 상품의 문의만 보고, 구매자 연락처로 답한 뒤 '답변 완료' 처리
# - 구매자 연락처는 그 상품 셀러에게만 내려간다
# ---------------------------------------------------------------------------
INQUIRY_MAX_LEN = 300
INQUIRY_COOLDOWN = timedelta(seconds=30)  # 같은 사람이 같은 상품에 연달아 보내는 것 방지
INQUIRY_MAX_OPEN = 3  # 같은 사람이 한 상품에 답을 기다리는 문의는 최대 3건


# 공개 문의에 전화번호가 그대로 노출되지 않게 (010-1234-5678, 01012345678, 02 123 4567 등)
PHONE_IN_TEXT = re.compile(r"(?<!\d)0\d{1,2}[-.\s]?\d{3,4}[-.\s]?\d{4}(?!\d)")


class InquiryIn(BuyerIn):
    message: str
    is_private: bool = False


@app.post("/api/items/{item_id}/inquiries")
def create_inquiry(item_id: str, payload: InquiryIn, request: Request, background: BackgroundTasks):
    buyer = validate_buyer(payload)
    message = (payload.message or "").strip()
    if not message:
        raise HTTPException(status_code=400, detail="문의 내용을 입력해주세요")
    if len(message) > INQUIRY_MAX_LEN:
        raise HTTPException(status_code=400, detail=f"문의는 {INQUIRY_MAX_LEN}자 이내로 입력해주세요")
    if not payload.is_private and PHONE_IN_TEXT.search(message):
        raise HTTPException(
            status_code=400,
            detail="공개 문의에는 전화번호를 적을 수 없어요. '셀러에게만 보이기'를 선택해주세요",
        )
    now = now_utc()
    with write_tx() as tx:
        item = tx.execute("SELECT id, seller_token, status, title FROM items WHERE id = ?", (item_id,)).fetchone()
        if not item:
            raise HTTPException(status_code=404, detail="상품을 찾을 수 없습니다")
        if item["status"] == "sold_out":
            raise HTTPException(status_code=409, detail="이미 판매완료된 상품이에요")
        if buyer["buyer_token"] == item["seller_token"]:
            raise HTTPException(status_code=403, detail="본인 상품에는 문의할 수 없어요")
        recent = tx.execute(
            "SELECT created_at FROM inquiries WHERE item_id = ? AND buyer_token = ? ORDER BY created_at DESC LIMIT 1",
            (item_id, buyer["buyer_token"]),
        ).fetchone()
        if recent and now - parse_time(recent["created_at"]) < INQUIRY_COOLDOWN:
            raise HTTPException(status_code=429, detail="잠시 후 다시 보내주세요")
        open_count = tx.execute(
            "SELECT COUNT(*) c FROM inquiries WHERE item_id = ? AND buyer_token = ? AND status = 'open'",
            (item_id, buyer["buyer_token"]),
        ).fetchone()["c"]
        if open_count >= INQUIRY_MAX_OPEN:
            raise HTTPException(status_code=429, detail="셀러가 답하기 전까지는 더 보낼 수 없어요")
        inquiry_id = str(uuid.uuid4())[:12]
        tx.execute(
            """
            INSERT INTO inquiries (id, item_id, seller_token, buyer_token, buyer_name, buyer_contact, message,
                                   is_private, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (inquiry_id, item_id, item["seller_token"], buyer["buyer_token"], buyer["buyer_name"],
             buyer["buyer_contact"], message, int(payload.is_private), fmt_time(now)),
        )
    background.add_task(
        notify_new_inquiry, item["seller_token"], item["title"], message, bool(payload.is_private),
        push_subject(request),
    )
    return {"id": inquiry_id, "status": "open"}


@app.get("/api/sellers/{token}/inquiries")
def seller_inquiries(token: str):
    if not get_seller_by_token(token):
        raise HTTPException(status_code=403, detail="유효하지 않은 셀러 토큰입니다")
    conn = get_db()
    rows = conn.execute(
        """
        SELECT q.id, q.item_id, i.title AS item_title, q.buyer_name, q.buyer_contact, q.message, q.status,
               q.created_at, q.reply, q.replied_at, q.is_private, q.hidden
        FROM inquiries q JOIN items i ON i.id = q.item_id
        WHERE q.seller_token = ?
        ORDER BY q.status = 'answered', q.created_at DESC
        """,
        (token,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ---------------- 문의 알림 (웹 푸시) ----------------
# 셀러가 홈 화면에 추가한 웹앱(아이폰 iOS 16.4+) 또는 크롬(갤럭시)에서 '문의 알림 받기'를 누르면 구독이 저장되고,
# 새 문의가 들어올 때마다 그 셀러의 구독들로 알림을 보낸다. 아이콘 숫자는 답을 기다리는 문의 수.
VAPID_FILE = DATA_DIR / "vapid.json"
_vapid_cache: dict = {}


def vapid_keys() -> dict:
    """VAPID 키 한 쌍. 환경변수가 있으면 쓰고, 없으면 처음 한 번 만들어 DATA_DIR에 저장한다
    (키가 바뀌면 기존 구독이 전부 무효가 되므로 디스크에 보관)"""
    if _vapid_cache:
        return _vapid_cache
    pem, public = os.environ.get("VAPID_PRIVATE_PEM"), os.environ.get("VAPID_PUBLIC_KEY")
    if not (pem and public):
        if VAPID_FILE.exists():
            saved = json.loads(VAPID_FILE.read_text(encoding="utf-8"))
            pem, public = saved["private_pem"], saved["public_key"]
        else:
            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.asymmetric import ec

            key = ec.generate_private_key(ec.SECP256R1())
            pem = key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            ).decode()
            raw = key.public_key().public_bytes(
                serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
            )
            public = base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
            try:  # 서버 프로세스가 여러 개여도 키는 하나만: 먼저 만든 쪽이 이기고 나머지는 그걸 읽는다
                fd = os.open(VAPID_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump({"private_pem": pem, "public_key": public}, f)
            except FileExistsError:
                saved = json.loads(VAPID_FILE.read_text(encoding="utf-8"))
                pem, public = saved["private_pem"], saved["public_key"]
            print(f"[푸시] 알림 키 위치: {VAPID_FILE}", flush=True)
    _vapid_cache.update({"private_pem": pem, "public_key": public})
    return _vapid_cache


def push_subject(request: Optional[Request]) -> str:
    """푸시 서버(애플 등)에 알리는 발신자. 실제 사이트 주소를 쓴다 (localhost는 애플이 거절)"""
    subject = os.environ.get("VAPID_SUBJECT")
    if subject:
        return subject
    if request is None:  # 요청 밖(경매 마감 등): Render가 넣어주는 사이트 주소
        site = os.environ.get("RENDER_EXTERNAL_URL", "")
        return site if site.startswith("https://") else "mailto:noreply@example.com"
    host = request.url.hostname or ""
    if host in ("localhost", "127.0.0.1", "testserver") or not host:
        return "mailto:noreply@example.com"
    return f"https://{host}"


def send_web_push(subscription: dict, payload: dict, subject: str) -> int:
    """알림 1건 발송. 성공하면 201 같은 2xx, 구독이 사라졌으면 404/410을 돌려준다"""
    from py_vapid import Vapid
    from pywebpush import WebPushException, webpush

    try:
        res = webpush(
            subscription_info=subscription,
            data=json.dumps(payload, ensure_ascii=False),
            vapid_private_key=Vapid.from_pem(vapid_keys()["private_pem"].encode()),
            vapid_claims={"sub": subject},
            ttl=24 * 60 * 60,
            headers={"Urgency": "high"},
            timeout=10,
        )
        return res.status_code
    except WebPushException as e:
        status = e.response.status_code if e.response is not None else 0
        body = (e.response.text or "")[:300] if e.response is not None else str(e)
        print(f"[푸시 실패] status={status} endpoint={subscription['endpoint'][:60]} body={body}", flush=True)
        return status


def open_inquiry_count(conn, seller_token: str) -> int:
    return conn.execute(
        "SELECT COUNT(*) c FROM inquiries WHERE seller_token = ? AND status = 'open' AND COALESCE(hidden, 0) = 0",
        (seller_token,),
    ).fetchone()["c"]


def push_to_seller(seller_token: str, payload: dict, subject: str, results: Optional[list] = None) -> int:
    """셀러의 모든 구독으로 발송하고, 없어진 구독은 지운다. 보낸 건수를 돌려준다
    (results를 넘기면 구독별 결과 상태코드를 담아준다 — 테스트 버튼에서 실패 이유를 보여주려고)"""
    conn = get_db()
    subs = conn.execute(
        "SELECT endpoint, p256dh, auth FROM push_subscriptions WHERE seller_token = ?", (seller_token,)
    ).fetchall()
    conn.close()
    sent, gone = 0, []
    for sub in subs:
        info = {"endpoint": sub["endpoint"], "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]}}
        try:
            status = send_web_push(info, payload, subject)
        except Exception as e:  # 알림 실패가 문의 저장을 막으면 안 된다
            print(f"[푸시 실패] {type(e).__name__}: {e}", flush=True)
            if results is not None:
                results.append(type(e).__name__)
            continue
        if results is not None:
            results.append(status)
        if status in (404, 410):
            gone.append(sub["endpoint"])
        elif 200 <= status < 300:
            sent += 1
        else:
            print(f"[푸시 실패] status={status}", flush=True)
    if gone:
        print(f"[푸시] 없어진 구독 {len(gone)}건 삭제 (404/410)", flush=True)
    if gone:
        with write_tx() as tx:
            tx.executemany("DELETE FROM push_subscriptions WHERE endpoint = ?", [(e,) for e in gone])
    return sent


def market_icon() -> str:
    market_id = current_market_id()
    if (THEMES_DIR / market_id / "icons" / "icon-192.png").exists():
        return f"/static/themes/{market_id}/icons/icon-192.png"
    return "/static/icons/icon-192.png"


def seller_inbox_url(seller_token: str) -> str:
    return f"/my?token={seller_token}&tab=inquiries"


def notify_new_inquiry(seller_token: str, item_title: str, message: str, is_private: bool, subject: str):
    conn = get_db()
    count = open_inquiry_count(conn, seller_token)
    conn.close()
    # 잠금화면에 그대로 보이므로, 셀러에게만 보이는 문의는 내용(연락처가 들어 있을 수 있음)을 숨긴다
    body = "🔒 셀러에게만 보이는 문의예요. 눌러서 확인하세요" if is_private else message[:120]
    push_to_seller(seller_token, {
        "title": f"새 문의 · {item_title}",
        "body": body,
        "url": seller_inbox_url(seller_token),
        "badge": count,
        "tag": "inquiry",
        "icon": market_icon(),
    }, subject)


def won_text(n: int) -> str:
    return f"{n:,}원"


def seller_items_url(seller_token: str) -> str:
    return f"/my?token={seller_token}&tab=items"


def notify_seller(seller_token: str, title: str, body: str, url: str, tag: str, subject: str):
    conn = get_db()
    count = open_inquiry_count(conn, seller_token)
    conn.close()
    push_to_seller(seller_token, {
        "title": title, "body": body, "url": url, "badge": count, "tag": tag, "icon": market_icon(),
    }, subject)


def notify_new_order(seller_token: str, item_title: str, buyer_name: str, price: int, is_auction: bool, subject: str):
    """예약하기(고정가) / 즉시구매(경매). 연락처는 잠금화면에 보이지 않게 셀러 화면에서만"""
    head = "⚡ 즉시구매" if is_auction else "📌 새 예약"
    notify_seller(
        seller_token, f"{head} · {item_title}",
        f"{buyer_name} 님 · {won_text(price)} — 눌러서 연락처 확인하고 연락해주세요",
        seller_items_url(seller_token), "order", subject,
    )


def notify_auction_wins(wins: list, subject: str):
    for w in wins:
        try:
            notify_seller(
                w["seller_token"], f"🎉 낙찰 · {w['title']}",
                f"{w['buyer_name']} 님 · {won_text(w['price'])} — 눌러서 연락처 확인하고 연락해주세요",
                seller_items_url(w["seller_token"]), "order", subject,
            )
        except Exception as e:
            print(f"[푸시 실패] 낙찰 알림 {type(e).__name__}: {e}", flush=True)


class PushKeysIn(BaseModel):
    p256dh: str
    auth: str


class PushSubscriptionIn(BaseModel):
    endpoint: str
    keys: PushKeysIn


class PushEndpointIn(BaseModel):
    endpoint: str


@app.get("/api/push/public-key")
def push_public_key():
    return {"key": vapid_keys()["public_key"]}


@app.post("/api/sellers/{token}/push")
def subscribe_push(token: str, payload: PushSubscriptionIn):
    if not get_seller_by_token(token):
        raise HTTPException(status_code=403, detail="유효하지 않은 셀러 토큰입니다")
    if not payload.endpoint.startswith("https://") or len(payload.endpoint) > 1000:
        raise HTTPException(status_code=400, detail="알림 주소가 올바르지 않아요")
    with write_tx() as tx:
        tx.execute(
            """
            INSERT INTO push_subscriptions (endpoint, seller_token, p256dh, auth, created_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(endpoint) DO UPDATE SET seller_token = excluded.seller_token,
                p256dh = excluded.p256dh, auth = excluded.auth
            """,
            (payload.endpoint, token, payload.keys.p256dh, payload.keys.auth, fmt_time(now_utc())),
        )
    return {"ok": True}


@app.delete("/api/sellers/{token}/push")
def unsubscribe_push(token: str, payload: PushEndpointIn):
    with write_tx() as tx:
        tx.execute("DELETE FROM push_subscriptions WHERE endpoint = ? AND seller_token = ?", (payload.endpoint, token))
    return {"ok": True}


@app.post("/api/sellers/{token}/push/test")
def test_push(token: str, request: Request):
    """셀러가 알림이 제대로 오는지 직접 확인하는 버튼"""
    if not get_seller_by_token(token):
        raise HTTPException(status_code=403, detail="유효하지 않은 셀러 토큰입니다")
    conn = get_db()
    count = open_inquiry_count(conn, token)
    conn.close()
    results: list = []
    sent = push_to_seller(token, {
        "title": "🔔 알림 테스트",
        "body": "이렇게 새 문의 알림이 와요!",
        "url": seller_inbox_url(token),
        "badge": count,
        "tag": "test",
        "icon": market_icon(),
    }, push_subject(request), results)
    if not sent:
        reason = ", ".join(str(r) for r in results) or "구독 없음"
        print(f"[푸시 테스트 실패] seller={token[:6]} 결과={reason}", flush=True)
        raise HTTPException(status_code=409, detail={"message": "알림을 보내지 못했어요", "reason": reason})
    return {"sent": sent}


class InquiryStatusIn(BaseModel):
    status: str


@app.patch("/api/sellers/{token}/inquiries/{inquiry_id}")
def update_inquiry_status(token: str, inquiry_id: str, payload: InquiryStatusIn):
    if payload.status not in ("open", "answered"):
        raise HTTPException(status_code=400, detail="잘못된 상태예요")
    with write_tx() as tx:
        updated = tx.execute(
            "UPDATE inquiries SET status = ? WHERE id = ? AND seller_token = ?",
            (payload.status, inquiry_id, token),
        ).rowcount
    if not updated:
        raise HTTPException(status_code=404, detail="문의를 찾을 수 없어요")
    return {"id": inquiry_id, "status": payload.status}


class InquiryReplyIn(BaseModel):
    reply: str


@app.post("/api/sellers/{token}/inquiries/{inquiry_id}/reply")
def reply_inquiry(token: str, inquiry_id: str, payload: InquiryReplyIn):
    """셀러가 앱 안에서 답변. 같은 브라우저로 돌아온 구매자는 앱에서 바로 본다 (다시 쓰면 덮어씀)"""
    reply = (payload.reply or "").strip()
    if not reply:
        raise HTTPException(status_code=400, detail="답변 내용을 입력해주세요")
    if len(reply) > INQUIRY_MAX_LEN:
        raise HTTPException(status_code=400, detail=f"답변은 {INQUIRY_MAX_LEN}자 이내로 입력해주세요")
    with write_tx() as tx:
        updated = tx.execute(
            "UPDATE inquiries SET reply = ?, replied_at = ?, status = 'answered' WHERE id = ? AND seller_token = ?",
            (reply, fmt_time(now_utc()), inquiry_id, token),
        ).rowcount
    if not updated:
        raise HTTPException(status_code=404, detail="문의를 찾을 수 없어요")
    return {"id": inquiry_id, "status": "answered", "reply": reply}


@app.get("/api/buyers/{buyer_token}/inquiries")
def buyer_inquiries(buyer_token: str):
    """구매자 본인(같은 브라우저)의 문의와 셀러 답변. 셀러·다른 구매자 정보는 담지 않는다"""
    if not (16 <= len(buyer_token) <= 64):
        return []
    conn = get_db()
    rows = conn.execute(
        """
        SELECT q.id, q.item_id, i.title AS item_title, q.message, q.reply, q.replied_at, q.created_at, q.is_private
        FROM inquiries q JOIN items i ON i.id = q.item_id
        WHERE q.buyer_token = ? AND q.hidden = 0
        ORDER BY q.created_at DESC
        """,
        (buyer_token,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


@app.get("/api/items/{item_id}/inquiries")
def item_inquiries(item_id: str, buyer_token: str = ""):
    """
    상품 밑 공개 Q&A. 닉네임은 마스킹, 연락처는 절대 내보내지 않는다.
    비공개 문의는 문의한 본인(buyer_token)에게만 보이고, 셀러가 숨긴 문의는 빠진다.
    """
    conn = get_db()
    rows = conn.execute(
        """
        SELECT id, buyer_token, buyer_name, message, reply, replied_at, is_private, created_at
        FROM inquiries WHERE item_id = ? AND hidden = 0
        ORDER BY created_at DESC
        """,
        (item_id,),
    ).fetchall()
    conn.close()
    result = []
    for r in rows:
        mine = bool(buyer_token) and r["buyer_token"] == buyer_token
        if r["is_private"] and not mine:
            continue
        result.append({
            "id": r["id"],
            "asker": mask_name(r["buyer_name"]),
            "message": r["message"],
            "reply": r["reply"],
            "replied_at": r["replied_at"],
            "is_private": bool(r["is_private"]),
            "mine": mine,
            "created_at": r["created_at"],
        })
    return result


class InquiryHiddenIn(BaseModel):
    hidden: bool


@app.patch("/api/sellers/{token}/inquiries/{inquiry_id}/hidden")
def hide_inquiry(token: str, inquiry_id: str, payload: InquiryHiddenIn):
    """셀러가 자기 상품의 부적절한 문의를 공개 Q&A에서 숨긴다 (지우지는 않음)"""
    with write_tx() as tx:
        updated = tx.execute(
            "UPDATE inquiries SET hidden = ? WHERE id = ? AND seller_token = ?",
            (int(payload.hidden), inquiry_id, token),
        ).rowcount
    if not updated:
        raise HTTPException(status_code=404, detail="문의를 찾을 수 없어요")
    return {"id": inquiry_id, "hidden": payload.hidden}


@app.get("/api/admin/inquiries")
def admin_list_inquiries():
    conn = get_db()
    rows = conn.execute(
        """
        SELECT q.id, q.item_id, i.title AS item_title, s.seller_name, q.buyer_name, q.message, q.reply,
               q.is_private, q.hidden, q.created_at
        FROM inquiries q
        LEFT JOIN items i ON i.id = q.item_id
        LEFT JOIN sellers s ON s.token = q.seller_token
        ORDER BY q.created_at DESC
        """
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


@app.delete("/api/admin/inquiries/{inquiry_id}")
def admin_delete_inquiry(inquiry_id: str):
    """운영자: 문제 되는 문의를 완전히 삭제 (삭제 요청 대응용)"""
    with write_tx() as tx:
        deleted = tx.execute("DELETE FROM inquiries WHERE id = ?", (inquiry_id,)).rowcount
    if not deleted:
        raise HTTPException(status_code=404, detail="문의를 찾을 수 없어요")
    return {"deleted": inquiry_id}


@app.delete("/api/admin/inquiries")
def admin_delete_all_inquiries():
    """행사가 끝난 뒤 구매자 연락처가 담긴 문의를 한 번에 지운다"""
    with write_tx() as tx:
        count = tx.execute("DELETE FROM inquiries").rowcount
    return {"deleted": count}


THEMES_DIR = BASE_DIR / "static" / "themes"


def _asset_version() -> str:
    """정적 파일 내용으로 만든 짧은 버전. 배포로 CSS/JS가 바뀌면 주소가 바뀌어 브라우저가 예전 파일을 쓰지 않는다"""
    digest = hashlib.sha1()
    for path in sorted((BASE_DIR / "static").rglob("*")):
        if path.suffix in (".css", ".js", ".html") and path.is_file():
            digest.update(path.read_bytes())
    return digest.hexdigest()[:10]


ASSET_VERSION = _asset_version()
ASSET_LINK = re.compile(r'((?:href|src)="/static/[^"?]+\.(?:css|js))"')


def render_page(filename: str, status_code: int = 200, seller_token: Optional[str] = None,
                og: Optional[dict] = None) -> HTMLResponse:
    """정적 HTML에 현재 마켓의 이름·색·테마를 입혀서 내려준다.
    seller_token이 있으면(셀러 화면) 홈 화면에 추가했을 때 그 셀러의 문의 화면으로 열리는 manifest를 건다."""
    market_id = current_market_id()
    market = MARKETS[market_id]
    page = (BASE_DIR / "static" / filename).read_text(encoding="utf-8")
    name = html.escape(market["name"])

    page = page.replace("Digging Market", name)
    page = page.replace('content="#A85A45"', f'content="{market["theme_color"]}"')
    manifest_href = "/manifest.webmanifest"
    if seller_token:
        manifest_href += "?seller=" + quote(seller_token, safe="")
        page = page.replace(
            f'name="apple-mobile-web-app-title" content="{name}"',
            f'name="apple-mobile-web-app-title" content="{html.escape(market["short_name"])} 셀러"',
        )
    page = page.replace('href="/static/manifest.json"', f'href="{manifest_href}"')
    page = page.replace("<body>", f'<body data-market="{market_id}">', 1)
    if og:  # 링크 미리보기 (카톡·인스타가 읽는 태그)
        tags = "".join(
            f'<meta property="og:{k}" content="{html.escape(str(v))}" />\n' for k, v in og.items() if v
        ) + '<meta property="og:type" content="website" />\n<meta name="twitter:card" content="summary_large_image" />\n'
        if og.get("description"):
            tags += f'<meta name="description" content="{html.escape(og["description"])}" />\n'
        page = page.replace("</head>", tags + "</head>", 1)

    theme_dir = THEMES_DIR / market_id
    if (theme_dir / "icons" / "favicon.png").exists():  # 마켓별 파비콘·홈 화면 아이콘
        icons = f"/static/themes/{market_id}/icons"
        page = page.replace('href="/static/favicon.png"', f'href="{icons}/favicon.png"')
        page = page.replace('href="/static/favicon.ico"', f'href="{icons}/favicon.ico"')
        page = page.replace('href="/static/icons/apple-touch-icon.png"', f'href="{icons}/apple-touch-icon.png"')
    if (theme_dir / "theme.css").exists():
        page = page.replace(
            '<link rel="stylesheet" href="/static/style.css" />',
            '<link rel="stylesheet" href="/static/style.css" />\n'
            f'<link rel="stylesheet" href="/static/themes/{market_id}/theme.css" />',
            1,
        )
    page = ASSET_LINK.sub(rf'\1?v={ASSET_VERSION}"', page)  # 캐시 무효화용 버전
    for slot in ("HERO", "FOOTER"):
        partial = theme_dir / f"{slot.lower()}.html"
        start, end = f"<!-- {slot} -->", f"<!-- /{slot} -->"
        if partial.exists() and start in page and end in page:
            before, rest = page.split(start, 1)
            _, after = rest.split(end, 1)
            page = before + partial.read_text(encoding="utf-8") + after
    return HTMLResponse(page, status_code=status_code)


@app.get("/manifest.webmanifest")
def serve_manifest(seller: Optional[str] = None):
    market = current_market()
    manifest = json.loads((BASE_DIR / "static" / "manifest.json").read_text(encoding="utf-8"))
    market_id = current_market_id()
    if (THEMES_DIR / market_id / "icons" / "icon-192.png").exists():
        for icon in manifest.get("icons", []):
            icon["src"] = icon["src"].replace("/static/icons/", f"/static/themes/{market_id}/icons/")
    manifest.update({
        "name": market["name"],
        "short_name": market["short_name"],
        "description": market["description"],
        "theme_color": market["theme_color"],
        "background_color": market["background_color"],
    })
    if seller and get_seller_by_token(seller):
        # 셀러 화면에서 홈 화면에 추가하면 고객 메인이 아니라 그 셀러의 문의 화면으로 열린다
        # (아이폰 홈 화면 앱은 사파리와 저장 공간이 따로라 토큰을 주소에 담아야 한다)
        manifest.update({
            "id": "/seller",
            "name": f"{market['name']} 셀러",
            "short_name": f"{market['short_name']} 셀러",
            "start_url": seller_inbox_url(seller),
        })
    return JSONResponse(manifest, media_type="application/manifest+json")


@app.get("/sw.js")
def serve_service_worker():
    """알림용 서비스 워커. 사이트 전체(/)를 범위로 하려면 루트 경로에서 내려줘야 한다"""
    return FileResponse(
        BASE_DIR / "static" / "sw.js",
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/")
def serve_index(request: Request):
    market = current_market()
    event = get_event_settings()
    desc = " · ".join(x for x in (event.get("event_date"), event.get("event_place")) if x) or market["description"]
    return render_page("index.html", og={
        "title": market["name"],
        "description": desc + " — 셀러들의 물건을 미리 구경해보세요",
        "image": site_url(request) + "/og/market.jpg",
        "url": site_url(request) + "/",
    })


# ---------------- 공유 링크 (카톡 등 미리보기) ----------------
# 카톡·인스타는 자바스크립트를 실행하지 않고 HTML의 og 태그만 읽는다.
# 그래서 상품 공유는 /i/{상품ID} 로 보내고, 여기서 og 태그(사진·이름·가격)를 담은 페이지를 내려준 뒤 상세로 넘긴다.
OG_DIR = UPLOAD_DIR / "resized" / "og"


def site_url(request: Request) -> str:
    """미리보기 이미지는 전체 주소(https://…)여야 한다. Render 뒤에서는 요청이 http로 보일 수 있어 사이트 주소를 우선"""
    site = os.environ.get("RENDER_EXTERNAL_URL", "").rstrip("/")
    if site.startswith("https://"):
        return site
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    return f"{proto}://{request.headers.get('host') or request.url.netloc}"


def make_og_jpeg(src: Path, dest: Path, max_side: int = 1200, background: str = "#FFFFFF") -> bool:
    """미리보기용 JPEG (카톡은 WebP 미리보기를 안 띄울 수 있어 JPEG로). 투명 배경은 지정색으로 채운다"""
    try:
        from PIL import Image, ImageOps
        with Image.open(src) as img:
            img = ImageOps.exif_transpose(img)
            img.thumbnail((max_side, max_side), Image.LANCZOS)
            if img.mode in ("RGBA", "LA", "P"):
                img = img.convert("RGBA")
                bg = Image.new("RGB", img.size, background)
                bg.paste(img, mask=img.split()[-1])
                img = bg
            else:
                img = img.convert("RGB")
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(f".{dest.name}.{uuid.uuid4().hex[:6]}.tmp")
            img.save(tmp, "JPEG", quality=82, optimize=True)
            tmp.replace(dest)
        return True
    except Exception:
        return False


@app.get("/og/market.jpg")
def og_market_image():
    """마켓 메인 링크 미리보기 이미지: 각 마켓 첫 화면의 그림"""
    market_id = current_market_id()
    candidates = {"26": "santa.webp", "25": "print-1.jpg"}
    src = THEMES_DIR / market_id / candidates.get(market_id, "")
    if not src.is_file():
        src = THEMES_DIR / market_id / "icons" / "icon-512.png"
    if not src.is_file():
        src = BASE_DIR / "static" / "icons" / "icon-512.png"
    dest = OG_DIR / f"market-{market_id}.jpg"
    if dest.is_file() or make_og_jpeg(src, dest, background=current_market()["background_color"]):
        return FileResponse(dest, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=86400"})
    return FileResponse(src)


@app.get("/og/item/{filename}")
def og_item_image(filename: str):
    if not SAFE_IMAGE_NAME.match(filename):
        raise HTTPException(status_code=404, detail="Not Found")
    src = UPLOAD_DIR / filename
    if not src.is_file():
        raise HTTPException(status_code=404, detail="Not Found")
    dest = OG_DIR / (Path(filename).stem + ".jpg")
    if dest.is_file() or make_og_jpeg(src, dest):
        return FileResponse(dest, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=31536000, immutable"})
    return FileResponse(src)


@app.get("/i/{item_id}")
def share_item(item_id: str, request: Request):
    """상품 공유 링크: 미리보기(og) 태그를 담은 짧은 페이지 → 둘러보기 상세로 바로 이동"""
    conn = get_db()
    row = conn.execute("SELECT * FROM item_view WHERE id = ?", (item_id,)).fetchone()
    conn.close()
    target = f"/feed?item={quote(item_id, safe='')}" if row else "/feed"
    if not row:
        return RedirectResponse(target, status_code=302)
    item = dict(row)
    market = current_market()
    base = site_url(request)
    prefix = {"reserved": "[예약중] ", "sold_out": "[판매완료] "}.get(item["status"], "")
    price = item.get("buy_now_price") if item.get("sale_type") == "auction" and item.get("buy_now_price") else item.get("price")
    title = f"{prefix}{item['title']} · {won_text(price or 0)}"
    seller = item.get("seller_name") or ""
    booth = f" · {item['booth_number']}번 부스" if item.get("booth_number") and str(item["booth_number"]).isdigit() else ""
    desc = f"{seller}{booth} — {market['name']}"
    image = item_image_paths(item)[0] if item_image_paths(item) else item.get("image_path")
    m = re.match(r"^/uploads/([^/?#]+)$", image or "")
    og_image = f"{base}/og/item/{m.group(1)}" if m else f"{base}/og/market.jpg"
    e = html.escape
    page = f"""<!DOCTYPE html>
<html lang="ko"><head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{e(title)}</title>
<meta name="description" content="{e(desc)}" />
<meta property="og:type" content="product" />
<meta property="og:site_name" content="{e(market['name'])}" />
<meta property="og:title" content="{e(title)}" />
<meta property="og:description" content="{e(desc)}" />
<meta property="og:image" content="{e(og_image)}" />
<meta property="og:url" content="{e(base + '/i/' + item_id)}" />
<meta name="twitter:card" content="summary_large_image" />
<meta http-equiv="refresh" content="0; url={e(target)}" />
</head><body>
<p><a href="{e(target)}">상품 보러 가기</a></p>
<script>location.replace({json.dumps(target)});</script>
</body></html>"""
    return HTMLResponse(page, headers={"Cache-Control": "no-cache"})


@app.get("/sell")
def serve_sell(token: Optional[str] = None):
    if not token or not get_seller_by_token(token):
        return render_page("sell_denied.html", status_code=403)
    return render_page("sell.html", seller_token=token)


@app.get("/feed")
def serve_feed():
    return render_page("feed.html")


@app.get("/dashboard")
def serve_dashboard():
    return render_page("dashboard.html")


@app.get("/admin")
def serve_admin():
    return render_page("admin.html")


@app.get("/my")
def serve_my(token: Optional[str] = None):
    valid = token if token and get_seller_by_token(token) else None
    return render_page("my.html", seller_token=valid)
