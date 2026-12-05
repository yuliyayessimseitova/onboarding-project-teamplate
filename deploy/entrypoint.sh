#!/usr/bin/env bash
# Роли контейнера: web | worker | voice | migrate | manage <команда>.
set -euo pipefail
case "${1:-web}" in
  web)
    exec gunicorn config.wsgi:application --bind 0.0.0.0:8000 --workers "${WEB_WORKERS:-3}" \
      --timeout "${WEB_TIMEOUT:-120}" --access-logfile - --error-logfile - ;;
  worker)
    exec python manage.py run_worker ;;
  voice)
    exec python manage.py run_voice_monitor ;;
  migrate)
    python manage.py migrate --noinput
    python manage.py check --deploy --fail-level ERROR ;;
  manage)
    shift; exec python manage.py "$@" ;;
  *)
    exec "$@" ;;
esac
