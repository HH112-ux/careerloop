import os
import secrets
from pathlib import Path

from cryptography.fernet import Fernet
from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")
PRIVATE_DIR = BASE_DIR / ".private"
PRIVATE_DIR.mkdir(mode=0o700, exist_ok=True)


def local_secret(name, generate):
    if value := os.getenv(name):
        return value
    path = PRIVATE_DIR / name
    if not path.exists():
        with path.open("x") as file:
            path.chmod(0o600)
            file.write(generate())
    return path.read_text().strip()


SECRET_KEY = local_secret("DJANGO_SECRET_KEY", lambda: secrets.token_urlsafe(64))
MODEL_ENCRYPTION_KEY = local_secret("MODEL_ENCRYPTION_KEY", lambda: Fernet.generate_key().decode())
DEBUG = False
ALLOWED_HOSTS = [
    host.strip()
    for host in os.getenv("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,[::1]").split(",")
    if host.strip()
]
CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in os.getenv("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",")
    if origin.strip()
]
if os.getenv("DJANGO_SECURE_PROXY_SSL", "").lower() in ("1", "true", "yes"):
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
if os.getenv("DJANGO_SECURE_COOKIES", "").lower() in ("1", "true", "yes"):
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
INSTALLED_APPS = [
    "retention", "facts",
    "matching",
    "rewriting",
    "django.contrib.auth", "django.contrib.contenttypes", "django.contrib.sessions",
    "django.contrib.messages", "django.contrib.staticfiles", "workspace", "product",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.auth.middleware.LoginRequiredMiddleware",
    "retention.middleware.guard",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
RETENTION_ARCHIVE_DIR = PRIVATE_DIR / "isolated-archive"
CSRF_FAILURE_VIEW = "retention.views.csrf_failure"
ROOT_URLCONF = "config.urls"
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [BASE_DIR / "templates"],
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
        "product.context_processors.shell",
    ]},
}]
WSGI_APPLICATION = "config.wsgi.application"
DATABASES = {}
match os.getenv("DB_ENGINE", "postgresql"):
    case "postgresql":
        DATABASES["default"] = {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.getenv("DB_NAME", "careerloop"),
            **{k: os.getenv("DB_" + k, "") for k in ("USER", "PASSWORD", "HOST", "PORT")},
        }
    case "sqlite":
        DATABASES["default"] = {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": PRIVATE_DIR / "db.sqlite3",
        }
    case _:
        raise ImproperlyConfigured("DB_ENGINE 应为 postgresql 或 sqlite")

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation." + validator}
    for validator in ("UserAttributeSimilarityValidator", "MinimumLengthValidator",
                      "CommonPasswordValidator", "NumericPasswordValidator")
]
LANGUAGE_CODE = "zh-hans"
TIME_ZONE = "Asia/Shanghai"
USE_TZ = True
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "dashboard"
LOGOUT_REDIRECT_URL = "login"
STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
FILE_UPLOAD_PERMISSIONS = 0o600
FILE_UPLOAD_DIRECTORY_PERMISSIONS = 0o700
DATA_UPLOAD_MAX_MEMORY_SIZE = 32 * 1024 * 1024
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"discard": {"class": "logging.NullHandler"}},
    "loggers": {
        name: {"handlers": ["discard"], "propagate": False}
        for name in ("pdfminer", "pypdf", "django.db.backends")
    },
}
