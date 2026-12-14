from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import APIRouter, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException

from app import (
    auth,
    cards,
    documents,
    engineering_routes,
    evidence,
    inventory,
    pages,
    process_plan,
    reports,
    review,
    route_tools,
    rules,
    search,
    time_standards,
)
from app.db import DB, demo_seed, engine, origins, storage
from app.demo import seed
from app.http import (
    PROJECT,
    Access,
    Limit,
    Problem,
    current_user,
    fingerprint,
    missing,
    paginate,
    utc,
)
from app.pdf import MAX_BYTES


@asynccontextmanager
async def lifespan(app: FastAPI):
    storage.mkdir(mode=0o700, parents=True, exist_ok=True)
    if demo_seed:
        seed()
    yield
    engine.dispose()


app = FastAPI(
    title="ТехКонтроль", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
)
api = APIRouter(prefix="/api/v1")
project = APIRouter(prefix="/projects/{project_id}")


def error(request: Request, exc: Problem):
    return JSONResponse(
        {
            "error": {
                "code": exc.code,
                "message": exc.message,
                "request_id": request.state.request_id,
                "retryable": exc.status == 503,
            }
        },
        exc.status,
    )


app.add_exception_handler(Problem, error)


@app.exception_handler(HTTPException)
async def http_error(request, exc):
    if exc.status_code == 404:
        return error(request, missing())
    return error(
        request, Problem(exc.status_code, "invalid_request", "Проверьте параметры запроса.")
    )


@app.exception_handler(RequestValidationError)
async def validation(request, exc):
    return error(request, Problem(422, "invalid_field", "Проверьте заполнение обязательных полей."))


@app.exception_handler(SQLAlchemyError)
@app.exception_handler(OSError)
async def unavailable(request, exc):
    return error(request, Problem(503, "dependency_unavailable", "Хранилище временно недоступно."))


@app.middleware("http")
async def request_policy(request: Request, call_next):
    request.state.request_id = uuid4().hex
    write = request.method not in ("GET", "HEAD", "OPTIONS")
    size = request.headers.get("content-length", "0")
    if write and request.headers.get("origin") not in origins:
        response = error(request, Problem(403, "forbidden", "Источник запроса не разрешён."))
    elif not size.isdecimal() or len(size) > 12 or int(size) > MAX_BYTES + 65536:
        response = error(
            request, Problem(413, "file_too_large", "Выберите файл размером до 50 МБ.")
        )
    else:
        response = await call_next(request)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Request-ID"] = request.state.request_id
    return response


@app.get("/health/live")
def live():
    return {"status": "ok"}


@app.get("/health/ready")
def ready(db: DB):
    db.execute(text("SELECT 1 FROM jobs LIMIT 1"))
    if not storage.is_dir():
        raise OSError
    return {"status": "ok"}


api.include_router(auth.router)


@api.get("/me", operation_id="getCurrentUser")
def me(db: Access):
    return current_user()


@api.get("/projects", operation_id="listProjects")
def projects(db: Access, limit: Limit = 25):
    return {"items": [PROJECT], "next_cursor": None}


@project.get("", operation_id="getProject")
def current_project(project_id: str, db: Access):
    return PROJECT


@project.get("/members", operation_id="listMembers")
def members(project_id: str, db: Access, limit: Limit = 25, cursor: str | None = None):
    """Only public identity fields are visible to other project participants."""

    def present(row):
        user = {"id": row["id"], "display_name": row["display_name"]}
        stamp = utc(row["updated_at"])
        return {
            "user": user,
            "roles": PROJECT["roles"],
            "can_issue": False,
            "etag": '"' + fingerprint([user, stamp]) + '"',
            "updated_at": stamp,
        }

    if auth.mode == "local":
        source = "SELECT CAST(:id AS text) AS id, CAST(:display_name AS text) AS display_name, CAST(:stamp AS timestamptz) AS updated_at"
        params = {**current_user(), "stamp": PROJECT["updated_at"]}
    else:
        source = "SELECT id,display_name,updated_at FROM accounts WHERE active"
        params = {}
    return paginate(db, source, params, limit, cursor, present)


project.include_router(inventory.router)
project.include_router(process_plan.router)
project.include_router(route_tools.router)
project.include_router(engineering_routes.router)
project.include_router(evidence.router)
project.include_router(pages.router)
project.include_router(reports.router)
project.include_router(rules.router)
project.include_router(search.router)
project.include_router(time_standards.router)
project.include_router(review.router)
project.include_router(documents.router)
project.include_router(cards.router)
api.include_router(project)
app.include_router(api)
