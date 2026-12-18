from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from sqlalchemy.pool import StaticPool

from .config import get_settings

_url = get_settings().database_url
if not _url.startswith("sqlite"):
    raise RuntimeError("Rasoi Express uses SQLite. Set DATABASE_URL=sqlite:///./rasoi.db")

_memory = ":memory:" in _url
_kwargs: dict = {"connect_args": {"check_same_thread": False, "timeout": 15}}
if _memory:
    _kwargs["poolclass"] = StaticPool

engine = create_engine(_url, **_kwargs)


@event.listens_for(engine, "connect")
def _sqlite_pragmas(dbapi_conn, _record):
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA foreign_keys=ON")  # makes ON DELETE CASCADE / SET NULL real
    if not _memory:
        cur.execute("PRAGMA journal_mode=WAL")  # readers do not block the writer
        cur.execute("PRAGMA synchronous=NORMAL")
    cur.close()


SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def ensure_schema() -> None:
    """Create missing tables and add columns introduced after the first release.
    (A small stand-in for migrations; move to Alembic before the next big schema change.)"""
    from . import models  # noqa: F401  (registers the tables)

    Base.metadata.create_all(engine)
    cols = {c["name"] for c in inspect(engine).get_columns("orders")}
    if "delivered_at" not in cols:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE orders ADD COLUMN delivered_at DATETIME"))
            conn.execute(text("UPDATE orders SET delivered_at = updated_at WHERE status = 'Delivered'"))
