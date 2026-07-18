"""Security utilities: role gates, secure headers, safe file handling."""
import os
import uuid
from functools import wraps

from flask import abort, current_app, request
from flask_login import current_user
from PIL import Image
from werkzeug.utils import secure_filename


def role_required(*roles):
    """Allow access only to authenticated, approved users with one of `roles`."""
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not current_user.is_authenticated:
                abort(401)
            if not current_user.is_approved or not current_user.is_active_account:
                abort(403)
            if current_user.role not in roles:
                abort(403)
            return fn(*args, **kwargs)
        return wrapper
    return decorator


def apply_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; "
        "img-src 'self' data: blob:; "
        "media-src 'self' blob:; "
        "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://fonts.googleapis.com; "
        "font-src https://fonts.gstatic.com; "
        "script-src 'self' https://cdn.jsdelivr.net; "
        "frame-ancestors 'none'",
    )
    if current_app.config.get("SESSION_COOKIE_SECURE"):
        response.headers.setdefault(
            "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
        )
    return response


def allowed_image(filename):
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    return ext in current_app.config["ALLOWED_IMAGE_EXTENSIONS"]


def save_retina_image(file_storage, subfolder="screenings"):
    """Validate that the upload really is an image, then store it with a
    random name (never trust the client's filename)."""
    if not file_storage or not file_storage.filename:
        return None
    if not allowed_image(file_storage.filename):
        raise ValueError("Unsupported file type. Upload a JPG, PNG or TIFF image.")

    # Verify the payload is a decodable image, not a renamed script.
    try:
        file_storage.stream.seek(0)
        Image.open(file_storage.stream).verify()
        file_storage.stream.seek(0)
    except Exception:
        raise ValueError("The file could not be read as an image.")

    ext = secure_filename(file_storage.filename).rsplit(".", 1)[-1].lower()
    new_name = f"{uuid.uuid4().hex}.{ext}"
    folder = os.path.join(current_app.config["UPLOAD_FOLDER"], subfolder)
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, new_name)
    file_storage.save(path)
    return os.path.join(subfolder, new_name)


def client_ip():
    return request.headers.get("X-Forwarded-For", request.remote_addr or "")
