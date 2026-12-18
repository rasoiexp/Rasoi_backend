import os
import shutil
import time

os.environ["DATABASE_URL"] = "sqlite:///./test_admin.db"
os.environ["ADMIN_PASSWORD"] = "secret123"
os.environ["JWT_SECRET"] = "test-secret-that-is-at-least-32-bytes-long"
os.environ["UPLOAD_DIR"] = "./test_uploads"
os.environ["ADMIN_DIST_DIR"] = "./does-not-exist"
os.environ["CLOUDINARY_CLOUD_NAME"] = ""
os.environ["CLOUDINARY_API_KEY"] = ""
os.environ["CLOUDINARY_API_SECRET"] = ""

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from admin.app.storage import media
from admin.app.database.config import get_settings
from admin.app.database.db import Base, SessionLocal, engine
from app.main import app
from admin.app.database.models import Dish, Order, OrderItem
from app.routers import admin as admin_router

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40
WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 40


@pytest.fixture(scope="module")
def client():
    Base.metadata.drop_all(engine)
    with TestClient(app) as c:
        with SessionLocal() as db:
            db.add_all([
                Dish(id=1, name="Roti", price=35, description="35 pcs", emoji="🫓", image="dishes/test-roti.png", sort_order=0),
                Dish(id=2, name="Chili Chicken", price=180, description="10 pcs", emoji="🍗", is_featured=True, sort_order=1),
            ])
            db.commit()
        yield c
    Base.metadata.drop_all(engine)
    engine.dispose()
    for f in ("test_admin.db", "test_admin.db-wal", "test_admin.db-shm"):
        for _ in range(20):
            if not os.path.exists(f):
                break
            try:
                os.remove(f)
                break
            except PermissionError:
                time.sleep(0.1)
    shutil.rmtree("test_uploads", ignore_errors=True)


@pytest.fixture(autouse=True)
def reset_limits():
    admin_router._login_limit.hits.clear()


def test_cors_preflight_allows_configured_admin_origin(client):
    origin = "https://rasoi-admin.fastapicloud.dev"
    r = client.options(
        "/api/admin/login",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        },
    )
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == origin


@pytest.fixture
def cloud_on(monkeypatch):
    s = get_settings()
    for k, v in {"cloudinary_cloud_name": "democloud", "cloudinary_api_key": "k",
                 "cloudinary_api_secret": "x", "cloudinary_folder": "rasoi/dishes"}.items():
        monkeypatch.setattr(s, k, v)


def token(client):
    r = client.post("/api/admin/login", json={"password": "secret123"})
    assert r.status_code == 200
    return {"Authorization": "Bearer " + r.json()["access_token"]}


def make_dish(client, h, name="Photo test"):
    return client.post("/api/admin/dishes", headers=h, json={"name": name, "price": 50}).json()["id"]


def make_order(name="Asha", phone="9876543210", total=395, status="Order received"):
    with SessionLocal() as db:
        o = Order(code="RX" + os.urandom(3).hex().upper(), customer_name=name, phone=phone, mode="Home Delivery",
                  address="12 Park Street", payment_method="Cash", total=total, status=status,
                  items=[OrderItem(dish_id=2, name="Chili Chicken", price_at_order=180, qty=2)])
        db.add(o)
        db.commit()
        return o.id, o.code


# ---------------- auth ----------------
def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_admin_requires_auth(client):
    assert client.get("/api/admin/orders").status_code == 401
    assert client.post("/api/admin/login", json={"password": "wrong"}).status_code == 401
    assert client.get("/api/admin/orders", headers={"Authorization": "Bearer junk"}).status_code == 401


# ---------------- images: Cloudinary first, local fallback ----------------
def test_upload_validation_and_replace_when_cloudinary_is_off(client):
    h = token(client)
    did = make_dish(client, h)
    up = lambda name, data: client.post(f"/api/admin/dishes/{did}/image", headers=h, files={"file": (name, data)})
    assert up("evil.webp", b"<script>alert(1)</script>").status_code == 415      # content checked, not extension
    assert up("big.png", PNG + b"\x00" * (4 * 1024 * 1024)).status_code == 413
    r = up("a.png", PNG)
    body = r.json()
    assert r.status_code == 200 and body["image"].startswith("/media/dishes/") and body["image"].endswith(".png")
    # Cloudinary is not configured -> still saved, and the response says so
    assert body["storage"] == "local" and body["cloud_failed"] is True
    assert "not configured" in body["warning"] and "local uploads folder" in body["warning"]
    first = body["image"]
    assert client.get(first).status_code == 200
    second = up("b.webp", WEBP).json()["image"]
    assert client.get(first).status_code == 404 and client.get(second).status_code == 200   # old file cleaned up
    assert client.post(f"/api/admin/dishes/{did}/image", files={"file": ("a.png", PNG)}).status_code == 401
    client.delete(f"/api/admin/dishes/{did}", headers=h)
    assert client.get(second).status_code == 404


def test_cloudinary_success_keeps_photo_off_local_disk(client, cloud_on, monkeypatch):
    uploaded, destroyed = [], []

    class FakeUploader:
        def upload(self, f, **kw):
            assert f.read(4) == b"\x89PNG" and kw["folder"] == "rasoi/dishes" and kw["timeout"] > 0
            uploaded.append(kw["public_id"])
            return {"secure_url": f"https://res.cloudinary.com/democloud/image/upload/v1/rasoi/dishes/{kw['public_id']}.png"}

        def destroy(self, pid, **kw):
            destroyed.append(pid)

    monkeypatch.setattr(media, "_cloudinary", lambda: FakeUploader())
    h = token(client)
    did = make_dish(client, h, "Cloud dish")
    up = lambda: client.post(f"/api/admin/dishes/{did}/image", headers=h, files={"file": ("a.png", PNG)})
    r = up().json()
    assert r["image"].startswith("https://res.cloudinary.com/democloud/image/upload/")
    assert r["storage"] == "cloudinary" and r["cloud_failed"] is False and r["warning"] is None
    up()  # replacing deletes the previous Cloudinary photo
    assert destroyed == ["rasoi/dishes/" + uploaded[0]]
    client.delete(f"/api/admin/dishes/{did}", headers=h)
    assert len(destroyed) == 2


def test_cloudinary_failure_falls_back_to_local_and_says_why(client, cloud_on, monkeypatch):
    class Broken:
        def upload(self, *a, **k):
            raise RuntimeError("Invalid Signature abc. String to sign - 'folder=x'")

    monkeypatch.setattr(media, "_cloudinary", lambda: Broken())
    h = token(client)
    did = make_dish(client, h, "Fallback dish")
    r = client.post(f"/api/admin/dishes/{did}/image", headers=h, files={"file": ("a.png", PNG)})
    body = r.json()
    assert r.status_code == 200
    assert body["image"].startswith("/media/dishes/") and body["storage"] == "local" and body["cloud_failed"] is True
    assert body["warning"].startswith("Failed to save to Cloudinary:")
    assert "CLOUDINARY_API_SECRET" in body["warning"] and "local uploads folder" in body["warning"]
    assert client.get(body["image"]).status_code == 200                     # file really is on disk and served
    # the dish keeps the local photo in the admin list too
    assert [d for d in client.get("/api/admin/dishes", headers=h).json() if d["id"] == did][0]["image"] == body["image"]
    client.delete(f"/api/admin/dishes/{did}", headers=h)


def test_both_cloud_and_local_failing_is_a_clear_500(client, cloud_on, monkeypatch):
    class Broken:
        def upload(self, *a, **k):
            raise ConnectionError("Name or service not known")

    def no_disk(*a, **k):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(media, "_cloudinary", lambda: Broken())
    monkeypatch.setattr(media, "_save_local", no_disk)
    h = token(client)
    did = make_dish(client, h, "Nowhere dish")
    r = client.post(f"/api/admin/dishes/{did}/image", headers=h, files={"file": ("a.png", PNG)})
    assert r.status_code == 500
    assert "Failed to save to Cloudinary" in r.json()["detail"] and "Permission denied" in r.json()["detail"]
    client.delete(f"/api/admin/dishes/{did}", headers=h)


@pytest.mark.parametrize("exc, expected", [
    (RuntimeError("Must supply cloud_name"), "CLOUDINARY_CLOUD_NAME"),
    (RuntimeError("Invalid api_key 123"), "CLOUDINARY_API_KEY"),
    (RuntimeError("Invalid Signature xyz"), "CLOUDINARY_API_SECRET"),
    (ConnectionError("Max retries exceeded"), "network"),
    (TimeoutError("timed out"), "timed out"),
    (RuntimeError("Rate Limit Exceeded"), "rate limit"),
    (ImportError("No module named cloudinary"), "not installed"),
    (ValueError("something odd"), "ValueError: something odd"),
])
def test_cloudinary_errors_are_explained(exc, expected):
    assert expected.lower() in media.explain_cloudinary_error(exc).lower()


def test_foreign_cloudinary_urls_are_never_deleted(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "cloudinary_cloud_name", "democloud")
    monkeypatch.setattr(s, "cloudinary_folder", "rasoi/dishes")
    assert media._cloudinary_public_id("https://res.cloudinary.com/othercloud/image/upload/v1/rasoi/dishes/a.png") is None
    assert media._cloudinary_public_id("https://res.cloudinary.com/democloud/image/upload/v1/other-folder/a.png") is None
    assert media._cloudinary_public_id("https://res.cloudinary.com/democloud/image/upload/v1/rasoi/dishes/a.png") == "rasoi/dishes/a"


# ---------------- dishes ----------------
def test_dish_admin_crud(client):
    h = token(client)
    r = client.post("/api/admin/dishes", headers=h, json={"name": "Paneer Tikka", "price": 220, "emoji": "🧀"})
    assert r.status_code == 201
    did = r.json()["id"]
    r = client.patch(f"/api/admin/dishes/{did}", headers=h, json={"is_available": False, "price": 240})
    assert r.json()["is_available"] is False and r.json()["price"] == 240
    assert client.patch("/api/admin/dishes/9999", headers=h, json={"price": 1}).status_code == 404
    assert client.delete(f"/api/admin/dishes/{did}", headers=h).status_code == 204


# ---------------- orders ----------------
def test_admin_updates_order(client):
    h = token(client)
    oid, _ = make_order()
    r = client.patch(f"/api/admin/orders/{oid}", headers=h,
                     json={"status": "Out for delivery", "rider_name": "Ravi", "rider_phone": "9830011111", "eta": "20 min"})
    assert r.status_code == 200 and r.json()["rider_name"] == "Ravi" and r.json()["delivered_at"] is None
    assert client.patch(f"/api/admin/orders/{oid}", headers=h, json={"status": "bogus"}).status_code == 422
    d = client.patch(f"/api/admin/orders/{oid}", headers=h, json={"status": "Delivered"}).json()
    assert d["delivered_at"] is not None                                      # starts the 48 h countdown
    assert client.patch(f"/api/admin/orders/{oid}", headers=h, json={"status": "Preparing"}).json()["delivered_at"] is None
    r = client.patch(f"/api/admin/orders/{oid}", headers=h, json={"rider_name": "", "rider_phone": ""})
    assert r.status_code == 200 and r.json()["rider_phone"] == ""
    assert r.json()["created_at"].endswith("Z") or "+00:00" in r.json()["created_at"]


def test_order_search_filter_and_delete(client):
    h = token(client)
    oid, code = make_order(name="Zubin Searchable", phone="9111122222")
    r = client.get("/api/admin/orders", headers=h, params={"q": "searchable"})
    assert [x["id"] for x in r.json()] == [oid] and r.headers["X-Total-Count"] == "1"
    assert client.get("/api/admin/orders", headers=h, params={"q": "9111122222"}).json()[0]["id"] == oid
    assert client.get("/api/admin/orders", headers=h, params={"q": code.lower()}).json()[0]["id"] == oid
    assert client.get("/api/admin/orders", headers=h, params={"status": "Delivered", "q": "searchable"}).json() == []
    assert client.delete(f"/api/admin/orders/{oid}", headers=h).status_code == 204
    assert client.get(f"/api/admin/orders/{oid}", headers=h).status_code == 404


def test_stats(client):
    h = token(client)
    assert client.get("/api/admin/stats").status_code == 401
    before = client.get("/api/admin/stats", headers=h).json()
    oid, _ = make_order(total=180)
    after = client.get("/api/admin/stats", headers=h).json()
    assert after["today_orders"] == before["today_orders"] + 1
    assert after["today_revenue"] == before["today_revenue"] + 180
    assert len(after["last7"]) == 7 and after["last7"][-1]["orders"] == after["today_orders"]
    assert after["pending_orders"] == before["pending_orders"] + 1
    client.patch(f"/api/admin/orders/{oid}", headers=h, json={"status": "Cancelled"})
    cancelled = client.get("/api/admin/stats", headers=h).json()
    assert cancelled["today_revenue"] == before["today_revenue"]            # cancelled orders earn nothing
    assert cancelled["by_status"]["Cancelled"] >= 1 and cancelled["top_dishes"]


# ---------------- website content ----------------
def test_settings_edit_validation_and_reset(client):
    h = token(client)
    assert client.get("/api/admin/settings").status_code == 401
    cur = client.get("/api/admin/settings", headers=h).json()
    assert set(cur) == {"brand", "contact", "hero", "benefits", "banner", "orderModes", "paymentMethods"}
    brand = {**cur["brand"], "tagline": "Fresh from our kitchen"}
    assert client.put("/api/admin/settings/brand", headers=h, json=brand).status_code == 200
    assert client.get("/api/admin/settings", headers=h).json()["brand"]["tagline"] == "Fresh from our kitchen"
    assert client.put("/api/admin/settings/contact", headers=h, json={**cur["contact"], "whatsappNumber": "abc"}).status_code == 422
    assert client.put("/api/admin/settings/hero", headers=h, json={**cur["hero"], "titleLines": []}).status_code == 422
    assert client.put("/api/admin/settings/navigation", headers=h, json=[]).status_code == 404
    assert client.put("/api/admin/settings/benefits", headers=h, json=["Only one"]).json() == ["Only one"]
    assert client.delete("/api/admin/settings/brand", headers=h).status_code == 204
    assert client.get("/api/admin/settings", headers=h).json()["brand"]["tagline"].startswith("Cloud Kitchen")
