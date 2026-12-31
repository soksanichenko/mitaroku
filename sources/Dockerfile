FROM python:3.15-slim

WORKDIR /app

# tzdata is kept at runtime.
# Debian packages are not version-pinned on purpose: the base image tracks the
# security fixes of its release.
RUN apt-get update && \
    apt-get install -y --no-install-recommends tzdata && \
    rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
# pip is left unpinned on purpose: always take the latest security fixes.
# hadolint ignore=DL3013
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

COPY . .

# gettext (msgfmt) is only needed by compilemessages, so it is installed and purged in
# this same RUN and leaves no bytes in any layer.
# Every manage.py command imports the settings, which need a secret key and a database
# password, so this RUN exports throwaway values for its own shell only (not ENV/ARG,
# so they never reach the image metadata). STATIC_ROOT resolves to /staticfiles
# (outside /app) and is world-readable; the compiled .mo files land in /app/locale.
RUN export MITAROKU_SECRET_KEY=build-only MITAROKU_DATABASE__PASSWORD=build-only && \
    apt-get update && \
    apt-get install -y --no-install-recommends gettext && \
    python manage.py compilemessages && \
    python manage.py collectstatic --noinput && \
    chmod +x entrypoint.sh && \
    apt-get purge -y --auto-remove gettext && \
    rm -rf /var/lib/apt/lists/*

# Numeric so the Ansible role can give the mounted config.yaml to this user.
RUN groupadd --system --gid 10001 app && \
    useradd --system --uid 10001 --gid 10001 --no-create-home app
USER 10001

# No bytecode: the root filesystem is read-only at runtime.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    MITAROKU_CONFIG=/app/config.yaml

EXPOSE 8870

ENTRYPOINT ["./entrypoint.sh"]
