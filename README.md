# ElytraRaceSite
A website for simplifying the management and running of elytra races on the Pepeland server.

WIP

## Локальная разработка

Нужен [uv](https://docs.astral.sh/uv/). Python 3.15 он поставит сам по `.python-version`.

```bash
uv sync
cp .env.example .env        # для разработки достаточно DJANGO_DEBUG=1
uv run --env-file .env python manage.py migrate
uv run --env-file .env python manage.py createcachetable
uv run --env-file .env python manage.py compilemessages --ignore=.venv
uv run --env-file .env python manage.py runserver
```

Без `DJANGO_DEBUG=1` настройки считаются продакшеном и требуют `DJANGO_SECRET_KEY`.
Файл базы лежит в `DATA_DIR` (по умолчанию `./data`).

### Переводы

Строки интерфейса пишутся на английском через `gettext` / `{% translate %}`, русский текст лежит
в `locale/ru/LC_MESSAGES/django.po`. Скомпилированные `.mo` в git не хранятся: после правки `.po`
или свежего клона выполните `compilemessages`, в Docker это делается при сборке.

```bash
uv run --env-file .env python manage.py makemessages -l ru --ignore=.venv --ignore=staticfiles --ignore=data
uv run --env-file .env python manage.py compilemessages --ignore=.venv
```

Проверки перед коммитом:

```bash
uv run ruff format --check .
uv run ruff check .
uv run pytest
```

## Docker

```bash
docker compose up --build
```

При старте контейнер выполняет `migrate` и `createcachetable`, база лежит на томе `/data`.
