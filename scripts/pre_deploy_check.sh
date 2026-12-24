#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

TEMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/innovatefarmeasy360-predeploy.XXXXXX")"
TEMP_DB="$TEMP_DIR/predeploy.sqlite3"
trap 'rm -f -- "$TEMP_DB"; rmdir -- "$TEMP_DIR"' EXIT

export DJANGO_SETTINGS_MODULE=config.settings
export DJANGO_SIGNING_VALUE=local-pre-deploy-validation-key-not-for-production-1234567890
export DEBUG=True
export DATABASE_URL="sqlite:///$TEMP_DB"
export ALLOWED_HOSTS=localhost
export CSRF_TRUSTED_ORIGINS=https://localhost
export EMAIL_BACKEND=django.core.mail.backends.locmem.EmailBackend
export EMAIL_HOST_USER=pre-deploy@example.test
export EMAIL_HOST_PASSWORD=local-pre-deploy-password
export CLOUDINARY_URL=
export RAZORPAY_KEY_ID=
export RAZORPAY_KEY_SECRET=
export RAZORPAY_WEBHOOK_SECRET=
export PAYOUT_ENCRYPTION_KEY=
export SITE_URL=http://127.0.0.1:8000
export VERCEL=
export VERCEL_ENV=

python -m compileall -q config market manage.py scripts
python manage.py check
env DEBUG=False python manage.py check --deploy
python manage.py makemigrations --check --dry-run
python manage.py test
