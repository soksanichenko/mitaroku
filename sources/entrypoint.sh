#!/bin/sh
set -e

mode="${1:-}"

case "$mode" in
    web)
        exec gunicorn mitaroku.wsgi:application --bind 0.0.0.0:8870 --workers 2 \
            --no-control-socket
        ;;
    worker)
        exec python manage.py run_huey --workers 2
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
