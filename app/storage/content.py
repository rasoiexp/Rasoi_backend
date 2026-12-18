import json
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..database.models import SiteSetting

_BASE = Path(__file__).parent

# Keys the admin panel may edit. (navigation / deliveryStatuses stay fixed because the app logic depends on them.)
EDITABLE_KEYS = ("brand", "contact", "hero", "benefits", "banner", "orderModes", "paymentMethods")


def load_defaults() -> dict:
    return json.loads((_BASE / "content.json").read_text(encoding="utf8"))


def get_content(db: Session) -> dict:
    """Defaults from content.json, overridden by whatever the admin saved in the database."""
    data = load_defaults()
    for row in db.scalars(select(SiteSetting)):
        if row.key in EDITABLE_KEYS:
            data[row.key] = row.value
    return data
