from datetime import datetime, timezone
from typing import Annotated, Optional

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator

from ..storage.media import image_url

PHONE_RE = r"^[0-9+\-\s]{8,15}$"


# ---------- dishes ----------
class DishOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    price: int
    description: str
    emoji: str
    image: str

    @field_validator("image")
    @classmethod
    def _image_path(cls, v: str) -> str:
        return image_url(v)


class DishAdminOut(DishOut):
    is_available: bool
    is_featured: bool
    sort_order: int


class DishImageOut(DishAdminOut):
    """Response of POST /dishes/{id}/image: the dish plus where the photo ended up."""
    storage: str = "cloudinary"        # "cloudinary" | "local"
    cloud_failed: bool = False         # True when the photo is on local disk because Cloudinary failed/was off
    warning: Optional[str] = None      # human-readable reason, show it to the admin


class DishIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    price: int = Field(ge=0, le=100000)
    description: str = Field(default="", max_length=200)
    emoji: str = Field(default="", max_length=16)
    image: str = Field(default="", max_length=300)
    is_available: bool = True
    is_featured: bool = False
    sort_order: int = 0


class DishPatch(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    price: Optional[int] = Field(default=None, ge=0, le=100000)
    description: Optional[str] = Field(default=None, max_length=200)
    emoji: Optional[str] = Field(default=None, max_length=16)
    image: Optional[str] = Field(default=None, max_length=300)
    is_available: Optional[bool] = None
    is_featured: Optional[bool] = None
    sort_order: Optional[int] = None


# ---------- orders (admin view) ----------
class OrderItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    name: str
    price_at_order: int
    qty: int


class OrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    code: str
    customer_name: str
    phone: str
    mode: str
    address: str
    payment_method: str
    payment_status: str
    status: str
    total: int
    delivery_contact: str
    rider_name: str
    rider_phone: str
    eta: str
    created_at: datetime
    delivered_at: Optional[datetime] = None
    items: list[OrderItemOut]

    @field_validator("created_at", "delivered_at")
    @classmethod
    def _utc(cls, v: Optional[datetime]) -> Optional[datetime]:
        if v is None:
            return v
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)  # SQLite stores naive datetimes


class OrderAdminPatch(BaseModel):
    status: Optional[str] = None
    payment_status: Optional[str] = Field(default=None, pattern="^(pending|paid|refunded)$")
    rider_name: Optional[str] = Field(default=None, max_length=100)
    rider_phone: Optional[str] = Field(default=None, pattern=r"^([0-9+\-\s]{8,15})?$")  # empty clears it
    eta: Optional[str] = Field(default=None, max_length=60)


# ---------- auth ----------
class LoginIn(BaseModel):
    password: str


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"


# ---------- editable website content ----------
Line = Annotated[str, Field(min_length=1, max_length=80)]


class BrandSetting(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    tagline: str = Field(default="", max_length=120)
    logoMark: str = Field(default="", max_length=8)
    themeLabel: str = Field(default="", max_length=60)


class ContactSetting(BaseModel):
    primary: str = Field(pattern=PHONE_RE)
    alternate: str = Field(default="", pattern=r"^([0-9+\-\s]{8,15})?$")
    whatsappNumber: str = Field(pattern=r"^[0-9]{10,15}$")  # country code + number, digits only


class HeroSetting(BaseModel):
    eyebrow: str = Field(default="", max_length=60)
    titleLines: list[Line] = Field(min_length=1, max_length=3)
    subtitle: str = Field(default="", max_length=160)
    emoji: str = Field(default="", max_length=8)


SETTING_SCHEMAS: dict[str, TypeAdapter] = {
    "brand": TypeAdapter(BrandSetting),
    "contact": TypeAdapter(ContactSetting),
    "hero": TypeAdapter(HeroSetting),
    "benefits": TypeAdapter(Annotated[list[Line], Field(max_length=8)]),
    "banner": TypeAdapter(Annotated[str, Field(max_length=160)]),
    "orderModes": TypeAdapter(Annotated[list[Line], Field(min_length=1, max_length=4)]),
    "paymentMethods": TypeAdapter(Annotated[list[Line], Field(min_length=1, max_length=5)]),
}


# ---------- dashboard ----------
class DayStat(BaseModel):
    date: str
    orders: int
    revenue: int


class TopDish(BaseModel):
    name: str
    qty: int


class StatsOut(BaseModel):
    today_orders: int
    today_revenue: int
    total_orders: int
    total_revenue: int
    pending_orders: int
    by_status: dict[str, int]
    last7: list[DayStat]
    top_dishes: list[TopDish]
