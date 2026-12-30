"""Django settings, driven by ``mitaroku.config``."""

import ipaddress
from pathlib import Path

from mitaroku.config import load_settings, mailers_setting

config = load_settings()

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = config.secret_key.get_secret_value()
DEBUG = config.debug
ALLOWED_HOSTS = config.allowed_hosts
CSRF_TRUSTED_ORIGINS = config.csrf_trusted_origins
CSRF_COOKIE_SECURE = not DEBUG
SESSION_COOKIE_SECURE = not DEBUG
# nginx terminates TLS and forwards the scheme; the CSRF origin check relies on it.
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'huey.contrib.djhuey',
    'accounts',
    'tracking',
    'notifications',
    'imports',
    'exports',
    'catalog',
    'providers',
    'web',
]

AUTH_USER_MODEL = 'accounts.User'
AUTH_MODE = config.auth.mode
PORTAL_TRUSTED_NETWORKS = [
    ipaddress.ip_network(item, strict=False) for item in config.auth.trusted_proxies
]
PORTAL_LOGOUT_URL = config.auth.portal_logout_url

MAILERS = mailers_setting(config.email)
if config.email.from_address:
    DEFAULT_FROM_EMAIL = config.email.from_address
PUBLIC_URL = config.public_url
# Mail is only offered when both the server and the links' base are known.
EMAIL_ENABLED = bool(config.email.host and config.public_url)
TELEGRAM_BOT_TOKEN = (
    config.telegram.bot_token.get_secret_value() if config.telegram.bot_token else ''
)
TELEGRAM_BOT_USERNAME = config.telegram.bot_username
# The channel needs the bot and the links' base, like mail needs its server.
TELEGRAM_ENABLED = bool(
    TELEGRAM_BOT_TOKEN and TELEGRAM_BOT_USERNAME and config.public_url
)
LOGIN_URL = '/login/'
LOGIN_REDIRECT_URL = '/'
LOGOUT_REDIRECT_URL = LOGIN_URL


def middleware_for(mode: str) -> list[str]:
    """Return the middleware stack for an authentication mode.

    Args:
        mode: ``portal`` or ``local``.

    Returns:
        The ordered middleware dotted paths.
    """
    # Portal mode answers an anonymous request with 401 by itself; local mode
    # redirects to the login page, which HTMX must not follow into a fragment.
    auth_gate = (
        ['accounts.middleware.PortalAuthMiddleware']
        if mode == 'portal'
        else [
            'accounts.middleware.HtmxLoginRedirectMiddleware',
            'django.contrib.auth.middleware.LoginRequiredMiddleware',
        ]
    )
    return [
        'django.middleware.gzip.GZipMiddleware',
        'django.middleware.security.SecurityMiddleware',
        # Before the auth gate, so /static/ stays public.
        'whitenoise.middleware.WhiteNoiseMiddleware',
        'django.contrib.sessions.middleware.SessionMiddleware',
        'django.middleware.locale.LocaleMiddleware',
        'django.middleware.common.CommonMiddleware',
        'django.middleware.csrf.CsrfViewMiddleware',
        'django.contrib.auth.middleware.AuthenticationMiddleware',
        *auth_gate,
        'accounts.middleware.ProfileLanguageMiddleware',
        'django.contrib.messages.middleware.MessageMiddleware',
        'django.middleware.clickjacking.XFrameOptionsMiddleware',
    ]


def backends_for(mode: str) -> list[str]:
    """Return the authentication backends for an authentication mode."""
    if mode == 'portal':
        return ['accounts.backends.PortalBackend']
    return ['django.contrib.auth.backends.ModelBackend']


MIDDLEWARE = middleware_for(AUTH_MODE)
AUTHENTICATION_BACKENDS = backends_for(AUTH_MODE)

ROOT_URLCONF = 'mitaroku.urls'
WSGI_APPLICATION = 'mitaroku.wsgi.application'
ASGI_APPLICATION = 'mitaroku.asgi.application'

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
                'web.context_processors.shell',
            ],
        },
    },
]

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'HOST': config.database.host,
        'PORT': config.database.port,
        'NAME': config.database.name,
        'USER': config.database.user,
        'PASSWORD': config.database.password.get_secret_value(),
        # Fail fast so /healthz/ answers 503 instead of hanging.
        'OPTIONS': {'connect_timeout': 5},
    }
}

REDIS_HOST = config.redis.host
REDIS_PORT = config.redis.port
REDIS_DB = config.redis.db
REDIS_PASSWORD = (
    config.redis.password.get_secret_value() if config.redis.password else None
)

HUEY = {
    'huey_class': 'huey.RedisHuey',
    'name': 'mitaroku',
    'immediate': config.huey_immediate,
    'connection': {
        'host': REDIS_HOST,
        'port': REDIS_PORT,
        'db': REDIS_DB,
        'password': REDIS_PASSWORD,
    },
}

LANGUAGE_CODE = 'en'
LANGUAGES = [('en', 'English'), ('ru', 'Русский')]
LOCALE_PATHS = [BASE_DIR / 'locale']
TIME_ZONE = 'UTC'
USE_I18N = True
USE_TZ = True

STATIC_URL = '/static/'
# Inside the repository root (BASE_DIR is sources/); collectstatic fills it at image
# build and WhiteNoise serves it.
STATIC_ROOT = BASE_DIR.parent / 'staticfiles'
STORAGES = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {
        # The manifest needs collectstatic, which a development checkout has not run.
        'BACKEND': (
            'django.contrib.staticfiles.storage.StaticFilesStorage'
            if DEBUG
            else 'whitenoise.storage.CompressedManifestStaticFilesStorage'
        )
    },
}
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
