#!/bin/sh
# Local lab container. Debug stays on; a shared-host image is out of scope.
set -eu

python manage.py migrate
python manage.py load_resources
python manage.py bootstrap_admin

exec python manage.py runserver 0.0.0.0:8000
