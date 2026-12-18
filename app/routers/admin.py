from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Body, Depends, File, HTTPException, Query, Response, UploadFile
from pydantic import ValidationError
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..database.config import get_settings
from ..storage.content import EDITABLE_KEYS, get_content
from ..database.db import get_db
from ..storage.media import delete_uploaded, detect_image_ext, save_dish_image
from ..database.models import Dish, Order, OrderItem, OrderStatus, SiteSetting, utcnow
from ..database.schemas import (SETTING_SCHEMAS, DishAdminOut, DishImageOut, DishIn, DishPatch, LoginIn, OrderAdminPatch,
                       OrderOut, StatsOut, TokenOut)
from ..auth.security import RateLimiter, check_admin_password, create_token, require_admin

router = APIRouter(prefix="/api/admin", tags=["admin"])
_login_limit = RateLimiter(max_calls=5, per_seconds=60)
_admin = [Depends(require_admin)]


@router.post("/login", response_model=TokenOut, dependencies=[Depends(_login_limit)])
def login(body: LoginIn):
    if not check_admin_password(body.password):
        raise HTTPException(401, "Wrong password")
    return TokenOut(access_token=create_token())


# ---------- dashboard ----------
def _utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)  # SQLite returns naive datetimes


@router.get("/stats", response_model=StatsOut, dependencies=_admin)
def stats(db: Session = Depends(get_db)):
    offset = timedelta(minutes=get_settings().tz_offset_minutes)
    now_local = datetime.now(timezone.utc) + offset
    today_start = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    week_start = today_start - timedelta(days=6)
    cancelled = OrderStatus.CANCELLED.value

    by_status = {s: n for s, n in db.execute(select(Order.status, func.count()).group_by(Order.status))}
    total_orders = sum(by_status.values())
    total_revenue = db.scalar(select(func.coalesce(func.sum(Order.total), 0)).where(Order.status != cancelled)) or 0
    pending = sum(n for s, n in by_status.items() if s not in (OrderStatus.DELIVERED.value, cancelled))

    # per-day numbers for the last 7 days (computed in Python so it works on SQLite and PostgreSQL alike)
    recent = db.execute(
        select(Order.created_at, Order.total, Order.status).where(Order.created_at >= week_start - offset - timedelta(days=1))
    ).all()
    days = {(week_start + timedelta(days=i)).strftime("%Y-%m-%d"): [0, 0] for i in range(7)}
    for created, total, status in recent:
        day = (_utc(created) + offset).strftime("%Y-%m-%d")
        if day in days and status != cancelled:
            days[day][0] += 1
            days[day][1] += total
    today_key = today_start.strftime("%Y-%m-%d")

    top = db.execute(
        select(OrderItem.name, func.sum(OrderItem.qty).label("q"))
        .join(Order, Order.id == OrderItem.order_id).where(Order.status != cancelled)
        .group_by(OrderItem.name).order_by(func.sum(OrderItem.qty).desc()).limit(5)
    ).all()
    return StatsOut(
        today_orders=days[today_key][0], today_revenue=days[today_key][1],
        total_orders=total_orders, total_revenue=total_revenue, pending_orders=pending,
        by_status=by_status,
        last7=[{"date": d, "orders": v[0], "revenue": v[1]} for d, v in days.items()],
        top_dishes=[{"name": n, "qty": int(q)} for n, q in top],
    )


# ---------- dishes ----------
@router.get("/dishes", response_model=list[DishAdminOut], dependencies=_admin)
def list_dishes(db: Session = Depends(get_db)):
    return db.scalars(select(Dish).order_by(Dish.sort_order, Dish.id)).all()


@router.post("/dishes", response_model=DishAdminOut, status_code=201, dependencies=_admin)
def create_dish(body: DishIn, db: Session = Depends(get_db)):
    dish = Dish(**body.model_dump())
    db.add(dish)
    db.commit()
    return dish


@router.patch("/dishes/{dish_id}", response_model=DishAdminOut, dependencies=_admin)
def update_dish(dish_id: int, body: DishPatch, db: Session = Depends(get_db)):
    dish = db.get(Dish, dish_id)
    if dish is None:
        raise HTTPException(404, "Dish not found")
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(dish, k, v)
    db.commit()
    return dish


@router.post("/dishes/{dish_id}/image", response_model=DishImageOut, dependencies=_admin)
def upload_dish_image(dish_id: int, file: UploadFile = File(...), db: Session = Depends(get_db)):
    """Save the photo to Cloudinary; if that fails (or is not configured) save it to the local
    uploads folder instead. The response says where it went and, on fallback, why Cloudinary failed:
    {"storage": "local", "cloud_failed": true, "warning": "Failed to save to Cloudinary: ..."}"""
    dish = db.get(Dish, dish_id)
    if dish is None:
        raise HTTPException(404, "Dish not found")
    limit = get_settings().max_upload_mb * 1024 * 1024
    data = file.file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(413, f"Image is larger than {get_settings().max_upload_mb} MB")
    ext = detect_image_ext(data)
    if ext is None:
        raise HTTPException(415, "Only JPG, PNG or WebP images are allowed")
    old = dish.image
    saved = save_dish_image(data, ext)
    dish.image = saved.value
    db.commit()
    delete_uploaded(old)
    out = DishImageOut.model_validate(dish)
    out.storage = saved.storage
    out.cloud_failed = saved.warning is not None
    out.warning = saved.warning
    return out


@router.delete("/dishes/{dish_id}", status_code=204, dependencies=_admin)
def delete_dish(dish_id: int, db: Session = Depends(get_db)):
    dish = db.get(Dish, dish_id)
    if dish is None:
        raise HTTPException(404, "Dish not found")
    image = dish.image
    db.delete(dish)  # past orders keep their name/price snapshot
    db.commit()
    delete_uploaded(image)


# ---------- orders ----------
@router.get("/orders", response_model=list[OrderOut], dependencies=_admin)
def list_orders(
    response: Response,
    status: str | None = None,
    q: str | None = Query(None, max_length=60, description="search code, customer name or phone"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):
    query = select(Order)
    if status:
        query = query.where(Order.status == status)
    if q and q.strip():
        like = f"%{q.strip()}%"
        query = query.where(or_(Order.code.ilike(like), Order.customer_name.ilike(like), Order.phone.like(like)))
    response.headers["X-Total-Count"] = str(db.scalar(select(func.count()).select_from(query.subquery())))
    query = query.order_by(Order.created_at.desc(), Order.id.desc())
    return db.scalars(query.limit(limit).offset(offset)).all()


@router.get("/orders/{order_id}", response_model=OrderOut, dependencies=_admin)
def get_order(order_id: int, db: Session = Depends(get_db)):
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(404, "Order not found")
    return order


@router.patch("/orders/{order_id}", response_model=OrderOut, dependencies=_admin)
def update_order(order_id: int, body: OrderAdminPatch, db: Session = Depends(get_db)):
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(404, "Order not found")
    data = body.model_dump(exclude_unset=True)
    if "status" in data and data["status"] not in {s.value for s in OrderStatus}:
        raise HTTPException(422, "Invalid status")
    if "status" in data:
        if data["status"] == OrderStatus.DELIVERED.value:
            if order.status != OrderStatus.DELIVERED.value or order.delivered_at is None:
                order.delivered_at = utcnow()  # starts the 48 h countdown
        else:
            order.delivered_at = None
    for k, v in data.items():
        setattr(order, k, v)
    db.commit()
    return order


@router.delete("/orders/{order_id}", status_code=204, dependencies=_admin)
def delete_order(order_id: int, db: Session = Depends(get_db)):
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(404, "Order not found")
    db.delete(order)
    db.commit()


# ---------- website content ----------
@router.get("/settings", dependencies=_admin)
def get_settings_all(db: Session = Depends(get_db)):
    content = get_content(db)
    return {k: content[k] for k in EDITABLE_KEYS}


@router.put("/settings/{key}", dependencies=_admin)
def put_setting(key: str, value: Any = Body(...), db: Session = Depends(get_db)):
    if key not in EDITABLE_KEYS:
        raise HTTPException(404, "Unknown setting")
    try:
        clean = SETTING_SCHEMAS[key].validate_python(value)
    except ValidationError as e:
        raise HTTPException(422, e.errors(include_url=False, include_context=False))
    if hasattr(clean, "model_dump"):
        clean = clean.model_dump()
    row = db.get(SiteSetting, key)
    if row is None:
        db.add(SiteSetting(key=key, value=clean))
    else:
        row.value = clean
    db.commit()
    return clean


@router.delete("/settings/{key}", status_code=204, dependencies=_admin)
def reset_setting(key: str, db: Session = Depends(get_db)):
    """Remove the saved override so the built-in default text is used again."""
    row = db.get(SiteSetting, key)
    if row is not None:
        db.delete(row)
        db.commit()
