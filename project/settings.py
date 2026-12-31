"""
Settings for the Company Management System.

Machine-specific values and secrets come from `.env` (see .env.example).
Without a .env file everything falls back to local development defaults:
SQLite database, debug on, emails printed in the terminal.
"""
import sys
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

from .env import ENV_FILE, env, env_bool, env_int, env_list, load_env_file

BASE_DIR = Path(__file__).resolve().parent.parent
load_env_file()

# --- Mode -------------------------------------------------------------------
APP_ENV = env("APP_ENV", "local").strip().lower()
if APP_ENV not in ("local", "production"):
    raise ImproperlyConfigured(f"APP_ENV must be 'local' or 'production', not '{APP_ENV}' (in {ENV_FILE}).")
PRODUCTION = APP_ENV == "production"

_DEV_SECRET_KEY = "django-insecure-local-only-0b6c2f1e9d8a7c6b5a4f3e2d1c0b9a8f"
SECRET_KEY = env("SECRET_KEY") or ("" if PRODUCTION else _DEV_SECRET_KEY)
if not SECRET_KEY:
    raise ImproperlyConfigured("APP_ENV=production needs SECRET_KEY in .env.")

DEBUG = env_bool("DEBUG", default=not PRODUCTION)
ALLOWED_HOSTS = env_list("ALLOWED_HOSTS")
if PRODUCTION and not ALLOWED_HOSTS:
    raise ImproperlyConfigured("APP_ENV=production needs ALLOWED_HOSTS in .env.")
CSRF_TRUSTED_ORIGINS = env_list("CSRF_TRUSTED_ORIGINS")

# Shown in the sidebar, page titles and emails.
COMPANY_NAME = env("COMPANY_NAME", "Company MGT")
# Country calling code used to read local phone numbers ("0712 345 678" -> +255712345678).
PHONE_COUNTRY_CODE = env("PHONE_COUNTRY_CODE", "255").lstrip("+")

# --- Applications -----------------------------------------------------------
INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "core",
    "accounts",
    "employees",
    "payroll",
    "finance",
    "payments",
    "documents",
    "chat",
    "assets",
    "leaves",
    "accounting",
    "budgets",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "core.middleware.UserLanguageMiddleware",
    "core.middleware.IdleTimeoutMiddleware",
    "accounts.impersonate.RecordMiddleware",
    "core.exports.PdfExportMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "project.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.template.context_processors.i18n",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "core.context_processors.panel",
            ],
            # |pluralize that leaves out English endings ("s") in Kiswahili.
            "builtins": ["core.templatetags.i18n_plural"],
        },
    },
]

WSGI_APPLICATION = "project.wsgi.application"

# --- Database ---------------------------------------------------------------
# DB_ENGINE=sqlite (default) keeps everything in db.sqlite3 next to manage.py.
# DB_ENGINE=mysql uses DB_NAME / DB_USER / DB_PASSWORD / DB_HOST / DB_PORT.
DB_ENGINE = env("DB_ENGINE", "sqlite").strip().lower()
if DB_ENGINE == "sqlite":
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "db.sqlite3"}}
elif DB_ENGINE == "mysql":
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.mysql",
            "NAME": env("DB_NAME", "company_mgt"),
            "USER": env("DB_USER", "root"),
            "PASSWORD": env("DB_PASSWORD", ""),
            "HOST": env("DB_HOST", "localhost"),
            "PORT": env("DB_PORT", "3306"),
            "OPTIONS": {"charset": "utf8mb4"},
        }
    }
else:
    raise ImproperlyConfigured(f"DB_ENGINE must be 'sqlite' or 'mysql', not '{DB_ENGINE}'.")

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# --- Authentication ---------------------------------------------------------
# Employees are the user accounts; they sign in with their email or phone number.
AUTH_USER_MODEL = "employees.Employee"
AUTHENTICATION_BACKENDS = ["accounts.backends.EmailOrPhoneBackend"]
LOGIN_URL = "signin"
LOGIN_REDIRECT_URL = "home"
LOGOUT_REDIRECT_URL = "signin"
PASSWORD_RESET_TIMEOUT = 60 * 60 * 2  # reset links work for 2 hours

# Sign out after this many minutes without activity (0 = never).
IDLE_TIMEOUT_MINUTES = env_int("IDLE_TIMEOUT_MINUTES", 10)
# After the password, email a 6-digit code that must be typed to finish signing in.
LOGIN_OTP = env_bool("LOGIN_OTP", True)
# How long emailed sign-in and password-reset codes work.
OTP_MINUTES = env_int("OTP_MINUTES", 10)

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# --- Internationalization ---------------------------------------------------
# English and Swahili. LANGUAGE_CODE is the default until someone picks a language
# (the choice is kept on their profile and in a cookie).
LANGUAGE_CODE = env("LANGUAGE_CODE", "en").strip().lower()
LANGUAGES = [("en", "English"), ("sw", "Kiswahili")]
if LANGUAGE_CODE not in dict(LANGUAGES):
    raise ImproperlyConfigured("LANGUAGE_CODE must be 'en' or 'sw'.")
LOCALE_PATHS = [BASE_DIR / "locale"]
LANGUAGE_COOKIE_AGE = 60 * 60 * 24 * 365
TIME_ZONE = env("TIME_ZONE", "UTC")
USE_I18N = True
USE_TZ = True

# --- Static and uploaded files ----------------------------------------------
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"
# Library documents: never served by URL, only through views that check access.
PRIVATE_MEDIA_ROOT = BASE_DIR / "private_media"
FILE_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024

# --- Email (password reset links) -------------------------------------------
# EMAIL_MODE=console prints emails in the terminal; smtp sends them.
EMAIL_MODE = env("EMAIL_MODE", "console").strip().lower()
if EMAIL_MODE not in ("console", "smtp"):
    raise ImproperlyConfigured(f"EMAIL_MODE must be 'console' or 'smtp', not '{EMAIL_MODE}'.")
EMAIL_BACKEND = ("django.core.mail.backends.smtp.EmailBackend" if EMAIL_MODE == "smtp"
                 else "django.core.mail.backends.console.EmailBackend")
EMAIL_HOST = env("EMAIL_HOST", "localhost")
EMAIL_PORT = env_int("EMAIL_PORT", 587)
EMAIL_HOST_USER = env("EMAIL_HOST_USER")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD")
EMAIL_USE_TLS = env_bool("EMAIL_USE_TLS", True)
EMAIL_USE_SSL = env_bool("EMAIL_USE_SSL", False)
EMAIL_TIMEOUT = env_int("EMAIL_TIMEOUT", 20)
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", f"{COMPANY_NAME} <no-reply@localhost>")
if EMAIL_MODE == "smtp" and EMAIL_USE_TLS and EMAIL_USE_SSL:
    raise ImproperlyConfigured("Set only one of EMAIL_USE_TLS and EMAIL_USE_SSL.")

# --- SMS (approval codes) -----------------------------------------------------
# SMS_BACKEND=console prints messages in the terminal (nothing is sent). A real
# gateway is added in core/sms.py. Approval codes expire after APPROVAL_TOKEN_MINUTES.
# (SMS_PROVIDER is the same setting under another name.) The tests never send a real message.
SMS_BACKEND = (env("SMS_BACKEND") or env("SMS_PROVIDER", "console")).strip().lower()
if sys.argv[1:2] == ["test"]:
    SMS_BACKEND = "console"
SMS_API_KEY = env("SMS_API_KEY").strip()
SMS_API_SECRET = env("SMS_API_SECRET").strip()
SMS_SENDER_ID = env("SMS_SENDER_ID").strip()
APPROVAL_TOKEN_MINUTES = env_int("APPROVAL_TOKEN_MINUTES", 10)
# PAYMENT_OTP=false: payments (requests and payrolls) are confirmed without a code. Nothing else that
# uses SMS changes. A misspelt value keeps the code on. The tests do not depend on what is chosen here.
PAYMENT_OTP = env("PAYMENT_OTP", "true").strip().lower() not in ("false", "0", "no", "off") or sys.argv[1:2] == ["test"]
# How the sign-in code (LOGIN_OTP) and the payment code (PAYMENT_OTP) travel: each way is used only when
# true. With both off, a code that is still needed goes by email (core/tokens.py), or nobody could sign in.
OTP_BY_EMAIL = env_bool("OTP_BY_EMAIL", True) or sys.argv[1:2] == ["test"]
OTP_BY_SMS = env_bool("OTP_BY_SMS", True) or sys.argv[1:2] == ["test"]

# --- Snippe: sending the money of payment requests ----------------------------
# Off: a payment is recorded as paid after the SMS code, and the money is sent by hand.
# On: the SMS code makes Snippe send it (payments/snippe.py, payouts.py). Tests never call it.
SNIPPE_ENABLED = env_bool("SNIPPE_ENABLED", False) and sys.argv[1:2] != ["test"]
SNIPPE_API_KEY = env("SNIPPE_API_KEY").strip()
SNIPPE_WEBHOOK_SECRET = env("SNIPPE_WEBHOOK_SECRET").strip()
SNIPPE_WEBHOOK_URL = env("SNIPPE_WEBHOOK_URL").strip()
SNIPPE_BASE_URL = env("SNIPPE_BASE_URL", "https://api.snippe.sh").strip()
SNIPPE_TIMEOUT = env_int("SNIPPE_TIMEOUT", 25)

# --- Record of "Log in as" ----------------------------------------------------
# Every start, return, sign-out and change made as someone else (accounts/impersonate.py), one line each.
# The file only grows; it is outside public/ and media/, so it is never reachable by URL. Only this
# logger is kept: others may mention one-time codes. Tests do not write to it.
LOG_DIR = BASE_DIR / "logs"
IMPERSONATE_LOG = LOG_DIR / "impersonate.log"
if sys.argv[1:2] == ["test"]:
    _impersonate_handler = {"class": "logging.NullHandler"}
else:
    LOG_DIR.mkdir(mode=0o700, exist_ok=True)
    _impersonate_handler = {"class": "logging.FileHandler", "filename": IMPERSONATE_LOG, "encoding": "utf-8",
                            "delay": True, "formatter": "line"}
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"line": {"format": "%(asctime)s %(message)s"}},
    "handlers": {"impersonate": _impersonate_handler},
    "loggers": {"accounts.impersonate": {"handlers": ["impersonate"], "level": "INFO", "propagate": False}},
}

# --- Production hardening ---------------------------------------------------
if PRODUCTION:
    SESSION_COOKIE_SECURE = env_bool("SECURE_COOKIES", True)
    CSRF_COOKIE_SECURE = env_bool("SECURE_COOKIES", True)
    SECURE_CONTENT_TYPE_NOSNIFF = True
    X_FRAME_OPTIONS = "DENY"
