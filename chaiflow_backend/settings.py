import os
import sys
from pathlib import Path
from datetime import timedelta
from dotenv import load_dotenv

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent

# Detect test runner execution
TESTING = sys.argv[1:2] == ['test']

# Load environment variables from .env file
load_dotenv(BASE_DIR / '.env')


def secret_from_env(name):
    """Returns a secret, treating the placeholder copied from .env.example as not set."""
    value = os.getenv(name, '')
    return '' if value.startswith('your-') else value


# SECURITY WARNING: debug is off unless explicitly turned on. Never turn it on in production!
DEBUG = os.getenv('DJANGO_DEBUG', 'False') == 'True'

# SECURITY WARNING: keep the secret key used in production secret!
SECRET_KEY = secret_from_env('DJANGO_SECRET_KEY')
if not SECRET_KEY:
    if not (DEBUG or TESTING):
        raise RuntimeError("DJANGO_SECRET_KEY is not set! (For local development, set DJANGO_DEBUG=True.)")
    SECRET_KEY = 'django-insecure-dev-only-secret-key-change-in-production'

# Any host is allowed only in debug; production must list its own hostnames
allowed_hosts_env = os.getenv('DJANGO_ALLOWED_HOSTS', '*' if DEBUG else '')
ALLOWED_HOSTS = [h.strip() for h in allowed_hosts_env.split(',') if h.strip()]
if not (DEBUG or TESTING) and (not ALLOWED_HOSTS or '*' in ALLOWED_HOSTS):
    raise RuntimeError("DJANGO_ALLOWED_HOSTS must list the server's real hostnames (not '*') in production!")

# Admin login cookies are only sent over HTTPS in production
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG

# Application definition
INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',

    # Third-party packages
    'rest_framework',
    'rest_framework_simplejwt',
    'corsheaders',

    # Local Chai-Flow apps
    'accounts.apps.AccountsConfig',
    'products.apps.ProductsConfig',
    'orders.apps.OrdersConfig',
    'deliveries.apps.DeliveriesConfig',
    'billing.apps.BillingConfig',
    'notifications.apps.NotificationsConfig',
    'reports.apps.ReportsConfig',
]

MIDDLEWARE = [
    'corsheaders.middleware.CorsMiddleware',  # CORS headers must be near the top
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'chaiflow_backend.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'chaiflow_backend.wsgi.application'

# The database and uploaded photos. Docker points this at a folder outside the container.
DATA_DIR = Path(os.getenv('DATA_DIR') or BASE_DIR)

# Database
DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': DATA_DIR / 'db.sqlite3',
        'OPTIONS': {
            # Wait for another write to finish, instead of failing with "database is locked"
            'timeout': 20,
            # Take the write lock when a transaction starts (SQLite ignores select_for_update)
            'transaction_mode': 'IMMEDIATE',
            # Reading still works during a write
            'init_command': 'PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;',
        },
    }
}

# Password validation
AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]

# Internationalization
LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'UTC'
USE_I18N = True
USE_TZ = True

# Static & Media files
STATIC_URL = 'static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
MEDIA_URL = 'media/'
MEDIA_ROOT = DATA_DIR / 'media'

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# Django REST Framework Configuration
REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': (
        'rest_framework_simplejwt.authentication.JWTAuthentication',
    ),
    'DEFAULT_PERMISSION_CLASSES': (
        'rest_framework.permissions.IsAuthenticated',
    ),
    # Per-IP limits for views that set throttle_scope. Kept generous because mobile networks share IPs.
    # ponytail: counted per server process (local memory cache); use a shared cache if that gets too loose.
    'DEFAULT_THROTTLE_CLASSES': ('rest_framework.throttling.ScopedRateThrottle',),
    'DEFAULT_THROTTLE_RATES': {
        scope: None if TESTING else rate for scope, rate in {
            'otp_send': '30/hour', 'otp_verify': '60/hour', 'login': '30/hour',
        }.items()
    },
    # Number of reverse proxies in front of Django. Without it, clients can fake their IP (X-Forwarded-For).
    'NUM_PROXIES': int(os.environ['NUM_PROXIES']) if os.getenv('NUM_PROXIES') else None,
}

# Behind the reverse proxy, trust its header that says the visitor used HTTPS
# (so photo links start with https:// and admin login works)
if REST_FRAMEWORK['NUM_PROXIES']:
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

# Simple JWT Configuration for Mobile App Auth
jwt_signing_key = secret_from_env('JWT_SIGNING_KEY')
if not jwt_signing_key:
    if TESTING:
        jwt_signing_key = 'test-jwt-signing-key-for-unit-tests-only'
    else:
        raise RuntimeError("JWT_SIGNING_KEY environment variable is not set! Please define JWT_SIGNING_KEY in .env.")

jwt_algorithm = os.getenv('JWT_ALGORITHM', 'HS256')
jwt_access_minutes = int(os.getenv('JWT_ACCESS_TOKEN_LIFETIME_MINUTES', os.getenv('JWT_ACCESS_TOKEN_LIFETIME_DAYS', '60') if os.getenv('JWT_ACCESS_TOKEN_LIFETIME_MINUTES') else '60'))
# Support both minutes and legacy days configuration gracefully
if os.getenv('JWT_ACCESS_TOKEN_LIFETIME_DAYS') and not os.getenv('JWT_ACCESS_TOKEN_LIFETIME_MINUTES'):
    access_token_lifetime = timedelta(days=int(os.getenv('JWT_ACCESS_TOKEN_LIFETIME_DAYS')))
else:
    access_token_lifetime = timedelta(minutes=jwt_access_minutes)

jwt_refresh_days = int(os.getenv('JWT_REFRESH_TOKEN_LIFETIME_DAYS', '7'))

SIMPLE_JWT = {
    'ACCESS_TOKEN_LIFETIME': access_token_lifetime,
    'REFRESH_TOKEN_LIFETIME': timedelta(days=jwt_refresh_days),
    'ALGORITHM': jwt_algorithm,
    'SIGNING_KEY': jwt_signing_key,
    'ROTATE_REFRESH_TOKENS': True,
    'BLACKLIST_AFTER_ROTATION': False,
    'AUTH_HEADER_TYPES': ('Bearer',),
}

# Firebase Cloud Messaging Credentials Path
FIREBASE_CREDENTIALS_PATH = os.getenv('FIREBASE_CREDENTIALS_PATH', str(BASE_DIR / 'firebase-service-account.json'))

# OTP Provider Settings (2Factor.in SMS Gateway)
TWOFACTOR_API_KEY = os.getenv('TWOFACTOR_API_KEY', os.getenv('OTP_API_KEY', ''))
OTP_PROVIDER_BASE_URL = os.getenv('OTP_PROVIDER_BASE_URL', 'https://2factor.in/API/V1')
OTP_SMS_TEMPLATE = os.getenv('OTP_SMS_TEMPLATE', '')
OTP_EXPIRY_MINUTES = int(os.getenv('OTP_EXPIRY_MINUTES', '5'))
OTP_RESEND_COOLDOWN_SECONDS = int(os.getenv('OTP_RESEND_COOLDOWN_SECONDS', '60'))
# Mock mode accepts fixed codes for ANY account, so it can never be on in production
OTP_MOCK_MODE = TESTING or (
    DEBUG and os.getenv('OTP_MOCK_MODE', 'False' if TWOFACTOR_API_KEY else 'True').lower() in ('true', '1', 'yes')
)

# CORS Configuration
if DEBUG:
    CORS_ALLOW_ALL_ORIGINS = True
else:
    CORS_ALLOW_ALL_ORIGINS = False
    cors_origins = os.getenv('CORS_ALLOWED_ORIGINS', '')
    CORS_ALLOWED_ORIGINS = [o.strip() for o in cors_origins.split(',') if o.strip()]
