#!/usr/bin/env bash
# Резервная копия: база + приватные файлы → var/backups/<дата>/ (вне Git). Рабочую базу не меняет.
#   bash scripts/db_backup.sh            — SQLite (онлайн-копия через backup API, безопасно при работающем сервере)
#   DATABASE_URL=postgresql://… bash scripts/db_backup.sh  — PostgreSQL через pg_dump (формат custom)
# Восстановление — docs/DEPLOYMENT.md, раздел «Резервные копии».
set -euo pipefail
cd "$(dirname "$0")/.."
VPY=".venv/bin/python"
STAMP="$(date +%Y%m%d-%H%M%S)"
DEST="var/backups/$STAMP"
mkdir -p "$DEST"
chmod 700 var/backups "$DEST"
URL="${DATABASE_URL:-}"
if [[ -z "$URL" && -f .env ]]; then URL="$(grep -E '^DATABASE_URL=' .env | cut -d= -f2- || true)"; fi
if [[ "$URL" == postgres* ]]; then
  pg_dump --format=custom --no-owner --file "$DEST/db.pgdump" "$URL"
  echo "PostgreSQL: $DEST/db.pgdump"
else
  SRC="db.sqlite3"
  [[ "$URL" == sqlite:///* ]] && SRC="${URL#sqlite:///}"
  "$VPY" - "$SRC" "$DEST/db.sqlite3" <<'PY'
import sqlite3, sys
src, dst = sqlite3.connect(sys.argv[1]), sqlite3.connect(sys.argv[2])
src.backup(dst)
dst.close(); src.close()
PY
  echo "SQLite: $DEST/db.sqlite3"
fi
if [[ -d private_media ]]; then
  tar -czf "$DEST/private_media.tar.gz" private_media
  echo "Файлы: $DEST/private_media.tar.gz"
fi
chmod 600 "$DEST"/* 2>/dev/null || true
"$VPY" manage.py db_fingerprint > "$DEST/fingerprint.json"
echo "Отпечаток для сверки: $DEST/fingerprint.json"
