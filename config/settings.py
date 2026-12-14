import os
from pathlib import Path
from urllib.parse import urlsplit

import dj_database_url
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

SECRET_KEY = os.getenv(
    "DJANGO_SIGNING_VALUE",
    os.getenv(
        "DJANGO_SIGNING_SECRET",
        os.getenv("SECRET_KEY", "local-development-key-not-for-production"),
    ),
)
DEBUG = os.getenv("DEBUG", "False").lower() in {"1", "true", "yes"}
VERCEL_DEPLOYMENT = bool(os.getenv("VERCEL")) or bool(os.getenv("VERCEL_ENV"))
VERCEL_PRODUCTION = os.getenv("VERCEL_ENV") == "production"
CODESPACES = os.getenv("CODESPACES", "").lower() == "true" and not VERCEL_DEPLOYMENT
ALLOWED_HOSTS = [
    host.strip()
    for host in os.getenv("ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
    if host.strip()
]
<<<<<<< HEAD
VERCEL_HOSTS = [
    os.getenv(variable, "").strip()
    for variable in (
        "VERCEL_URL",
        "VERCEL_BRANCH_URL",
        "VERCEL_PROJECT_PRODUCTION_URL",
    )
    if os.getenv(variable, "").strip()
]
=======
for variable in ("VERCEL_URL", "VERCEL_BRANCH_URL", "VERCEL_PROJECT_PRODUCTION_URL"):
    value = os.getenv(variable, "").strip()
    if value:
        parsed = urlsplit(value if "://" in value else f"//{value}")
        if parsed.hostname:
            ALLOWED_HOSTS.append(parsed.hostname)
ALLOWED_HOSTS = list(dict.fromkeys(ALLOWED_HOSTS))
>>>>>>> 561597d (error)
CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    if "://" in origin.strip()
    else f"https://{origin.strip()}"
    for origin in os.getenv("CSRF_TRUSTED_ORIGINS", "").split(",")
    if origin.strip()
]

if VERCEL_DEPLOYMENT:
    ALLOWED_HOSTS = list(dict.fromkeys([*ALLOWED_HOSTS, *VERCEL_HOSTS]))
    CSRF_TRUSTED_ORIGINS = list(
        dict.fromkeys(
            [
                *CSRF_TRUSTED_ORIGINS,
                *(f"https://{host}" for host in VERCEL_HOSTS),
            ]
        )
    )

if CODESPACES:
    ALLOWED_HOSTS = list(dict.fromkeys([*ALLOWED_HOSTS, ".app.github.dev", "localhost", "127.0.0.1"]))
    CSRF_TRUSTED_ORIGINS = list(
        dict.fromkeys(
            [
                *CSRF_TRUSTED_ORIGINS,
                "https://*.app.github.dev",
                "https://localhost:8000",
                "http://localhost:8000",
            ]
        )
    )

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
if DATABASE_URL:
    DATABASES = {
        "default": dj_database_url.parse(
            DATABASE_URL,
            conn_max_age=0,
            conn_health_checks=True,
        )
    }
elif DEBUG and not VERCEL_PRODUCTION:
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "db.sqlite3"}}
else:
    raise RuntimeError("DATABASE_URL is required when DEBUG=False.")

if VERCEL_PRODUCTION and DEBUG:
    raise RuntimeError("Set DEBUG=False in the Vercel production environment.")

if (not DEBUG or VERCEL_PRODUCTION) and SECRET_KEY == "local-development-key-not-for-production":
    raise RuntimeError("Set DJANGO_SIGNING_VALUE in the production environment.")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "market.apps.MarketConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "market.middleware.NoCacheAuthenticatedMiddleware",
    "market.middleware.PendingAccountAccessMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.template.context_processors.i18n",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "market.context_processors.notifications",
                "market.context_processors.seo_metadata",
            ],
        },
    },
]
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

AUTH_USER_MODEL = "market.User"
AUTHENTICATION_BACKENDS = ["market.auth.EmailBackend"]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 10}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "dashboard"
LOGOUT_REDIRECT_URL = "home"

LANGUAGE_CODE = "en"
LANGUAGES = [("en", "English"), ("hi", "हिन्दी"), ("gu", "ગુજરાતી")]
LOCALE_PATHS = [BASE_DIR / "locale"]
TIME_ZONE = "Asia/Kolkata"
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATICFILES_USE_MANIFEST = not DEBUG or VERCEL_DEPLOYMENT
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": (
            "django.contrib.staticfiles.storage.ManifestStaticFilesStorage"
            if STATICFILES_USE_MANIFEST
            else "django.contrib.staticfiles.storage.StaticFilesStorage"
        )
    },
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

EMAIL_HOST = os.getenv("EMAIL_HOST", "smtp.gmail.com")
EMAIL_PORT = int(os.getenv("EMAIL_PORT", "587"))
EMAIL_USE_TLS = os.getenv("EMAIL_USE_TLS", "True").lower() in {"1", "true", "yes"}
EMAIL_HOST_USER = os.getenv("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.getenv("EMAIL_HOST_PASSWORD", "")
EMAIL_BACKEND = (
    "django.core.mail.backends.console.EmailBackend"
    if not VERCEL_DEPLOYMENT
    and (DEBUG or CODESPACES)
    and not (EMAIL_HOST_USER and EMAIL_HOST_PASSWORD)
    else "django.core.mail.backends.smtp.EmailBackend"
)
DEFAULT_FROM_EMAIL = os.getenv("DEFAULT_FROM_EMAIL", EMAIL_HOST_USER or "InnovateFarmEasy360 <noreply@example.com>")

RAZORPAY_KEY_ID = os.getenv("RAZORPAY_KEY_ID", "")
RAZORPAY_KEY_SECRET = os.getenv("RAZORPAY_KEY_SECRET", "")
RAZORPAY_WEBHOOK_SECRET = os.getenv("RAZORPAY_WEBHOOK_SECRET", "")
CLOUDINARY_URL = os.getenv("CLOUDINARY_URL", "")
CLOUDINARY_UPLOAD_PRESET = os.getenv("CLOUDINARY_UPLOAD_PRESET", "")
PAYOUT_ENCRYPTION_KEY = os.getenv("PAYOUT_ENCRYPTION_KEY", "")
SITE_URL = os.getenv("SITE_URL", "http://127.0.0.1:8000").rstrip("/")

SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"
if CODESPACES or not DEBUG or VERCEL_PRODUCTION:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
if CODESPACES:
    USE_X_FORWARDED_HOST = True
if not DEBUG or VERCEL_PRODUCTION:
    SECURE_SSL_REDIRECT = True
    SECURE_HSTS_SECONDS = 31536000
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
    X_FRAME_OPTIONS = "DENY"

if DEBUG:
    LOGGING = {
        "version": 1,
        "disable_existing_loggers": False,
        "handlers": {
            "console": {"class": "logging.StreamHandler"},
        },
        "loggers": {
            "django.request": {
                "handlers": ["console"],
                "level": "ERROR",
                "propagate": False,
            },
        },
    }
