#!/usr/bin/env bash
# Подготовка AI Onboarding в облачной среде (Claude Code Web, GitHub Codespaces)
# или на любом Linux/macOS-сервере.
#
# Запуск из корня репозитория:  bash scripts/cloud_setup.sh
#
# Что делает (идемпотентно, можно запускать сколько угодно раз):
#   1. создаёт виртуальное окружение .venv (если его нет);
#   2. ставит зависимости из requirements.txt, только если файл изменился;
#   3. создаёт локальный .env со случайным ключом (существующий не трогает);
#   4. применяет миграции к базе данных;
#   5. загружает демонстрационные данные (seed_demo, идемпотентно, без перезаписи)
#      и создаёт пароли демо-учёток в var/demo_credentials.txt, если их ещё нет;
#   6. печатает сводку check_env (без значений секретов).
#
# Чего НЕ делает: не удаляет и не сбрасывает БД, не включает почту/агента,
# не обращается к внешним API, не печатает секреты.
set -euo pipefail

cd "$(dirname "$0")/.."

log() { printf '[cloud_setup] %s\n' "$*"; }

# 1. Python: предпочтительно 3.12 (ТЗ), допустимо 3.13.
PY=""
for candidate in python3.12 python3.13 python3; do
  if command -v "$candidate" >/dev/null 2>&1; then PY="$candidate"; break; fi
done
if [ -z "$PY" ]; then
  log "ОШИБКА: не найден Python 3. Установите Python 3.12."
  exit 1
fi

if [ ! -x .venv/bin/python ]; then
  log "Создаю виртуальное окружение .venv ($("$PY" --version))"
  "$PY" -m venv .venv
fi
VPY=.venv/bin/python

# 2. Зависимости: переустановка только при изменении requirements.txt или этого скрипта.
HASHES=.venv/.cloud-setup.sha256
if ! sha256sum --check --status "$HASHES" 2>/dev/null; then
  rm -f "$HASHES"
  log "Устанавливаю зависимости из requirements.txt"
  "$VPY" -m pip install --quiet --disable-pip-version-check --upgrade pip
  "$VPY" -m pip install --quiet --disable-pip-version-check -r requirements.txt
  sha256sum requirements.txt scripts/cloud_setup.sh > "$HASHES"
else
  log "Зависимости уже установлены — пропускаю"
fi

# 3. Локальный .env (не в Git). Ключ генерируется, не выводится.
"$VPY" scripts/init_env.py

# 4. База данных: только применение миграций, никаких сбросов.
log "Применяю миграции"
"$VPY" manage.py migrate --noinput -v 0

# 5. Демонстрационные данные (команда появится на следующих этапах).
if "$VPY" manage.py help seed_demo >/dev/null 2>&1; then
  log "Загружаю демонстрационные данные NOVA Demo (идемпотентно)"
  "$VPY" manage.py seed_demo
  # Демо-история для аналитики (этап 10): 100 исторических и текущие выходы, без писем и ИИ.
  if "$VPY" manage.py help seed_history >/dev/null 2>&1; then
    "$VPY" manage.py seed_history
  fi
  # Пароли вымышленных демо-учёток: только если их ещё нет; на экран не выводятся,
  # записываются в var/demo_credentials.txt (вне Git).
  "$VPY" manage.py demo_passwords --if-missing --quiet
else
  log "Команды seed_demo пока нет (появится на этапе 01+) — пропускаю"
fi

# 6. Сводка окружения.
"$VPY" manage.py check_env
log "Готово."
