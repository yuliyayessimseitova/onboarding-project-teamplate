#!/usr/bin/env bash
# Перенос SQLite → PostgreSQL со сверкой (A36). Исходную базу не меняет: работает с её копией.
#   bash scripts/migrate_sqlite_to_postgres.sh <путь к db.sqlite3> <postgresql://… ПУСТОЙ базы>
# Целевая база должна быть пустой (скрипт откажется загружать в базу с данными).
set -euo pipefail
cd "$(dirname "$0")/.."
SRC="${1:?Укажите путь к SQLite}"
TARGET="${2:?Укажите DATABASE_URL целевой PostgreSQL}"
VPY=".venv/bin/python"
WORK="var/backups/migrate-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$WORK"; chmod 700 var/backups "$WORK"
"$VPY" - "$SRC" "$WORK/source.sqlite3" <<'PY'
import sqlite3, sys
src, dst = sqlite3.connect(sys.argv[1]), sqlite3.connect(sys.argv[2])
src.backup(dst); dst.close(); src.close()
PY
SRC_URL="sqlite:///$(pwd)/$WORK/source.sqlite3"
echo "1/5 Выгрузка данных из копии SQLite"
DATABASE_URL="$SRC_URL" "$VPY" manage.py dumpdata --natural-foreign --natural-primary \
  -e contenttypes -e auth.permission -e sessions --output "$WORK/data.json"
echo "2/5 Миграции целевой PostgreSQL"
DATABASE_URL="$TARGET" "$VPY" manage.py migrate --noinput -v0
echo "3/5 Проверка, что целевая база пуста"
DATABASE_URL="$TARGET" "$VPY" manage.py shell -c "
from django.contrib.auth import get_user_model
from apps.accounts.models import Organization
import sys
sys.exit(1 if get_user_model().objects.exists() or Organization.objects.exists() else 0)" \
  || { echo "Целевая база не пуста — перенос остановлен."; exit 1; }
echo "4/5 Загрузка данных"
DATABASE_URL="$TARGET" "$VPY" manage.py loaddata "$WORK/data.json" -v0
echo "5/5 Сверка отпечатков"
DATABASE_URL="$SRC_URL" "$VPY" manage.py db_fingerprint > "$WORK/source.json"
DATABASE_URL="$TARGET" "$VPY" manage.py db_fingerprint > "$WORK/target.json"
"$VPY" - "$WORK/source.json" "$WORK/target.json" <<'PY'
import json, sys
a, b = (json.load(open(p)) for p in sys.argv[1:3])
skip = {"sessions.Session"}  # сессии не переносятся: пользователи входят заново
diff = {k: (a["rows"].get(k), b["rows"].get(k)) for k in set(a["rows"]) | set(b["rows"])
        if k not in skip and a["rows"].get(k) != b["rows"].get(k)}
checks = {"строки по моделям": not diff, "целостность связей (цель)": b["integrity"] == "ok",
          "логины и хеши паролей": a["logins_sha256"] == b["logins_sha256"],
          "метрики аналитики": a["metrics_sha256"] == b["metrics_sha256"]}
for name, ok in checks.items():
    print(("СОВПАДАЕТ  " if ok else "РАСХОЖДЕНИЕ"), name)
if diff:
    print("Расхождения строк:", diff)
print(f"Строк: {a['total_rows'] - a['rows'].get('sessions.Session', 0)} → {b['total_rows'] - b['rows'].get('sessions.Session', 0)}")
sys.exit(0 if all(checks.values()) else 1)
PY
echo "Готово: перенос сверен. Файлы сверки — $WORK (вне Git)."
