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

Для фоновых задач запустите в отдельном терминале с тем же `.env`

```bash
uv run --env-file .env python manage.py qcluster
```

django-q2 хранит очередь и расписания в общей SQLite. Воркер и сайт должны
использовать один `DJANGO_SECRET_KEY` для подписи и проверки задач.

### Microsoft для подтверждения Minecraft Java

В Microsoft Entra откройте регистрацию приложения и раздел Authentication.
Для платформы **Web** добавьте адрес возврата `http://localhost:8000/profile/minecraft/microsoft/callback/`.
На сервере используйте тот же путь с HTTPS и доменом сайта.

В `.env` задайте `MICROSOFT_CLIENT_ID` и `MICROSOFT_CLIENT_SECRET`.
Первое значение — идентификатор приложения, второе — значение (Value) секрета
из раздела «Сертификаты и секреты». Секрет доступен для копирования только при создании.
Для Minecraft services требуется [одобрение Mojang](https://aka.ms/mce-reviewappid).
Без этих настроек остальной сайт и вход через Discord продолжают работать.

Для ручной проверки откройте [профиль](http://localhost:8000/profile/) через
`localhost`, привяжите ник и нажмите «Подтвердить владение».
Проверьте ник на странице подтверждения и войдите в Microsoft. После возврата
в профиль рядом с ником появится галочка. Если войти с другим аккаунтом Java,
сайт покажет ошибку и оставит исходную привязку без изменений.

### Первый администратор

Войдите на сайт через Discord в том окружении, где нужны права. В Discord включите
режим разработчика и скопируйте ID пользователя из меню своего профиля.
Замените число в примере своим Discord ID.

Для локальной базы выполните

```bash
uv run --env-file .env python manage.py set_first_admin 123456789012345678
```

Для базы запущенного контейнера выполните

```bash
docker compose exec web python manage.py set_first_admin 123456789012345678
```

Команда назначает роль `admin` существующему игроку. Если администратор уже есть,
команда завершится с ошибкой и сохранит текущие роли.

### Управление сезонами и гонками

Войдите через Discord с ролью организатора или админа и откройте
[«Сезоны и гонки»](http://localhost:8000/staff/events/). Создайте сезон, затем
добавьте гонку под его названием. Требование подтверждения Microsoft задаётся
только при создании сезона. Перенести гонку в другой сезон нельзя.

Вводите время старта в часовом поясе, указанном в форме. Выбор статуса
в выпадающем списке применяется сразу. Админ может отправить сезон или гонку
в архив во вкладке [«Роли и архив»](http://localhost:8000/staff/access/).

[Технический вход Django](http://localhost:8000/admin/) доступен только админу.
Модели для управления через этот раздел не зарегистрированы.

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

## Проверка защиты

Для продакшена установите `DJANGO_DEBUG=0`, задайте отдельный `DJANGO_SECRET_KEY`,
укажите домены в `DJANGO_ALLOWED_HOSTS` и HTTPS-адреса без пути в
`DJANGO_CSRF_TRUSTED_ORIGINS`. Например, для `race.example.org` укажите
`race.example.org` и `https://race.example.org` соответственно. Проверьте конфигурацию
с переменными продакшена перед запуском.

```bash
uv run python manage.py check --deploy --fail-level WARNING
```

Доступ к Gunicorn должен быть только у обратного прокси. Прокси должен сам
устанавливать `X-Forwarded-Proto` по схеме входящего соединения. По умолчанию
в продакшене включены перенаправление на HTTPS, HSTS и флаг Secure для cookie
сессии и CSRF. Для запросов к API требуется Bearer-ключ. Сессия сайта прав на API
не даёт.

`uv run pytest tests/test_security.py` запускает три воркера Gunicorn через
временный Unix-сокет. Тест использует отдельную SQLite, собирает статику
во временный каталог и берёт тестовый профиль Mojang из кэша. Он проверяет
отказы CSRF, редирект на HTTPS, недопустимый Host и общие лимиты за 60 секунд
для поиска (10 на игрока) и API (60 на ключ). Для проверки распределения запросов
временный журнал содержит только PID, путь без параметров и код ответа.

## Docker

```bash
docker compose up --build
```

Контейнер `web` выполняет `migrate` и `createcachetable` перед запуском Gunicorn.
Когда порт 8000 открывается, Compose запускает `worker` с командой `qcluster`.
Оба контейнера используют общий том `/data`. Воркер выполняет задачи и проверяет
расписания. Его журнал доступен через `docker compose logs -f worker`.

## Шаблоны и HTMX

- Все страницы наследуют `templates/base.html`: шапка, меню, блок сообщений, HTMX.
- Пункт меню добавляется в `NAV_ITEMS` в `core/navigation.py`.
- HTMX лежит в `static/vendor/htmx/` (версия 2.0.11, лицензия 0BSD), CDN не используется.
  CSRF-токен уходит в заголовке `X-CSRFToken` со всех запросов HTMX (`hx-headers` на `<body>`).
- Запрос HTMX определяется через `core.htmx.is_htmx(request)`. Для частичного ответа удобно
  использовать встроенные partials Django: `{% partialdef %}` и `render(request, "page.html#part")`.
- Сообщения `django.contrib.messages` в ответах HTMX доставляются сами:
  `HtmxMessagesMiddleware` дописывает их out-of-band вставкой в `#messages`.
