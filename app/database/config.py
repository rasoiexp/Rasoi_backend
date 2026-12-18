from functools import lru_cache
from pathlib import Path
import re

from pydantic_settings import BaseSettings, SettingsConfigDict

_ADMIN_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=_ADMIN_ROOT / ".env", extra="ignore")

    environment: str = "development"  # set to "production" to refuse weak default secrets
    database_url: str = "sqlite:///./rasoi.db"  # SQLite only
    admin_password: str = "change-me"
    jwt_secret: str = "dev-secret-change-me"
    jwt_expire_minutes: int = 720
    cors_origins: str = "http://localhost:5173,http://localhost:5174,http://localhost:4173"
    # Cloudinary stores dish photos. When it is not configured, or an upload to it fails,
    # the photo is saved to the local uploads folder below and the admin is told why.
    cloudinary_cloud_name: str = ""
    cloudinary_api_key: str = ""
    cloudinary_api_secret: str = ""
    cloudinary_folder: str = "rasoi/dishes"  # do NOT start this with "Home/" (that is only the Media Library root label)

    # local folder: fallback for uploads when Cloudinary is off or fails. The user-facing API must serve the same
    # folder at /media (same UPLOAD_DIR / shared volume) for these photos to show on the website.
    upload_dir: str = "./uploads"
    max_upload_mb: int = 3
    # built admin panel UI (its dist/ output) is served at /admin when this folder exists
    admin_dist_dir: str = str(_ADMIN_ROOT / "admin_dist")
    # used for "today" in the dashboard (India = +330 minutes)
    tz_offset_minutes: int = 330

    @property
    def cors_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def cors_origin_regex(self) -> str | None:
        patterns = [
            re.escape(origin.strip()).replace(r"\*", ".*")
            for origin in self.cors_origins.split(",")
            if "*" in origin and origin.strip() != "*"
        ]
        return "^(" + "|".join(patterns) + ")$" if patterns else None

    @property
    def cloudinary_enabled(self) -> bool:
        return bool(self.cloudinary_cloud_name and self.cloudinary_api_key and self.cloudinary_api_secret)


@lru_cache
def get_settings() -> Settings:
    return Settings()
