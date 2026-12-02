#!/bin/sh
set -e
# Back up first, so a bad migration can be undone
python manage.py migrate --check >/dev/null 2>&1 || python deploy/backup.py
python manage.py migrate --noinput
# One process: SQLite allows one writer at a time, and the login limits are counted per process
exec gunicorn chaiflow_backend.wsgi:application --bind 0.0.0.0:8000 --workers 1 --threads 8 --timeout 60 --access-logfile - --no-control-socket
