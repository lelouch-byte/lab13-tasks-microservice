# lab13-tasks-microservice (ЛР 13 / ЛР 14)

RESTful микросервис управления задачами на **FastAPI + PostgreSQL 16**, упакованный с **multi-stage Dockerfile** и **Docker Compose**.

Студент: **Константинов Максим Викторович** (`8К31`, №09, `8k31-09-konstantinov`).

## Эндпоинты
- `GET /health` — проверка сервиса и подключения к PostgreSQL (`200` / `503`)
- `GET /metrics` — метрики Prometheus (`tasks_http_requests_total`, `tasks_http_request_duration_seconds`, `tasks_db_total_count`)
- `GET /api/v1/tasks` — список задач (фильтры `?status=`, `?priority=`, пагинация `?limit=`, `?offset=`)
- `GET /api/v1/tasks/{task_id}` — получить задачу по ID (`200` / `404` / `422`)
- `POST /api/v1/tasks` — создать задачу (`201` / `422`)
- `PATCH /api/v1/tasks/{task_id}` — обновить задачу (`200` / `400` / `404` / `422`)
- `DELETE /api/v1/tasks/{task_id}` — удалить задачу (`200` / `404`)
- `GET /docs` — интерактивный Swagger UI

## Запуск через Docker Compose
```bash
docker compose up -d --build
docker compose ps
```

## Проверка в Postman
Импортируйте файл `postman/lab13_tasks_api.postman_collection.json` и при необходимости измените переменную `baseUrl`.

## Деплой в Kubernetes (ЛР 14)
Манифесты размещены в `k8s/` (Postgres + API + мониторинг Prometheus/Grafana). Пример CI/CD — в `.gitlab-ci.yml`.
