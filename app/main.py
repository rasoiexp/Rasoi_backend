import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from .database.config import get_settings
from .database.db import engine, ensure_schema
from .storage.media import uploads_dir
from .routers import admin

log = logging.getLogger("rasoi.admin")
_s = get_settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    if _s.environment == "production":
        if any("change-me" in v for v in (_s.admin_password, _s.jwt_secret)):
            raise RuntimeError("Set strong ADMIN_PASSWORD and JWT_SECRET before running in production")
    if not _s.cloudinary_enabled:
        log.warning("Cloudinary is not configured: dish photos will be saved to the local uploads folder")
    if _s.cloudinary_folder.strip("/").lower().startswith("home/"):
        log.warning('CLOUDINARY_FOLDER=%r starts with "Home/". "Home" is only the Media Library root label, '
                    'not a real folder - use e.g. "rasoi/dishes".', _s.cloudinary_folder)
    ensure_schema()  # creates missing tables / columns
    yield


app = FastAPI(title="Rasoi Express - Admin API", version="1.3.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"] if "*" in _s.cors_list else _s.cors_list,
    allow_origin_regex=_s.cors_origin_regex,
    allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
    expose_headers=["X-Total-Count"],
)

app.include_router(admin.router)


@app.get("/health", tags=["ops"])
def health():
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    return {"status": "ok"}


# photos that fell back to local disk are served from the uploads folder
app.mount("/media", StaticFiles(directory=uploads_dir()), name="media")

# the built admin panel UI is served at /admin when it has been built (the API itself lives at /api/admin)
_admin_dist = Path(_s.admin_dist_dir)
if (_admin_dist / "index.html").is_file():
    app.mount("/admin", StaticFiles(directory=_admin_dist, html=True), name="admin-ui")
