FROM python:3.15-slim AS base

COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    DATA_DIR=/data

WORKDIR /app

# Сначала только зависимости, чтобы слой кэшировался. --locked падает, если uv.lock устарел.
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --locked --no-dev --no-install-project

COPY . .
# .mo не хранятся в репозитории: компилируем переводы здесь, gettext удаляем в том же слое.
RUN uv sync --locked --no-dev \
    && apt-get update \
    && apt-get install --yes --no-install-recommends gettext \
    && DJANGO_SECRET_KEY=build-only DATA_DIR=/tmp/build-data \
       python manage.py compilemessages \
    && apt-get purge --yes --auto-remove gettext \
    && rm -rf /var/lib/apt/lists/* \
    && DJANGO_SECRET_KEY=build-only DATA_DIR=/tmp/build-data \
       python manage.py collectstatic --noinput \
    && rm -rf /tmp/build-data \
    && useradd --system --uid 1000 --home-dir /app app \
    && mkdir -p /data && chown app:app /data

USER app
VOLUME ["/data"]
EXPOSE 8000

ENTRYPOINT ["/app/docker-entrypoint.sh"]
CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "3", "--access-logfile", "-", "--no-control-socket"]
