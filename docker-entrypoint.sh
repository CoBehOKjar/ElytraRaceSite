#!/bin/sh
set -eu

python manage.py migrate --noinput
python manage.py createcachetable
python manage.py schedule_rebind_checks
python manage.py schedule_race_reminders

exec "$@"
