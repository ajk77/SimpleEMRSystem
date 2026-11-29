#!/bin/sh
# Local lab container. Debug stays on; a shared-host image is out of scope.
set -eu

python manage.py migrate

exec python manage.py runserver 0.0.0.0:8000
