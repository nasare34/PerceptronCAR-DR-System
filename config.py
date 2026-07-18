import os
from datetime import timedelta

basedir = os.path.abspath(os.path.dirname(__file__))

# Load .env from the project root explicitly, so every entry point
# (run.py, scripts/, gunicorn) sees the same configuration.
try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(basedir, ".env"))
except ImportError:
    pass


def _database_url():
    """Return the DB URL with relative SQLite paths pinned to the project root.

    Flask-SQLAlchemy resolves relative sqlite paths against the *instance/*
    folder, which can silently split data across two files depending on how
    the app was started. Normalizing here guarantees one database for all
    entry points.
    """
    url = os.environ.get(
        "DATABASE_URL", "sqlite:///" + os.path.join(basedir, "perceptroncare.db")
    )
    prefix = "sqlite:///"
    if url.startswith(prefix) and not os.path.isabs(url[len(prefix):]):
        url = prefix + os.path.join(basedir, url[len(prefix):])
    return url


class Config:
    # --- Core secrets -----------------------------------------------------
    SECRET_KEY = os.environ.get("SECRET_KEY", "change-me-in-production")

    # --- Database ---------------------------------------------------------
    SQLALCHEMY_DATABASE_URI = _database_url()
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    # --- Uploads ----------------------------------------------------------
    UPLOAD_FOLDER = os.environ.get(
        "UPLOAD_FOLDER", os.path.join(basedir, "uploads")
    )
    MAX_CONTENT_LENGTH = 16 * 1024 * 1024          # 16 MB per request
    ALLOWED_IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "tif", "tiff", "bmp"}

    # --- Session / cookie security -----------------------------------------
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = os.environ.get("SESSION_COOKIE_SECURE", "0") == "1"
    PERMANENT_SESSION_LIFETIME = timedelta(minutes=45)
    REMEMBER_COOKIE_HTTPONLY = True
    REMEMBER_COOKIE_DURATION = timedelta(days=1)
    WTF_CSRF_TIME_LIMIT = None                      # CSRF token valid for session

    # --- Account protection -------------------------------------------------
    MAX_FAILED_LOGINS = 5
    LOCKOUT_MINUTES = 15

    # --- Model serving ------------------------------------------------------
    # "local"  -> Flask loads retina_weights.hdf5 in-process
    # "remote" -> Flask calls the FastAPI inference microservice
    MODEL_MODE = os.environ.get("MODEL_MODE", "local")
    MODEL_PATH = os.environ.get(
        "MODEL_PATH", os.path.join(basedir, "retina_weights.hdf5")
    )
    INFERENCE_URL = os.environ.get("INFERENCE_URL", "http://127.0.0.1:8001")

    # --- Rate limiting ------------------------------------------------------
    RATELIMIT_STORAGE_URI = os.environ.get("RATELIMIT_STORAGE_URI", "memory://")
