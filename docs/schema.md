# Схема БД

Схема рассчитана на Django и SQLite. Таблицы и поля предварительные: имена уточнятся, когда будут писаться модели.

## Общие правила

- У каждой таблицы есть первичный ключ `id` (INTEGER, автоинкремент).
- Время хранится целым числом: UNIX timestamp в секундах в полях `*_at`. Время и штраф гонки хранятся в тиках, один тик равен 50 мс.
- Перечисления хранятся как TEXT с ограничением CHECK, булевы значения как INTEGER 0 или 1.
- Discord ID лежит в таблице `socialaccount` библиотеки django-allauth. Отдельного поля с Discord ID в `user` нет. Токены пользователей Discord не сохраняются (`SOCIALACCOUNT_STORE_TOKENS = False`): при входе запрашивается только scope `identify`, а уведомления бот отправляет своим токеном.
- Служебные таблицы Django (сессии, миграции, права) не описаны.
- Правила вида «один игрок, одна команда в сезоне» держатся на частичных уникальных индексах (UniqueConstraint с условием), SQLite их поддерживает.

## Решения при реализации

Уточнения, принятые при написании моделей (задача 1.4).

- Таблицы называются по правилу Django `<приложение>_<модель>`: `accounts_user`, `accounts_minecraftaccount`, `seasons_season`, `seasons_race`, `teams_team`, `teams_membership`.
- В `user` есть служебное поле Django `password`. Игроки входят через Discord, поэтому у них пароль непригодный. Поля `last_login` нет: время событий хранится только в целочисленных `*_at`. Доступ к встроенной админке Django есть только у роли admin.
- Где действие при удалении не указано: `membership.user_id` и `membership.account_id` — PROTECT (игроки не удаляются, а обезличиваются), `minecraft_account.user_id` — SET NULL.
- Проверки в базе сверх перечисленных ниже: `season.max_team_size` не меньше 1, `race.laps` не меньше 1, длина `team.name` не больше 30.
- Уникальный индекс по сезону и `lower(name)` защищает от дублей, но встроенная функция `lower()` в SQLite меняет регистр только для ASCII. При создании команды сервис внутри транзакции записи сравнивает названия команд сезона через Python `str.casefold()`. Поэтому «Ракета» и «РАКЕТА» считаются одним названием. При переименовании нужна та же проверка с исключением самой команды.

## Игроки

### user

Игрок или сотрудник сайта.

| Поле | Тип | Описание |
| --- | --- | --- |
| username | TEXT UNIQUE | Служебное имя для Django |
| display\_name | TEXT NULL | Имя из Discord, стирается при обезличивании |
| avatar\_url | TEXT NULL | Аватар из Discord, стирается при обезличивании |
| role | TEXT | player, helper, organizer или admin |
| notify\_channel | TEXT | Где игрок получает уведомления: dm, channel или site |
| discord\_channel\_id | TEXT NULL | Приватный канал игрока на техническом сервере, удаляется после окончания сезона. После удаления notify\_channel переключается на site |
| timezone | TEXT NULL | Часовой пояс игрока, по нему показывается местное время |
| is\_anonymized | INTEGER | 1 после удаления данных игрока |
| created\_at | INTEGER | Время регистрации |
| anonymized\_at | INTEGER NULL | Время обезличивания |

### minecraft\_account

Аккаунт Minecraft Java. Строка может существовать без владельца: так хранится игрок, которого капитан добавил по нику вручную.

| Поле | Тип | Описание |
| --- | --- | --- |
| uuid | TEXT UNIQUE NULL | UUID без дефисов, NULL после обезличивания |
| nickname | TEXT NULL | Текущий ник, обновляется через Mojang API, NULL после обезличивания |
| nickname\_synced\_at | INTEGER NULL | Когда ник обновлялся в последний раз |
| user\_id | FK user, UNIQUE NULL | Владелец. NULL, если аккаунт никто не привязал |
| verified | INTEGER | 1 после подтверждения через Microsoft (зелёная галочка). Токены Microsoft не хранятся, только этот факт |
| verified\_at | INTEGER NULL | Время подтверждения |
| created\_at | INTEGER |  |

У одного игрока один привязанный аккаунт (UNIQUE по `user_id`), у одного аккаунта один владелец.

При добровольной отвязке и смене аккаунта прежняя строка сохраняет UUID и ник. Поля `user_id` и `verified_at` становятся NULL, `verified` равен 0. При смене привязка нового аккаунта и обновление действующих мест игрока выполняются в одной транзакции. Завершённые и архивные сезоны сохраняют прежние ссылки на аккаунт.

## Сезоны и гонки

### season

| Поле | Тип | Описание |
| --- | --- | --- |
| name | TEXT | Название сезона |
| status | TEXT | soon, running или finished |
| max\_teams | INTEGER | Максимум команд, CHECK от 1 до 16 (по числу цветов) |
| max\_team\_size | INTEGER | Максимум участников в команде |
| require\_verification | INTEGER | 1, если для участия нужна галочка Microsoft. Задаётся только при создании сезона, потом не меняется |
| created\_at | INTEGER |  |
| archived\_at | INTEGER NULL | Когда админ отправил сезон в архив. Сезон и его данные не удаляются |

После создания сезона триггер SQLite `season_verification_immutable` запрещает менять `require_verification` в обе стороны. Обновления других полей с сохранением значения разрешены.

### role\_limit

Лимиты игровых ролей в одной команде.

| Поле | Тип | Описание |
| --- | --- | --- |
| season\_id | FK season, CASCADE |  |
| game\_role | TEXT | racer или pit\_stopper |
| max\_per\_team | INTEGER | Максимум игроков этой роли в команде |

Ограничение: UNIQUE (season\_id, game\_role).

### points\_rule

Таблица очков за места. Организатор заполняет её при создании сезона и может редактировать позже, после правки очки в результатах пересчитываются. За места, которых нет в таблице, начисляется 0.

| Поле | Тип | Описание |
| --- | --- | --- |
| season\_id | FK season, CASCADE |  |
| place | INTEGER | Место |
| points | INTEGER | Очки за это место |

Ограничение: UNIQUE (season\_id, place).

Таблица `points_rule` создаётся в 3.6. В базе действуют проверки `place >= 1` и `points >= 0`. Пропуски мест разрешены. Для ранее созданных сезонов миграция не добавляет строки.

### race

| Поле | Тип | Описание |
| --- | --- | --- |
| season\_id | FK season, CASCADE |  |
| name | TEXT | Название гонки |
| starts\_at | INTEGER | Дата и время старта |
| laps | INTEGER | Число кругов |
| track\_image | TEXT | Путь к изображению трассы в хранилище, пустая строка при отсутствии изображения |
| status | TEXT | building, registration, running или finished |
| finished\_at | INTEGER NULL | Когда гонка получила статус finished. При выходе из finished обнуляется |
| created\_at | INTEGER |  |
| archived\_at | INTEGER NULL | Когда админ отправил гонку в архив. Гонка и её результаты не удаляются |

Индекс: (season\_id, starts\_at). По нему находится ближайшая по дате гонка (текущая или ближайшая из будущих). От её статуса зависит, открыта ли запись, и только в неё API принимает результаты.

Снимок сохраняется в WebP с сохранением пропорций и ограничением длинной стороны до 1920 пикселей в `DATA_DIR/media/tracks/` под случайным именем. При замене или удалении прежний файл удаляется после фиксации транзакции. В журнал записывается путь. При архивировании файл сохраняется, публичный доступ закрывается.

## Команды

### team

| Поле | Тип | Описание |
| --- | --- | --- |
| season\_id | FK season, CASCADE |  |
| name | TEXT | Название, до 30 символов |
| color | TEXT | Один из 16 цветов красителей Minecraft (цвета блоков, не текста): white, orange, magenta, light\_blue, yellow, lime, pink, gray, light\_gray, cyan, purple, blue, brown, green, red, black. Значения HEX для показа — в разделе «Цвета команд» |
| access\_mode | TEXT | open, invite или manual |
| created\_at | INTEGER |  |

Ограничения: UNIQUE (season\_id, name) без учёта регистра, UNIQUE (season\_id, color). Команда удаляется целиком кнопкой капитана и когда в ней не остаётся зарегистрированных участников, участники и приглашения удаляются каскадом.

#### Цвета команд

| Значение | HEX |
| --- | --- |
| white | #F9FFFE |
| orange | #F9801D |
| magenta | #C74EBD |
| light\_blue | #3AB3DA |
| yellow | #FED83D |
| lime | #80C71F |
| pink | #F38BAA |
| gray | #474F52 |
| light\_gray | #9D9D97 |
| cyan | #169C9C |
| purple | #8932B8 |
| blue | #3C44AA |
| brown | #835432 |
| green | #5E7C16 |
| red | #B02E26 |
| black | #1D1D21 |

### membership

Участник команды: один список на весь сезон.

| Поле | Тип | Описание |
| --- | --- | --- |
| season\_id | FK season, CASCADE | Дублирует сезон команды ради уникальных индексов |
| team\_id | FK team, CASCADE |  |
| user\_id | FK user NULL | NULL, если игрока добавил капитан вручную и он не зарегистрирован |
| account\_id | FK minecraft\_account NULL | NULL, если аккаунт отвязан или передан другому игроку и нужна новая привязка |
| game\_role | TEXT | racer или pit\_stopper. Замена в одной команде меняет только роли двух участников в одной транзакции. У нового гонщика должен быть Minecraft-ник. Оба места должны быть действующими |
| is\_captain | INTEGER | 1 у капитана |
| rebind\_deadline\_at | INTEGER NULL | Срок привязки нового аккаунта после отвязки или передачи прежнего, или срок подтверждения через Microsoft, если сезон его требует |
| joined\_at | INTEGER |  |

Ограничения: CHECK (user\_id и account\_id не равны NULL одновременно). UNIQUE (season\_id, user\_id) для строк, где user\_id задан. UNIQUE (season\_id, account\_id) для строк, где account\_id задан. UNIQUE (team\_id) для строк с is\_captain = 1.

Правила:

- Ручная запись без профиля (`user_id` равен NULL) отмечается в составе красной точкой. При привязке аккаунта проверяется действующее место игрока в том же сезоне. Если такого места нет, в ручной записи заполняется `user_id` и игрок получает уведомление об участии.
- Если у игрока есть действующее место в этом сезоне (в том числе в той же команде), сначала удаляется ручная запись, чтобы освободить пару `(season_id, account_id)`. Затем в существующей строке игрока заполняется `account_id`. Поля `team_id`, `game_role`, `is_captain` и `joined_at` сохраняются. Проверка срока, изменение состава, привязка аккаунта и создание уведомления капитану команды, потерявшей ручную запись, выполняются в одной транзакции. Истёкшие места освобождаются до привязки ручных записей, включая расформирование команды без зарегистрированных участников.
- account\_id равен NULL: аккаунт отвязан или передан другому игроку. Когда проходит rebind\_deadline\_at, фоновая задача удаляет строку. Срок считается так же для игрока, которому сезон требует подтверждения Microsoft, а аккаунт не подтверждён.
- Если капитан добавил игрока в сезон с обязательным подтверждением, `account_id` сохраняется. Для неподтверждённого зарегистрированного игрока срок считается от `joined_at`. Если он истекает сразу, ручное добавление отклоняется без сохранения места и уведомлений. При ручной записи без владельца отсчёт начинается в момент привязки ника. До истечения срока успешное подтверждение снимает срок, после истечения место удаляется, даже если воркер ещё не запускался.
- Пока гонка идёт, срок остаётся NULL. Для каждого нового ожидания django-q2 хранит задачу `teams.services.resume_rebind` с ID гонки и места. При финише срок назначается в транзакции смены статуса. Повторная проверка воркером использует время финиша, а не время запуска задачи. Если игрок уже привязал аккаунт, ожидание отменяется. Старые места с NULL без задачи ожидания при финише не меняются.

### invite

| Поле | Тип | Описание |
| --- | --- | --- |
| team\_id | FK team, CASCADE |  |
| code | TEXT UNIQUE | Код многоразового приглашения, он же параметр ссылки |
| expires\_at | INTEGER | Срок действия (1 час, 24 часа или 7 дней от создания), граница не включается |
| is\_active | INTEGER | 0 после отключения капитаном или смены режима доступа команды. Обратно не включается |
| created\_by | FK user NULL, SET NULL | Капитан, создавший приглашение |
| created\_at | INTEGER |  |

### change\_request

Заявка капитана на вход или выход игрока, пока гонка идёт.

| Поле | Тип | Описание |
| --- | --- | --- |
| race\_id | FK race, CASCADE |  |
| team\_id | FK team, CASCADE |  |
| kind | TEXT | join или leave |
| target\_user\_id | FK user NULL | Игрок, о котором заявка |
| target\_account\_id | FK minecraft\_account NULL | Его аккаунт, если игрок не зарегистрирован |
| paired\_request\_id | FK change\_request NULL | Парная заявка |
| status | TEXT | pending, approved, rejected или cancelled |
| requested\_by | FK user NULL, SET NULL | Капитан |
| decided\_by | FK user NULL, SET NULL | Помощник или роль выше |
| decided\_at | INTEGER NULL |  |
| created\_at | INTEGER |  |

Ограничение: CHECK (target\_user\_id и target\_account\_id не равны NULL одновременно). Если в команде нет места, заявка join создаётся вместе с парной заявкой leave, они связаны через paired\_request\_id и рассматриваются вместе. Игрока для заявки leave капитан выбирает из текущего состава. Заявку join нельзя создать на игрока, который уже состоит в команде этого сезона. Заявки pending получают статус cancelled, когда гонка завершается.

## Результаты

### race\_roster

Снимок состава гонки. Создаётся одной транзакцией, когда в гонку поступает первый результат (через API или вручную).

| Поле | Тип | Описание |
| --- | --- | --- |
| race\_id | FK race, CASCADE |  |
| team\_id | FK team NULL, SET NULL | NULL, если команду потом расформировали |
| team\_name | TEXT | Название команды на момент завершения |
| team\_color | TEXT | Цвет команды на момент завершения |
| user\_id | FK user NULL |  |
| account\_id | FK minecraft\_account NULL |  |
| game\_role | TEXT | racer или pit\_stopper |
| is\_captain | INTEGER |  |
| created\_at | INTEGER |  |

Ограничение: UNIQUE (race\_id, account\_id) для строк, где account\_id задан. Название и цвет копируются, потому что между гонками их можно менять. Ник и аватар не копируются, они берутся из `user` и `minecraft_account`.

### score\_entry

Строка таблицы результатов: один игрок в одной гонке.

| Поле | Тип | Описание |
| --- | --- | --- |
| race\_id | FK race, CASCADE |  |
| account\_id | FK minecraft\_account | Игрок по UUID из API |
| roster\_id | FK race\_roster NULL, SET NULL | NULL, если игрока нет в составе гонки |
| time\_ticks | INTEGER | Время в тиках, CHECK не меньше 0 |
| penalty\_ticks | INTEGER | Штраф в тиках, по умолчанию 0 |
| place | INTEGER | Место, считает сайт |
| points | INTEGER | Очки, считает сайт |
| source | TEXT | manual или api |
| created\_by\_user\_id | FK user NULL, SET NULL | Кто внёс вручную |
| created\_by\_key\_id | FK api\_key NULL, SET NULL | Какой ключ отправил результат |
| created\_at | INTEGER |  |
| updated\_at | INTEGER |  |

Ограничения: UNIQUE (race\_id, account\_id), UNIQUE (roster\_id) для строк, где roster\_id задан.

Правила:

- Итоговое время равно time\_ticks плюс penalty\_ticks. Место определяется по возрастанию итогового времени, при равенстве по нику в алфавитном порядке. Очки берутся из points\_rule по месту, за места вне таблицы 0. Игрок с ролью pit\_stopper в снимке состава получает 0 очков. При любом изменении времени или штрафа места и очки пересчитываются для всей гонки.
- Если roster\_id равен NULL, игрока нет в составе: место 1000 и выше, если таких несколько (в таблице показывается 999+), очки 0, строка с тёмно-красным фоном. Для такого UUID создаётся запись minecraft\_account без владельца.
- Штрафы вносятся только вручную после гонки. Повторный результат того же игрока в той же гонке заменяет прежний, замена записывается в audit\_log. Штраф, внесённый вручную, при замене сохраняется.

## Модерация

### ban

| Поле | Тип | Описание |
| --- | --- | --- |
| user\_id | FK user NULL, CASCADE | Забаненный игрок. NULL, если бан выдан только по UUID |
| account\_id | FK minecraft\_account NULL | Забаненный Minecraft-аккаунт (UUID). Если UUID ещё не встречался, создаётся minecraft\_account без владельца |
| season\_id | FK season NULL, CASCADE | NULL, если бан глобальный (на все сезоны) |
| reason | TEXT | Причина |
| admin\_comment | TEXT | Комментарий для администрации, забаненному не виден |
| expires\_at | INTEGER | Срок действия |
| issued\_by | FK user NULL, SET NULL | Кто выдал |
| created\_at | INTEGER |  |
| revoked\_at | INTEGER NULL | Когда разбанили |
| revoked\_by | FK user NULL, SET NULL | Кто разбанил |

Ограничение: CHECK (user\_id и account\_id не равны NULL одновременно). При бане зарегистрированного игрока заполняются оба поля. Бан действует на игрока, если совпадает его user\_id или account\_id, поэтому забаненного нельзя записать ни самому, ни вручную по нику. Бан активен, пока revoked\_at равен NULL и expires\_at ещё не наступил.

### audit\_log

Журнал действий админских ролей и записей через API. История изменений счёта хранится здесь же.

| Поле | Тип | Описание |
| --- | --- | --- |
| actor\_user\_id | FK user NULL, SET NULL | Кто сделал действие на сайте |
| actor\_api\_key\_id | FK api\_key NULL, SET NULL | Какой ключ сделал действие через API |
| action | TEXT | Например ban, kick, move, status\_change, settings\_change, score\_change |
| object\_type | TEXT | Тип объекта |
| object\_id | INTEGER NULL | Объект, к которому относится действие |
| before | TEXT NULL | Значение до изменения, JSON |
| after | TEXT NULL | Значение после изменения, JSON |
| created\_at | INTEGER |  |

Индексы: (created\_at) и (object\_type, object\_id). В таблицу только добавляют строки.

При архивации сезона или гонки в 3.9 действие называется `archive`, меняется только поле `archived_at` выбранного объекта.

Таблица появляется в 1.8. При управлении на сайте сохраняются снимки полей сезона или гонки до и после изменения. При создании (`create`) снимок до изменения пуст. При смене статуса действие называется `status_change`, при остальных изменениях — `settings_change`. Триггеры SQLite запрещают удаление и правки истории, кроме обнуления ссылки на автора по правилу SET NULL. Поле `actor_api_key_id` добавляется вместе с `api_key` в 4.1. При перестроении таблицы в миграции нужно восстановить триггеры с учётом нового поля.

## Прочее

### notification

| Поле | Тип | Описание |
| --- | --- | --- |
| user\_id | FK user, CASCADE | Получатель |
| kind | TEXT | Тип события |
| payload | TEXT NULL | Данные для текста, JSON. Текст собирается из переводов |
| is\_read | INTEGER | Для site при создании 0, для dm и channel сразу 1 независимо от результата доставки |
| discord\_status | TEXT NULL | pending, sent или failed. NULL, если игрок получает уведомления только на сайте |
| created\_at | INTEGER |  |

Индекс: (user\_id, is\_read, created\_at).

Виды событий и данные для перевода (задача 2.3)

| kind | payload | Получатель |
| --- | --- | --- |
| `manual_entry_removed` | `team_name`, `nickname` | Капитан команды, из которой удалена ручная запись из-за действующего места игрока |
| `team_added` | `{"team_name": "Ракета"}` | Игрок, которого добавили в команду |
| `minecraft_account_transferred` | NULL | Прежний владелец после подтверждения аккаунта другим игроком |
| `rebind_required` | `team_name`, `player`, `deadline_at` (целое число, UNIX-секунды) | Игрок и капитан при назначении срока |
| `rebind_waiting` | `team_name`, `player` | Игрок и капитан при ожидании финиша |
| `rebind_removed` | `team_name`, `player` | Игрок и капитан при немедленном исключении |
| `verification_required` | `team_name`, `player`, `deadline_at` (целое число, UNIX-секунды) | Игрок и капитан при назначении срока подтверждения Microsoft |
| `verification_waiting` | `team_name`, `player` | Игрок и капитан при ожидании финиша для расчёта срока подтверждения |
| `verification_removed` | `team_name`, `player` | Игрок и капитан при немедленном исключении из-за отсутствия подтверждения |

Сервис `create_notification` проверяет вид события и набор полей до записи.
Для нового события добавьте запись в `_NOTIFICATION_MESSAGES` в `accounts/services.py`
и перевод в каталог. Функция `notification_text` собирает текст на активном языке
при показе или отправке.

### rules\_version

| Поле | Тип | Описание |
| --- | --- | --- |
| body | TEXT | Текст регламента в базовом Markdown, как в Discord. HTML не поддерживается и при показе экранируется |
| author\_id | FK user NULL, SET NULL | Кто сохранил версию |
| created\_at | INTEGER |  |

Каждая правка сохраняется новой строкой, diff считается между соседними версиями. Актуальной считается последняя версия.

### api\_key

| Поле | Тип | Описание |
| --- | --- | --- |
| name | TEXT | Название ключа |
| prefix | TEXT UNIQUE | Первые символы, чтобы опознать ключ в списке |
| key\_hash | TEXT UNIQUE | Хэш ключа, сам ключ не хранится |
| can\_read | INTEGER | Право чтения |
| can\_write\_scores | INTEGER | Право записи результатов |
| created\_by | FK user NULL, SET NULL | Кто создал ключ |
| created\_at | INTEGER |  |
| last\_used\_at | INTEGER NULL |  |
| revoked\_at | INTEGER NULL |  |

### idempotency\_key

| Поле | Тип | Описание |
| --- | --- | --- |
| api\_key\_id | FK api\_key, CASCADE |  |
| key | TEXT | Значение заголовка Idempotency-Key |
| request\_hash | TEXT | Хэш тела запроса |
| response\_status | INTEGER | Сохранённый код ответа |
| response\_body | TEXT | Сохранённое тело ответа |
| created\_at | INTEGER |  |

Ограничение: UNIQUE (api\_key\_id, key). Повтор с тем же ключом и тем же телом возвращает сохранённый ответ и ничего не пишет. Тот же ключ с другим телом запроса отклоняется.

## Связи

- season: 1:N с race, team, membership, role\_limit, points\_rule и ban на сезон.
- team: 1:N с membership, invite и change\_request.
- race: 1:N с race\_roster, score\_entry и change\_request.
- user: 1:1 с minecraft\_account, 1:N с membership, ban и notification.
- minecraft\_account: 1:N с membership, race\_roster, score\_entry и ban.
- race\_roster: 1:1 с score\_entry, если игрок в составе.
- api\_key: 1:N с idempotency\_key, score\_entry и audit\_log.

## Обезличивание

При удалении данных игрока в одной транзакции:

- В `user` поля display\_name, avatar\_url и discord\_channel\_id становятся NULL, is\_anonymized равен 1, заполняется anonymized\_at. Строки `socialaccount` (Discord ID) и уведомления игрока удаляются, приватный канал на техническом сервере удаляется.
- В `minecraft_account` игрока поля uuid и nickname становятся NULL, user\_id становится NULL, verified равен 0.
- Игрок исключается из команд по тем же правилам, что при выходе: его строки membership удаляются, капитанство переходит другому зарегистрированному участнику. Остальные строки (race\_roster, score\_entry, ban, audit\_log) остаются. В таблицах и составах на их месте показывается «Анонимный игрок».
- Персональных данных в других таблицах нет: ники и аватары в снимки состава не копируются.
