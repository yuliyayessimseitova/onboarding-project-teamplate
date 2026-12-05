# Развёртывание AI Onboarding: тестовый стенд, корпоративный сервер, локальный запуск

Документ для ИТ-специалистов (этап 12). **Это прототип, а не готовая к эксплуатации система.** Перевод в production —
отдельное решение после пилота, аудита ИБ и юридической проверки (раздел 9).

Что проверено фактически 28.11.2026: сборка Docker-образа, запуск стенда «PostgreSQL + миграции + веб (gunicorn) +
worker + монитор голоса + nginx», health-check, вход демо-пользователя через nginx, страницы аналитики и журнала
агента, обработка заданий worker'ом; резервная копия и восстановление SQLite и PostgreSQL; перенос SQLite →
PostgreSQL со сверкой. Не проверено: работа за реальным корпоративным прокси/TLS, SSO, нагрузка.

## 1. Состав системы
| Процесс | Команда | Назначение |
|---|---|---|
| web | `gunicorn config.wsgi:application` (в контейнере: `web`) | веб-интерфейс и API |
| worker | `python manage.py run_worker` (`worker`) | события, задания по расписанию, очередь писем, агент; **ровно один на SQLite**, на PostgreSQL допускается несколько (захват `SKIP LOCKED`) |
| voice monitor | `python manage.py run_voice_monitor` (`voice`) | фиксация голосовых разговоров на сервере, лимиты времени |
| PostgreSQL 14+ | — | рабочая база (проверено на 16) |
| nginx / корпоративный прокси | — | статика, TLS, ограничения размера запросов |

Внешние сервисы (Anthropic, OpenAI Realtime, Google Drive/Calendar, Gmail) необязательны: у каждого адаптера
есть состояния «не настроен / тест / подключён / ошибка», без ключей система работает и честно показывает статус.

## 2. Тестовый стенд на Docker (рекомендуемый способ пилота)
Требования: Linux-сервер, Docker Engine 24+ с Compose v2, доступ к PyPI и Docker Hub при сборке.

```bash
git clone <адрес репозитория> && cd onboarding-project
cp deploy/env.example deploy/.env          # заполнить (раздел 4); файл не хранить в Git
docker build -t ai-onboarding:local .       # если сеть через прокси с собственным сертификатом:
#   docker build --secret id=proxy_ca,src=/путь/к/ca.crt -t ai-onboarding:local .
cd deploy
docker compose --env-file .env up -d --no-build
docker compose ps                           # db/web — healthy, worker/voice/nginx — running
curl http://localhost:8080/health/          # {"status": "ok", "database": true}
```
Порт задаётся `HTTP_PORT` (по умолчанию 8080). Демо-данные (только при `APP_MODE=demo`):
```bash
docker compose exec web python manage.py seed_demo
docker compose exec web python manage.py seed_history
docker compose exec web python manage.py demo_passwords --quiet   # пароли → var/demo_credentials.txt в томе appvar
```
Для реальной организации демо-данные не загружаются: первого HR создаёт администратор (`manage createsuperuser`
не используется — админка Django отключена; учётные записи и роли создаются командой/скриптом организации,
см. раздел 8).

Обновление версии: `git pull` → `docker build …` → `docker compose up -d --no-build` (сервис `migrate` выполнит
миграции до запуска веба и worker'а).

## 3. Корпоративный сервер без Docker (systemd)
1. Python 3.12, PostgreSQL 14+, nginx. Пользователь `onboarding` без прав root.
2. `python3.12 -m venv .venv && .venv/bin/pip install -r requirements-server.txt`
3. Переменные окружения — в файле `/etc/onboarding/env` (права 600), раздел 4.
4. `.venv/bin/python manage.py migrate && .venv/bin/python manage.py collectstatic --noinput`
5. Три юнита systemd: web (`gunicorn … --bind 127.0.0.1:8000 --workers 3`), worker (`manage.py run_worker`),
   voice (`manage.py run_voice_monitor`), с `EnvironmentFile=/etc/onboarding/env`, `Restart=on-failure`.
6. nginx: `/static/` из каталога `staticfiles/`, остальное — прокси на 127.0.0.1:8000, `client_max_body_size 12m`
   (пример — `deploy/nginx.conf`), TLS-сертификат организации.

## 4. Настройки (переменные окружения)
Полный перечень с пояснениями — `.env.example` и `deploy/env.example` (только имена, без значений). Обязательные
для сервера:

| Переменная | Значение на сервере |
|---|---|
| `DJANGO_SECRET_KEY` | случайная строка ≥ 50 символов (генерация: `python scripts/init_env.py` или `secrets.token_urlsafe(60)`) |
| `DJANGO_DEBUG` | `false` |
| `DATABASE_URL` | `postgresql://пользователь:пароль@хост:5432/база` |
| `APP_BASE_URL` | `https://адрес-портала` (включает Secure-cookie) |
| `DJANGO_ALLOWED_HOSTS`, `DJANGO_CSRF_TRUSTED_ORIGINS` | точный адрес портала |
| `DJANGO_BEHIND_PROXY` | `true`, если TLS завершается на прокси (передаёт `X-Forwarded-Proto`) |
| `DJANGO_SECURE_SSL_REDIRECT` | `true`, если прокси сам не перенаправляет HTTP → HTTPS |
| `DJANGO_HSTS_SECONDS` | включать только когда HTTPS настроен окончательно (например 31536000); HSTS для поддоменов и preload — решение по домену организации |
| `APP_MODE` | `demo` для стенда; рабочий режим — только после пилота |
| `MAIL_MODE`, `EXTERNAL_SENDS_ENABLED` | `off` / `false`, пока почта не согласована; тестовый режим отправляет только на подтверждённые адреса |
| `AIO_ANTHROPIC_API_KEY`, `AI_MONTHLY_BUDGET_USD` | ключ и бюджет текстового ИИ (0 — запрещено) |
| `OPENAI_API_KEY`, `VOICE_MONTHLY_BUDGET_USD` | голос (0 — запрещено) |
| `PRIVATE_MEDIA_ROOT` | каталог приватных файлов вне веб-корня |

Проверка: `python manage.py check --deploy` (на корректно настроенном HTTPS-сервере остаются только
предупреждения о HSTS для поддоменов и preload — это решение организации).

## 5. Резервные копии и восстановление
- Копия: `bash scripts/db_backup.sh` → `var/backups/<дата>/` (SQLite — онлайн-копия; PostgreSQL —
  `pg_dump --format=custom`; приватные файлы — архив; `fingerprint.json` — отпечаток для сверки). Каталог 700,
  файлы 600, вне Git. Хранить копии вне сервера, по политике хранения организации.
- Восстановление PostgreSQL: создать **новую пустую** базу → `pg_restore --no-owner --dbname <url> db.pgdump` →
  `DATABASE_URL=<url> python manage.py db_fingerprint` и сравнить с `fingerprint.json`. Рабочую базу не
  перезаписывать: переключение — после сверки.
- Восстановление SQLite: скопировать `db.sqlite3` из копии в новый файл, сверить отпечаток, затем переключить
  `DATABASE_URL`.
- Проверено 28.11.2026: восстановление SQLite и PostgreSQL — отпечатки совпали (строки, связи, логины, метрики).

## 6. Перенос демо/пилота SQLite → PostgreSQL (A36)
```bash
# целевая база должна быть пустой; исходный файл не изменяется (работа идёт с копией)
bash scripts/migrate_sqlite_to_postgres.sh db.sqlite3 postgresql://…/новая_пустая_база
```
Скрипт: копия SQLite → выгрузка (`dumpdata`, естественные ключи) → миграции PostgreSQL → проверка пустоты →
загрузка → сверка отпечатков: строки по каждой модели, целостность связей, логины и хеши паролей, метрики
аналитики. Проверено 28.11.2026: 3225 → 3225 строк, все проверки «совпадает», 7 из 7 демо-учёток входят.
Сессии не переносятся — пользователи входят заново.

## 7. Перенос документов с Google Drive на локальное хранилище
Документы базы знаний уже хранятся локально (`PRIVATE_MEDIA_ROOT`), Drive — только источник синхронизации.
Чтобы отказаться от Drive: 1) выполнить последнюю синхронизацию и проверить, что у всех документов есть
утверждённая локальная версия; 2) в «Интеграции» отключить Google и удалить подключённые папки; 3) дальше
новые версии загружаются HR в «База знаний → Новая версия» с тем же согласованием и ежемесячной проверкой;
4) отозвать OAuth-доступ в консоли Google организации. История версий сохраняется.

## 8. Пользователи, роли, SSO
- Сейчас: локальные учётные записи Django, хеширование паролей, ограничение подбора, роли с датой действия
  (HR, руководитель, наставник, сотрудник; техадминистратор — отдельное право без доступа к HR-данным).
- Для пилота: учётные записи и назначения ролей создаёт администратор скриптом организации (в прототипе нет
  экрана управления пользователями — это осознанное ограничение, см. «Известные блокеры» в DEVELOPMENT_STATUS).
- SSO (SAML/OIDC корпоративного каталога) — будущая задача: вход через SSO, роли — по-прежнему из назначений в
  системе (deny by default), отключение учётной записи в каталоге должно закрывать сессии.

## 9. Перед production: обязательные шаги организации
- Аудит ИБ и тест на проникновение; нагрузочные тесты; мониторинг и сбор журналов (без секретов и персональных
  данных в логах).
- Инвентаризация данных и поставщиков (Anthropic, OpenAI, Google), договоры, сроки хранения, трансграничная
  передача и локализация персональных данных — **проверить применимость законодательства Республики Казахстан
  с юристом**; этот документ не является юридической оценкой. При необходимости заменить внешние API
  одобренными/локальными компонентами (адаптеры TextAI/VoiceAI/Mail/Calendar/Documents/Storage).
- Реальные адреса почты и реальные данные сотрудников — только после этих решений, в рабочем режиме, под
  контролем администратора.

## 10. Локальный запуск на компьютере (вариант для разработчика)
```bash
git clone <адрес репозитория> && cd onboarding-project
bash scripts/cloud_setup.sh          # venv, зависимости, .env, миграции, демо-данные (Linux/macOS; Windows — WSL2)
.venv/bin/python manage.py test      # автотесты
bash scripts/run_preview.sh          # сервер + worker + монитор голоса на http://127.0.0.1:8000/
```
Не размещайте проект в папке, синхронизируемой iCloud/Google Drive/OneDrive: это может повредить SQLite.
