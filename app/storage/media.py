"""Dish image storage.

Order of attempts for every upload:
  1. Cloudinary, when CLOUDINARY_* is configured.
  2. If Cloudinary is not configured, or the upload fails, the local uploads folder
     (served at /media). The caller is told which one was used and, when Cloudinary
     failed, WHY - so the admin panel can show it.
"""
import io
import logging
import re
import uuid
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException

from ..database.config import get_settings

log = logging.getLogger("rasoi.media")
_CLD_URL = re.compile(r"^https://res\.cloudinary\.com/([^/]+)/image/upload/(?:[^/]+/)*?(?:v\d+/)?(.+)\.[A-Za-z0-9]+$")
CLOUDINARY_TIMEOUT_SECONDS = 20


@dataclass
class SavedImage:
    value: str                  # what goes into dishes.image
    storage: str                # "cloudinary" | "local"
    warning: str | None = None  # set when the photo is NOT on Cloudinary, with the reason


def uploads_dir() -> Path:
    p = Path(get_settings().upload_dir).resolve()
    p.mkdir(parents=True, exist_ok=True)
    return p


def image_url(value: str) -> str:
    """DB value -> URL the browser can load. Cloudinary URLs pass through unchanged;
    local upload values become /media/dishes/... URLs."""
    if not value or value.startswith(("/", "http://", "https://")):
        return value
    return "/media/" + value


def detect_image_ext(data: bytes) -> str | None:
    """Trust the file's bytes, not the filename or the client's content-type."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


# ---------- Cloudinary ----------
def _cloudinary():
    import cloudinary
    import cloudinary.uploader

    s = get_settings()
    cloudinary.config(
        cloud_name=s.cloudinary_cloud_name, api_key=s.cloudinary_api_key,
        api_secret=s.cloudinary_api_secret, secure=True,
    )
    return cloudinary.uploader


def _cloudinary_public_id(url: str) -> str | None:
    """Public id of an image WE uploaded (our cloud + our folder); None for anything else."""
    s = get_settings()
    m = _CLD_URL.match(url or "")
    if not m or m.group(1) != s.cloudinary_cloud_name:
        return None
    pid = m.group(2)
    return pid if pid.startswith(s.cloudinary_folder.strip("/") + "/") else None


def explain_cloudinary_error(exc: BaseException) -> str:
    """Turn a Cloudinary / network exception into a short, readable reason.
    Never includes the API secret (it is not part of any message we pass through)."""
    raw = str(exc).strip() or type(exc).__name__
    low = raw.lower()
    name = type(exc).__name__

    if isinstance(exc, ImportError):
        return "the 'cloudinary' Python package is not installed (pip install cloudinary)"
    if "must supply cloud_name" in low or "invalid cloud_name" in low or "unknown cloud" in low:
        return f"wrong or missing CLOUDINARY_CLOUD_NAME ({raw})"
    if "must supply api_key" in low or "invalid api_key" in low or "unknown api key" in low:
        return f"wrong or missing CLOUDINARY_API_KEY ({raw})"
    if "must supply api_secret" in low or "invalid signature" in low:
        return f"wrong or missing CLOUDINARY_API_SECRET - Cloudinary rejected the signature ({raw[:120]})"
    if "disabled" in low or "blocked" in low or "not allowed" in low:
        return f"Cloudinary account or API key is disabled/blocked ({raw})"
    if "rate limit" in low or "too many requests" in low:
        return f"Cloudinary rate limit / quota reached ({raw})"
    if "file size too large" in low or "too large" in low:
        return f"Cloudinary says the file is too large ({raw})"
    if "timed out" in low or "timeout" in low or name in {"Timeout", "ReadTimeout", "ConnectTimeout", "TimeoutError"}:
        return f"timed out after {CLOUDINARY_TIMEOUT_SECONDS}s while talking to Cloudinary (slow or blocked network)"
    if (name in {"ConnectionError", "NewConnectionError", "MaxRetryError", "ProxyError", "SSLError", "gaierror"}
            or any(k in low for k in ("maxretryerror", "connectionpool", "name or service not known",
                                      "temporary failure in name resolution", "connection", "ssl"))):
        inner = re.search(r"Unexpected error - (\w+)\(", raw)  # cloudinary wraps the real error in its own Error
        kind = inner.group(1) if inner else name
        return f"could not reach api.cloudinary.com - network, DNS, firewall or proxy problem ({kind})"
    return f"{name}: {raw[:200]}"


def _save_local(data: bytes, ext: str) -> str:
    folder = uploads_dir() / "dishes"
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{uuid.uuid4().hex}.{ext}"
    (folder / name).write_bytes(data)
    return f"dishes/{name}"


def save_dish_image(data: bytes, ext: str) -> SavedImage:
    """Store the photo: Cloudinary first, local uploads folder as the fallback."""
    s = get_settings()
    warning: str | None = None

    if s.cloudinary_enabled:
        try:
            res = _cloudinary().upload(
                io.BytesIO(data), folder=s.cloudinary_folder, resource_type="image",
                public_id=uuid.uuid4().hex, overwrite=False, timeout=CLOUDINARY_TIMEOUT_SECONDS,
            )
            return SavedImage(value=res["secure_url"], storage="cloudinary")
        except Exception as exc:  # noqa: BLE001 - any failure means "use the fallback"
            reason = explain_cloudinary_error(exc)
            warning = f"Failed to save to Cloudinary: {reason}. Saved to the local uploads folder instead."
            log.error("Cloudinary upload failed, using local uploads folder: %s", reason, exc_info=exc)
    else:
        warning = ("Cloudinary is not configured (CLOUDINARY_CLOUD_NAME / API_KEY / API_SECRET missing). "
                   "Saved to the local uploads folder instead.")
        log.warning(warning)

    try:
        return SavedImage(value=_save_local(data, ext), storage="local", warning=warning)
    except OSError as exc:
        log.exception("Local upload fallback failed too")
        raise HTTPException(
            500,
            f"Could not save the image. {warning or ''} Local uploads folder also failed: {exc.strerror or exc}.".replace("  ", " "),
        )


def delete_uploaded(value: str) -> None:
    """Delete only photos uploaded through this panel (Cloudinary or local)."""
    if not value:
        return
    pid = _cloudinary_public_id(value)
    if pid:
        try:
            _cloudinary().destroy(pid, resource_type="image", invalidate=True, timeout=CLOUDINARY_TIMEOUT_SECONDS)
        except Exception:
            log.exception("Could not delete %s from Cloudinary", pid)  # an orphaned photo is not worth failing the request
        return
    if not value.startswith("dishes/"):
        return
    root = uploads_dir()
    target = (root / value).resolve()
    if root in target.parents and target.is_file():
        target.unlink()
