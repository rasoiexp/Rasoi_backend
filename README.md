# Rasoi Express – Admin API

Admin-only backend (`/api/admin/*`): login, dashboard stats, dishes + photos, orders, website content.
The customer-facing API (menu, placing/tracking orders, notifications, cleanup job) lives in its own folder.

    admin/
      app/
        main.py            app + startup checks, serves /media (local photo fallback)
        config.py db.py models.py security.py content.py content.json
        media.py           photo storage: Cloudinary first, local fallback, failure reasons
        schemas.py         admin request/response models
        routers/admin.py   all /api/admin routes
      tests/test_admin.py

Run: `pip install -r requirements.txt && cp .env.example .env && fastapi dev app/main.py`
Test: `PYTHONPATH=. pytest tests`

## Dish photos

`POST /api/admin/dishes/{id}/image` tries Cloudinary, then the local `UPLOAD_DIR/dishes` folder.
The response always says where the photo went:

    {"id": 3, "image": "/media/dishes/ab12.png",
     "storage": "local", "cloud_failed": true,
     "warning": "Failed to save to Cloudinary: wrong or missing CLOUDINARY_API_SECRET ... Saved to the local uploads folder instead."}

`storage` is `"cloudinary"` with `cloud_failed: false` and `warning: null` when Cloudinary worked.
The same reason is written to the server log. If the local folder fails too, the API returns 500 with both reasons.
