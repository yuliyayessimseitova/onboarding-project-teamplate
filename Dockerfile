# syntax=docker/dockerfile:1
# Образ приложения AI Onboarding: веб (gunicorn), worker и монитор голоса — один образ, разные команды.
# Сборка: docker compose -f deploy/docker-compose.yml build. Секреты в образ не попадают (только env при запуске).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN useradd --create-home --uid 10001 app
WORKDIR /app

COPY requirements.txt requirements-postgres.txt requirements-server.txt ./
# Если сеть идёт через прокси с собственным сертификатом (корпоративный или облачный), передайте его
# секретом сборки: docker build --secret id=proxy_ca,src=/путь/ca.crt … — в образ он не копируется.
RUN --mount=type=secret,id=proxy_ca,required=false \
    if [ -f /run/secrets/proxy_ca ]; then export PIP_CERT=/run/secrets/proxy_ca; fi; \
    pip install -r requirements-server.txt

COPY . .
# collectstatic не обращается к базе; временный ключ нужен только для загрузки настроек и в образе не остаётся.
RUN DJANGO_SECRET_KEY="build-only-not-a-secret-$(date +%s)-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx" \
    python manage.py collectstatic --noinput -v0 \
 && mkdir -p /app/var /app/private_media \
 && chown -R app:app /app/var /app/private_media /app/staticfiles \
 && chmod +x deploy/entrypoint.sh

USER app
EXPOSE 8000
ENTRYPOINT ["deploy/entrypoint.sh"]
CMD ["web"]
