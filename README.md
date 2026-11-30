# LifeFlow

Система управления личными задачами, целями и финансами.

Приложение предназначено для пользователей, которые хотят планировать личные дела, отслеживать цели и вести учёт доходов и расходов.

## Команда

- Салахетдинов Камиль (@KamilS25) — тимлид / Product Owner, Tech Lead / Backend Developer.
- Богаенко Елизавета (@ka-chow) — Frontend Developer.
- Сулейманова Виктория (@vst-17) — DevOps Engineer.

## Стек технологий

- Python 3.13
- FastAPI
- PostgreSQL 17
- SQLAlchemy — ORM, Alembic — миграции
- Docker и Docker Compose
- uv — менеджер зависимостей
- pydantic-settings — конфигурация приложения
- GitHub Actions

## Статус

В LifeFlow можно зарегистрироваться, вести личные задачи и цели, записывать доходы и расходы и смотреть сводку по своему аккаунту. Веб-интерфейс использует тот же API FastAPI и PostgreSQL.

[Открыть LifeFlow](https://lifeflow-kamils25.fvds.ru/app) · [Проверить состояние сервера](https://lifeflow-kamils25.fvds.ru/health)

## Установка и запуск

### Требования

Для запуска проекта необходимы:

- Git;
- Docker с плагином Compose или Docker Desktop.
- Свободный локальный порт 8000. Его можно изменить в `.env`.

### Запуск через Docker Compose

1. Клонируйте репозиторий и перейдите в его каталог:

   ```sh
   git clone https://github.com/KamilS25/app-conf-project-LifeFlow.git
   cd app-conf-project-LifeFlow
   ```

   При проверке открытого PR переключитесь на его ветку перед запуском.

2. Создайте локальный файл конфигурации на основе примера. В macOS, Linux или Git Bash:

   ```sh
   cp .env.example .env
   ```

   В PowerShell:

   ```powershell
   Copy-Item .env.example .env
   ```

3. Задайте собственный `POSTGRES_PASSWORD` в `.env`. Если пароль содержит `$` или `#`, заключите значение в одинарные кавычки. Храните файл только локально.

4. Соберите образы и запустите приложение вместе с базой данных:

   ```sh
   docker compose up --build
   ```

Docker Compose запускает три сервиса.

- `app` — FastAPI-приложение.
- `db` — PostgreSQL 17.
- `migrate` — одноразовый запуск `alembic upgrade head`.

Compose ждёт готовности PostgreSQL, применяет миграции и запускает приложение. Для фонового запуска с ожиданием готовности сервисов используйте `docker compose up --build --wait`. Данные PostgreSQL сохраняются в именованном томе `postgres_data`.

Откройте [LifeFlow](http://localhost:8000/app) в браузере. В режиме `dev` кнопка **Посмотреть демо** открывает отдельный демонстрационный аккаунт с синтетическими задачами, целями и операциями. Для своего аккаунта выберите **Создать аккаунт** и задайте пароль длиной от 15 символов.

### Проверка работоспособности

Проверить состояние контейнеров:

```sh
docker compose ps
```

В выводе `app` и `db` должны иметь статус `healthy`. Проверьте приложение и подключение к PostgreSQL:

```powershell
Invoke-RestMethod http://localhost:8000/
Invoke-RestMethod http://localhost:8000/health
```

В macOS, Linux или Git Bash:

```sh
curl -fsS http://localhost:8000/
curl -fsS http://localhost:8000/health
```

Оба запроса возвращают HTTP 200. Тела ответов приведены в разделе [API](#api). При остановке PostgreSQL `/health` возвращает HTTP 503, а `/` продолжает отвечать HTTP 200.

После первого запуска `docker compose exec -T app alembic current` показывает `0005 (head)`. Одноразовый сервис `migrate` завершён с кодом `0` в выводе `docker compose ps -a`.

### Окружения `dev` и `prod`

Корневой пример использует `APP_ENV=dev` и включает демо, Swagger UI (`/docs`), ReDoc (`/redoc`) и схему `/openapi.json`. В режиме `prod` вход использует HTTPS и cookie с флагом `Secure`. Подтверждение email в production включено по умолчанию. При `REQUIRE_EMAIL_CONFIRMATION=false` пользователи сразу создают аккаунт и входят с email как логином и паролем. `GET /health` и `GET /version` работают в обоих режимах.

Для локальной проверки production-конфигурации используйте отдельный Compose-стенд с Caddy. Для проверки подтверждения email и восстановления по письму используйте тестовый SMTP. [Локальный стенд в DEPLOY.md](DEPLOY.md#локальный-стенд)

### Настройка портов

По умолчанию приложение доступно с этого компьютера на `localhost:8000`. PostgreSQL доступна приложению внутри сети Compose на `db:5432`.

Если порт приложения занят, измените `APP_PORT` в `.env`, например:

```env
APP_PORT=8001
```

После изменения конфигурации перезапустите стек:

```sh
docker compose up --wait
```

В запросах и адресе Swagger UI используйте новый порт.

### Просмотр логов и остановка

Просмотр логов всех сервисов:

```sh
docker compose logs -f
```

Остановка контейнеров:

```sh
docker compose down
```

Команда `docker compose down` сохраняет данные PostgreSQL в именованном томе. Для повторной проверки чистого запуска используйте новый проект Compose с отдельным именем и свободным портом. Команда `docker compose down -v` удаляет том и все данные выбранного проекта.

### Локальный запуск без Docker

Для локальной разработки необходимы Python 3.13 и uv.

Установка зависимостей:

```powershell
uv sync --locked
```

Перед запуском задайте `DATABASE_URL` с адресом доступной PostgreSQL. Если база требует пароль, задайте `PGPASSWORD` в окружении процесса. Затем примените миграции и запустите приложение.

```powershell
$env:DATABASE_URL = 'postgresql://localhost:5432/lifeflow'
$env:PGUSER = 'lifeflow'
uv run --locked alembic upgrade head
uv run --locked uvicorn main:app --reload
```

При необходимости укажите `DB_CONNECT_TIMEOUT` (по умолчанию 3 секунды). Приложение читает переменные процесса. Файл `.env` из инструкции Compose при таком запуске автоматически не загружается.

В режиме `dev` документация API доступна на `http://localhost:8000/docs`. Пустой или отсутствующий `DATABASE_URL` останавливает запуск. При заданном адресе и недоступной PostgreSQL `/health` возвращает HTTP 503.

## Развёртывание на сервере

Для продакшена используйте Linux, Docker Compose и домен с публичным DNS. При включённом подтверждении email настройте SMTP с TLS. Скрипт проверяет происхождение трёх образов GHCR по дайджестам перед запуском. Caddy обслуживает HTTPS, PostgreSQL хранит данные в отдельном томе. [Инструкция по развёртыванию и восстановлению](DEPLOY.md)

## Предметная область

- **Задачи.** У задачи есть название, статус `todo`, `in_progress` или `done` и необязательные описание, срок и цель. Доска группирует задачи по статусам. Статус меняется через меню на карточке.
- **Цели.** Для цели нужна хотя бы одна связанная задача. Прогресс — процент выполненных задач. При удалении цели связанные задачи остаются на доске.
- **Финансы.** Для дохода или расхода задайте сумму, валюту, свою категорию и дату. Сводка показывает итоги за выбранный период и остаток за всё время по каждой валюте: RUB, USD, EUR и CNY. Покупку валюты можно отразить расходом в одной валюте и поступлением в другой. Рядом с котировками указаны дата и источник. Приложение запрашивает [XML Банка России](https://www.cbr.ru/development/SXML/), а при недоступности пользуется [Курсами ЦБ РФ в XML и JSON, API](https://www.cbr-xml-daily.ru/). Учёт операций работает независимо от получения курсов.
- **Обзор.** Показывает распределение задач по статусам, ближайшие сроки, прогресс целей и валютные остатки аккаунта.

## API

| Метод и путь | Ответ | Назначение |
|---|---|---|
| `GET /` | `{"message": "Hello World"}` для API-клиента, переход на `/app` для браузера | Проверка доступности приложения и вход в интерфейс |
| `GET /health` | `200` и `{"status": "healthy", "database": "ok"}` или `503` и `{"detail": "Service unavailable"}` | Проверка подключения к PostgreSQL запросом `SELECT 1` |
| `GET /docs` | Swagger UI в `dev`, HTTP 404 в `prod` | [Документация API](http://localhost:8000/docs) и [схема OpenAPI](http://localhost:8000/openapi.json) после запуска в `dev` |
| `GET /version` | `{"version": "0.2.0", "team": "LifeFlow"}` | Информация о версии приложения и команде |
| `GET /app`, `GET /app/config` | HTML рабочего пространства и JSON с флагами `demo_available` и `email_confirmation` соответственно | Интерфейс и его настройки при загрузке |

### Задачи

| Метод и путь | Успешный ответ | Назначение |
|---|---|---|
| `POST /tasks` | `201` и задача | Создать задачу. Статус по умолчанию `todo` |
| `GET /tasks?limit=20&offset=0` | `200` и список | Получить задачи по возрастанию ID. `limit` от 1 до 100, `offset` от 0 |
| `GET /tasks/{id}` | `200` и задача | Прочитать задачу |
| `PUT /tasks/{id}` | `200` и задача | Заменить изменяемые поля. `title` и `status` обязательны. Пропущенные `description` и `due_date` очищаются |
| `PATCH /tasks/{id}/status` | `200` и задача | Изменить статус задачи |
| `DELETE /tasks/{id}` | `204` | Удалить задачу |

### Аккаунты, цели и финансы

| Метод и путь | Назначение |
|---|---|
| `POST /auth/register`, `POST /auth/verify`, `POST /auth/login`, `POST /auth/logout` | Регистрация, подтверждение почты при включённом режиме, вход и выход |
| `GET /auth/me` | Текущий аккаунт |
| `POST /auth/forgot`, `POST /auth/reset`, `POST /auth/password` | Восстановление и смена пароля с отзывом всех сессий |
| `GET /auth/security`, `POST /auth/mfa/setup`, `POST /auth/mfa/enable`, `POST /auth/mfa/login`, `POST /auth/mfa/disable` | Необязательная защита TOTP и одноразовые резервные коды |
| `POST /auth/logout-all`, `DELETE /auth/account` | Завершение всех сеансов и удаление аккаунта после повторного подтверждения |
| `POST /auth/demo` | Создать отдельную сессию с демоданными в `dev` |
| `POST /goals`, `GET /goals` | Создать или получить цели |
| `GET`, `PUT`, `DELETE /goals/{id}` | Прочитать, изменить или удалить цель |
| `POST /finance/transactions`, `GET /finance/transactions` | Создать или получить финансовые операции |
| `GET`, `PUT`, `DELETE /finance/transactions/{id}` | Прочитать, изменить или удалить операцию |
| `GET /finance/summary?start=2026-11-01&end=2026-11-30` | Доходы, расходы и разница за период, а также остаток по каждой валюте |
| `GET /finance/rates` | Официальные курсы USD, EUR и CNY к рублю и дата действия |
| `GET /dashboard` | Сводка своего аккаунта |

Сервер выдаёт cookie после успешной регистрации, входа или запуска демо. В production LifeFlow подтверждение почты отключено, поэтому для регистрации сразу нужен пароль. Если оператор включает подтверждение, регистрация отвечает `202`, а сессия создаётся после проверки токена письма. Для `POST`, `PUT`, `PATCH` и `DELETE` передавайте `X-LifeFlow-Request: 1`. Заголовок `X-LifeFlow-Session` из ответа `GET /auth/me` позволяет при выходе проверить, что сессия браузера за это время не поменялась. Без входа защищённый API возвращает `401`. Ошибки валидации возвращают `400`, а чужой или отсутствующий объект — `404`.

Пример PowerShell для режима `dev`:

```powershell
$apiHeaders = @{ 'X-LifeFlow-Request' = '1' }
Invoke-RestMethod -Uri 'http://localhost:8000/auth/demo' -Method Post `
  -Headers $apiHeaders -SessionVariable lifeflowSession
Invoke-RestMethod -Uri 'http://localhost:8000/tasks' -Method Post `
  -Headers $apiHeaders -WebSession $lifeflowSession `
  -ContentType 'application/json' -Body '{"title":"Prepare the demo","due_date":"2026-12-01"}'
```

Создание задачи возвращает `201`. У новой задачи по умолчанию `status` равен `todo`, а `goal_id` равен `null`.

```json
{
  "title": "Prepare the demo",
  "description": null,
  "due_date": "2026-12-01",
  "id": 7,
  "status": "todo",
  "goal_id": null
}
```

Параметры, схемы запросов и ответов, примеры и коды ошибок доступны в [Swagger UI](http://localhost:8000/docs), [ReDoc](http://localhost:8000/redoc) и [JSON-схеме](http://localhost:8000/openapi.json) после локального запуска в `dev`.

### Интеграционные тесты

Укажите `LIFEFLOW_TEST_DATABASE_URL` в окружении с адресом отдельной тестовой PostgreSQL и ролью с правом создать схему. Тесты применяют миграции к отдельной схеме для каждого сценария и удаляют её после проверки.

```sh
uv sync --locked
uv run --locked python -m pytest -q
```

## Структура окружения

Конфигурация окружения проекта включает:

- `Dockerfile` — сборка образа приложения;
- `compose.yaml` — описание сервисов приложения и базы данных;
- `.dockerignore` — исключение локальных и служебных файлов из контекста сборки;
- `.env.example` — пример переменных окружения;
- `pyproject.toml` — описание зависимостей проекта;
- `uv.lock` — фиксация версий зависимостей;
- `docs/environment-schema.md` — схема окружения проекта.

## Архитектурные решения

| ADR | Статус |
|---|---|
| [001. Стратегия ветвления](docs/adr/001-branching-strategy.md) | Принято |
| [002. Менеджер зависимостей](docs/adr/002-dependency-manager.md) | Принято |
| [003. Конфигурация](docs/adr/003-configuration.md) | Принято |
| [004. CI](docs/adr/004-ci-pipeline.md) | Принято |
| [005. Тестирование и сборка](docs/adr/005-testing-and-build.md) | Принято |
| [006. Развёртывание и наблюдаемость](docs/adr/006-production-environment.md) | В эксплуатации |
