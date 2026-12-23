import logging
import os
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Generator, List, Optional

from fastapi import Depends, FastAPI, HTTPException, Path, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import Column, DateTime, Integer, String, Text, create_engine, func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

# ---------------------------------------------------------------------------
# Logging configuration
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("tasks-api")

# ---------------------------------------------------------------------------
# Database configuration
# ---------------------------------------------------------------------------
DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql+psycopg2://tasks_user:tasks_pass@db:5432/tasks_db",
)

engine = create_engine(DATABASE_URL, pool_pre_ping=True, future=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)


class Base(DeclarativeBase):
    pass


class TaskStatus(str, Enum):
    open = "open"
    in_progress = "in_progress"
    done = "done"


class TaskPriority(str, Enum):
    low = "low"
    medium = "medium"
    high = "high"


class TaskModel(Base):
    __tablename__ = "tasks"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String(120), nullable=False)
    description = Column(Text, nullable=False, default="")
    status = Column(String(20), nullable=False, default=TaskStatus.open.value, index=True)
    priority = Column(String(20), nullable=False, default=TaskPriority.medium.value, index=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )


# ---------------------------------------------------------------------------
# Pydantic schemas
# ---------------------------------------------------------------------------
class TaskCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=120, examples=["Настроить Kubernetes"])
    description: str = Field(default="", max_length=500, examples=["Развернуть сервис в Minikube"])
    status: TaskStatus = Field(default=TaskStatus.open)
    priority: TaskPriority = Field(default=TaskPriority.medium)

    @field_validator("title")
    @classmethod
    def strip_and_check_title(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("title must not be empty or whitespace only")
        return cleaned

    @field_validator("description")
    @classmethod
    def strip_description(cls, value: str) -> str:
        return value.strip()


class TaskUpdate(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=120)
    description: Optional[str] = Field(default=None, max_length=500)
    status: Optional[TaskStatus] = Field(default=None)
    priority: Optional[TaskPriority] = Field(default=None)

    @field_validator("title")
    @classmethod
    def strip_and_check_title(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("title must not be empty or whitespace only")
        return cleaned


class TaskResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    description: str
    status: TaskStatus
    priority: TaskPriority
    created_at: datetime
    updated_at: datetime


class TaskListResponse(BaseModel):
    total: int
    limit: int
    offset: int
    items: List[TaskResponse]


# ---------------------------------------------------------------------------
# Prometheus metrics
# ---------------------------------------------------------------------------
HTTP_REQUESTS_TOTAL = Counter(
    "tasks_http_requests_total",
    "Total HTTP requests handled by tasks-api",
    ["method", "path", "status"],
)
HTTP_REQUEST_DURATION = Histogram(
    "tasks_http_request_duration_seconds",
    "HTTP request latency in seconds",
    ["method", "path"],
)
TASKS_DB_TOTAL_COUNT = Gauge(
    "tasks_db_total_count",
    "Current total number of tasks stored in PostgreSQL",
)


# ---------------------------------------------------------------------------
# DB initialization & seed
# ---------------------------------------------------------------------------
def init_db() -> None:
    max_attempts = 15
    for attempt in range(1, max_attempts + 1):
        try:
            Base.metadata.create_all(bind=engine)
            with SessionLocal() as session:
                count = session.scalar(select(func.count(TaskModel.id))) or 0
                if count == 0:
                    seed_tasks = [
                        TaskModel(
                            title="Спроектировать RESTful API",
                            description="Реализовать CRUD-эндпоинты и валидацию в FastAPI (ЛР 13).",
                            status=TaskStatus.done.value,
                            priority=TaskPriority.high.value,
                        ),
                        TaskModel(
                            title="Развернуть микросервис в Minikube",
                            description="Подготовить Deployment, Service, Prometheus и Grafana (ЛР 14).",
                            status=TaskStatus.in_progress.value,
                            priority=TaskPriority.high.value,
                        ),
                    ]
                    session.add_all(seed_tasks)
                    session.commit()
                    logger.info("Seeded %d initial tasks into PostgreSQL", len(seed_tasks))
                TASKS_DB_TOTAL_COUNT.set(session.scalar(select(func.count(TaskModel.id))) or 0)
            logger.info("Database initialization succeeded on attempt %d", attempt)
            return
        except SQLAlchemyError as exc:
            logger.warning("Database not ready (attempt %d/%d): %s", attempt, max_attempts, exc)
            time.sleep(2)
    logger.error("Could not connect to database after %d attempts", max_attempts)


@asynccontextmanager
async def lifespan(_: FastAPI):
    logger.info("Starting 8k31-09-konstantinov tasks-api microservice")
    init_db()
    yield
    logger.info("Shutting down tasks-api microservice")


# ---------------------------------------------------------------------------
# FastAPI app
# ---------------------------------------------------------------------------
app = FastAPI(
    title="Tasks Microservice (ЛР 13 / ЛР 14)",
    description="RESTful API микросервис управления задачами на FastAPI + PostgreSQL (студент 8К31, №09 Константинов М.В.)",
    version="1.0.0",
    lifespan=lifespan,
)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Middleware for request logging & Prometheus metrics
# ---------------------------------------------------------------------------
@app.middleware("http")
async def log_and_measure_requests(request: Request, call_next):
    start = time.perf_counter()
    path = request.url.path
    method = request.method
    status_code = 500
    try:
        response = await call_next(request)
        status_code = response.status_code
        return response
    finally:
        elapsed = time.perf_counter() - start
        # Normalize dynamic task ID paths for clean metric cardinality
        metric_path = "/api/v1/tasks/{task_id}" if path.startswith("/api/v1/tasks/") else path
        HTTP_REQUESTS_TOTAL.labels(method=method, path=metric_path, status=str(status_code)).inc()
        HTTP_REQUEST_DURATION.labels(method=method, path=metric_path).observe(elapsed)
        logger.info("%s %s -> %d (%.3f s) client=%s", method, path, status_code, elapsed, request.client.host if request.client else "-")


# ---------------------------------------------------------------------------
# Structured error handlers
# ---------------------------------------------------------------------------
def error_payload(error: str, message: str, details: Any = None) -> dict:
    payload: dict = {"error": error, "message": message}
    if details is not None:
        payload["details"] = details
    return payload


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    clean_errors = [
        {"loc": list(err.get("loc", [])), "msg": err.get("msg", ""), "type": err.get("type", "")}
        for err in exc.errors()
    ]
    logger.warning("Validation error on %s %s: %s", request.method, request.url.path, clean_errors)
    return JSONResponse(
        status_code=422,
        content=error_payload("validation_error", "Некорректные данные в запросе", clean_errors),
    )


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    logger.warning("HTTP error %d on %s %s: %s", exc.status_code, request.method, request.url.path, exc.detail)
    return JSONResponse(
        status_code=exc.status_code,
        content=error_payload("http_error", str(exc.detail)),
    )


@app.exception_handler(SQLAlchemyError)
async def sqlalchemy_exception_handler(request: Request, exc: SQLAlchemyError):
    logger.error("Database error on %s %s: %s", request.method, request.url.path, exc)
    return JSONResponse(
        status_code=503,
        content=error_payload("database_error", "Ошибка взаимодействия с базой данных PostgreSQL"),
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    logger.exception("Unhandled error on %s %s: %s", request.method, request.url.path, exc)
    return JSONResponse(
        status_code=500,
        content=error_payload("internal_error", "Внутренняя ошибка сервера"),
    )


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------
@app.get("/", tags=["meta"])
def root():
    return {
        "service": "tasks-api",
        "student": "8k31-09-konstantinov",
        "version": "1.0.0",
        "docs": "/docs",
        "health": "/health",
        "metrics": "/metrics",
        "endpoints": [
            "GET /api/v1/tasks",
            "GET /api/v1/tasks/{task_id}",
            "POST /api/v1/tasks",
            "PATCH /api/v1/tasks/{task_id}",
            "DELETE /api/v1/tasks/{task_id}",
        ],
    }


@app.get("/health", tags=["meta"])
def health(db: Session = Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
        count = db.scalar(select(func.count(TaskModel.id))) or 0
        TASKS_DB_TOTAL_COUNT.set(count)
        return {
            "status": "ok",
            "database": "connected",
            "tasks_count": count,
            "student": "8k31-09-konstantinov",
            "version": "1.0.0",
        }
    except SQLAlchemyError as exc:
        logger.error("Health check DB failure: %s", exc)
        return JSONResponse(
            status_code=503,
            content=error_payload("service_unavailable", "База данных PostgreSQL недоступна"),
        )


@app.get("/metrics", tags=["meta"])
def metrics():
    try:
        with SessionLocal() as session:
            count = session.scalar(select(func.count(TaskModel.id))) or 0
            TASKS_DB_TOTAL_COUNT.set(count)
    except SQLAlchemyError:
        pass
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/api/v1/tasks", response_model=TaskListResponse, tags=["tasks"])
def list_tasks(
    status: Optional[TaskStatus] = Query(default=None, description="Фильтр по статусу"),
    priority: Optional[TaskPriority] = Query(default=None, description="Фильтр по приоритету"),
    limit: int = Query(default=20, ge=1, le=100, description="Максимум записей"),
    offset: int = Query(default=0, ge=0, description="Смещение выборки"),
    db: Session = Depends(get_db),
):
    stmt = select(TaskModel)
    count_stmt = select(func.count(TaskModel.id))
    if status is not None:
        stmt = stmt.where(TaskModel.status == status.value)
        count_stmt = count_stmt.where(TaskModel.status == status.value)
    if priority is not None:
        stmt = stmt.where(TaskModel.priority == priority.value)
        count_stmt = count_stmt.where(TaskModel.priority == priority.value)

    total = db.scalar(count_stmt) or 0
    rows = db.scalars(stmt.order_by(TaskModel.id.asc()).limit(limit).offset(offset)).all()
    return TaskListResponse(total=total, limit=limit, offset=offset, items=rows)


@app.get("/api/v1/tasks/{task_id}", response_model=TaskResponse, tags=["tasks"])
def get_task(
    task_id: int = Path(..., ge=1, description="Идентификатор задачи (>= 1)"),
    db: Session = Depends(get_db),
):
    task = db.get(TaskModel, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"Задача с id={task_id} не найдена")
    return task


@app.post("/api/v1/tasks", response_model=TaskResponse, status_code=201, tags=["tasks"])
def create_task(payload: TaskCreate, db: Session = Depends(get_db)):
    task = TaskModel(
        title=payload.title,
        description=payload.description,
        status=payload.status.value,
        priority=payload.priority.value,
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    TASKS_DB_TOTAL_COUNT.set(db.scalar(select(func.count(TaskModel.id))) or 0)
    logger.info("Created task id=%d title=%r", task.id, task.title)
    return task


@app.patch("/api/v1/tasks/{task_id}", response_model=TaskResponse, tags=["tasks"])
def update_task(
    payload: TaskUpdate,
    task_id: int = Path(..., ge=1, description="Идентификатор задачи (>= 1)"),
    db: Session = Depends(get_db),
):
    updates = payload.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(status_code=400, detail="Тело PATCH-запроса не содержит полей для обновления")

    task = db.get(TaskModel, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"Задача с id={task_id} не найдена")

    for field, value in updates.items():
        if value is None:
            raise HTTPException(status_code=400, detail=f"Поле '{field}' не может быть null")
        setattr(task, field, value.value if isinstance(value, Enum) else value)

    task.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(task)
    logger.info("Updated task id=%d fields=%s", task.id, list(updates.keys()))
    return task


@app.delete("/api/v1/tasks/{task_id}", tags=["tasks"])
def delete_task(
    task_id: int = Path(..., ge=1, description="Идентификатор задачи (>= 1)"),
    db: Session = Depends(get_db),
):
    task = db.get(TaskModel, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"Задача с id={task_id} не найдена")

    db.delete(task)
    db.commit()
    TASKS_DB_TOTAL_COUNT.set(db.scalar(select(func.count(TaskModel.id))) or 0)
    logger.info("Deleted task id=%d", task_id)
    return {"deleted": True, "id": task_id, "message": f"Задача с id={task_id} успешно удалена"}
