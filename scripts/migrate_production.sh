#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

python - <<'PY'
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

load_dotenv(Path.cwd() / ".env")

database_url = os.environ.get("DIRECT_DATABASE_URL", "").strip()
if not database_url:
    database_url = os.environ.get("DATABASE_URL", "").strip()

scheme = urlsplit(database_url).scheme.lower()
if not database_url:
    raise SystemExit("Migration aborted: set DIRECT_DATABASE_URL or DATABASE_URL.")
if scheme in {"sqlite", "sqlite3"}:
    raise SystemExit("Migration aborted: SQLite is not a production migration target.")
if scheme not in {"postgres", "postgresql"}:
    raise SystemExit("Migration aborted: the database URL must use PostgreSQL.")

os.environ["DATABASE_URL"] = database_url
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

from django.core.management import call_command
from django.db import DatabaseError

print("Applying pending PostgreSQL migrations:")
try:
    call_command("migrate", interactive=False, verbosity=1)
except DatabaseError:
    print(
        "Migration failed because of a database error. Check the production "
        "connection and database state securely; the connection URL is not shown.",
        file=sys.stderr,
    )
    raise SystemExit(1)
PY
