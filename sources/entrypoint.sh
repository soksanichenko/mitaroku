#!/bin/sh
set -e

mode="${1:-}"

case "$mode" in
    web)
        # Threads, not sync workers: Search and Browse call providers inside the request
        # (up to 30 s per attempt), which would hit gunicorn's sync-worker timeout.
        exec gunicorn mitaroku.wsgi:application --bind 0.0.0.0:8870 --workers 2 \
            --worker-class gthread --threads 4 --no-control-socket
        ;;
    worker)
        # SIGTERM (docker stop) is the graceful signal: Huey lets a running task finish
        # instead of interrupting it. Docker's stop timeout bounds the wait.
        exec python manage.py run_huey --workers 2 --graceful-signal TERM
        ;;
    migrate)
        exec python manage.py migrate --noinput
        ;;
    refresh-mapping)
        exec python manage.py refresh_mapping
        ;;
    *)
        echo "usage: entrypoint.sh {web|worker|migrate|refresh-mapping}" >&2
        exit 2
        ;;
esac
