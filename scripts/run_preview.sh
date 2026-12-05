#!/usr/bin/env bash
# Запуск AI Onboarding для просмотра: веб-сервер + фоновый обработчик (worker).
#   bash scripts/run_preview.sh          — запустить оба (если ещё не запущены), порт 8000
#   bash scripts/run_preview.sh stop     — остановить оба
#   bash scripts/run_preview.sh status   — показать состояние
#   bash scripts/run_preview.sh share    — режим показа коллегам по публичной ссылке: отладка выключена,
#                                          платные ИИ и голос выключены; режим сохраняется при перезапуске стенда
#   bash scripts/run_preview.sh private  — вернуть обычный режим разработки
# Журналы: var/log/web.log, var/log/worker.log (не хранятся в Git).
# Это сервер разработки Django: только для тестового стенда с вымышленными данными,
# не для production (см. docs/DEPLOYMENT.md).
set -euo pipefail
cd "$(dirname "$0")/.."

PORT="${APP_PORT:-8000}"
# В Codespaces сервер должен слушать все интерфейсы, чтобы работала переадресация порта.
if [ -n "${CODESPACE_NAME:-}" ]; then BIND="0.0.0.0"; else BIND="127.0.0.1"; fi
mkdir -p var/log
WEB_PID=var/web.pid
WORKER_PID=var/worker.pid
VOICE_PID=var/voice.pid
SHARE_FLAG=var/share.mode

running() { [ -f "$1" ] && kill -0 "$(cat "$1")" 2>/dev/null; }

stop_one() {
  if running "$1"; then
    pid="$(cat "$1")"
    kill "$pid"
    # Ждём фактического завершения (иначе новый worker не получит блокировку SQLite).
    for _ in $(seq 1 50); do kill -0 "$pid" 2>/dev/null || break; sleep 0.2; done
    echo "Остановлен: $2."
  else
    echo "Не запущен: $2."
  fi
  rm -f "$1"
}

stop_all() {
  stop_one "$VOICE_PID" "монитор голоса"
  stop_one "$WORKER_PID" "worker"
  stop_one "$WEB_PID" "веб-сервер"
}

case "${1:-start}" in
  share)
    stop_all
    touch "$SHARE_FLAG"
    echo "Режим показа включён (сохраняется до «run_preview.sh private»)." ;;
  private)
    stop_all
    rm -f "$SHARE_FLAG"
    echo "Обычный режим разработки. Сделайте порт снова Private во вкладке PORTS." ;;
  stop)
    stop_all
    exit 0 ;;
  status)
    running "$WEB_PID" && echo "Веб-сервер: работает (PID $(cat $WEB_PID))" || echo "Веб-сервер: не запущен"
    running "$WORKER_PID" && echo "Worker: работает (PID $(cat $WORKER_PID))" || echo "Worker: не запущен"
    running "$VOICE_PID" && echo "Монитор голоса: работает (PID $(cat $VOICE_PID))" || echo "Монитор голоса: не запущен"
    exit 0 ;;
esac

[ -x .venv/bin/python ] || bash scripts/cloud_setup.sh

RUNSERVER_EXTRA=""
if [ -f "$SHARE_FLAG" ]; then
  # Публичный показ: без страниц отладки, без платных внешних вызовов (переменные окружения важнее .env).
  export DJANGO_DEBUG=false AI_MONTHLY_BUDGET_USD=0 VOICE_MONTHLY_BUDGET_USD=0 MAIL_MODE=off \
         EXTERNAL_SENDS_ENABLED=false
  RUNSERVER_EXTRA="--insecure"  # при DEBUG=false сервер разработки отдаёт статику только с этим флагом
  echo "РЕЖИМ ПОКАЗА: отладка выключена, ИИ, голос и почта выключены."
fi

if running "$WORKER_PID"; then
  echo "Worker уже запущен (PID $(cat "$WORKER_PID"))."
else
  nohup .venv/bin/python manage.py run_worker >> var/log/worker.log 2>&1 &
  echo $! > "$WORKER_PID"
  echo "Worker запущен (PID $(cat "$WORKER_PID")): события, задания по демо-часам, письма."
fi

if running "$VOICE_PID"; then
  echo "Монитор голоса уже запущен (PID $(cat "$VOICE_PID"))."
else
  nohup .venv/bin/python manage.py run_voice_monitor >> var/log/voice.log 2>&1 &
  echo $! > "$VOICE_PID"
  echo "Монитор голоса запущен (PID $(cat "$VOICE_PID")): фиксация разговоров сервером, лимит времени."
fi

if running "$WEB_PID"; then
  echo "Веб-сервер уже запущен (PID $(cat "$WEB_PID")), порт $PORT."
  exit 0
fi
nohup .venv/bin/python manage.py runserver "$BIND:$PORT" --noreload $RUNSERVER_EXTRA >> var/log/web.log 2>&1 &
echo $! > "$WEB_PID"

for _ in $(seq 1 30); do
  if curl -s --noproxy '*' -o /dev/null "http://127.0.0.1:$PORT/health/"; then
    echo "Сервер запущен: http://127.0.0.1:$PORT/ (PID $(cat "$WEB_PID"))."
    if [ -n "${CODESPACE_NAME:-}" ]; then
      if [ -f "$SHARE_FLAG" ]; then
        echo "Codespaces: вкладка PORTS → порт $PORT → правый клик → Port Visibility → Public → скопируйте адрес."
      else
        echo "Codespaces: откройте вкладку PORTS и адрес порта $PORT (доступ только у вас, через вход в GitHub)."
      fi
    fi
    exit 0
  fi
  sleep 0.5
done
echo "Сервер не ответил за 15 секунд. Журнал: var/log/web.log" >&2
exit 1
