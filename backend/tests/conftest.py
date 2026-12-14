"""Use a disposable PostgreSQL schema. Never connect through the application's DATABASE_URL."""

import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import URL, create_engine, make_url
from sqlalchemy.schema import CreateSchema, DropSchema


@pytest.fixture(scope="session")
def postgres():
    if url := os.getenv("TEST_DATABASE_URL"):
        target = make_url(url)
        if target.get_backend_name() != "postgresql":
            pytest.fail("TEST_DATABASE_URL must point to a PostgreSQL test database")
        yield target.set(drivername="postgresql+psycopg")
        return
    if not shutil.which("initdb") or not shutil.which("pg_ctl") or os.geteuid() == 0:
        pytest.skip("Set TEST_DATABASE_URL or install PostgreSQL and run pytest as a non-root user")

    # A short private socket path also works on macOS. No TCP listener is opened.
    with TemporaryDirectory(prefix="tk-pg-", dir="/tmp") as root:
        data = Path(root) / "data"
        subprocess.run(
            [
                "initdb",
                "-D",
                data,
                "-U",
                "postgres",
                "-E",
                "UTF8",
                "--no-sync",
                "--auth-local=trust",
                "--auth-host=reject",
            ],
            check=True,
        )
        ctl = ["pg_ctl", "-D", data, "-w"]
        subprocess.run(
            [*ctl, "start", "-l", Path(root) / "server.log", "-o", f"-h '' -k {root}"],
            check=True,
        )
        try:
            yield URL.create(
                "postgresql+psycopg", username="postgres", database="postgres", query={"host": root}
            )
        finally:
            subprocess.run([*ctl, "stop", "-m", "fast"], check=True)


@pytest.fixture(scope="session")
def api(postgres, tmp_path_factory):
    if "app.db" in sys.modules:
        pytest.fail("Import app.db only after the test schema is configured")

    schema = f"test_{uuid4().hex}"
    admin = create_engine(postgres)
    with admin.begin() as conn:
        conn.execute(CreateSchema(schema))
    try:
        url = postgres.update_query_dict({"options": f"-csearch_path={schema}"})
        with pytest.MonkeyPatch.context() as env:
            env.setenv("DATABASE_URL", url.render_as_string(hide_password=False))
            env.setenv("STORAGE_DIR", str(tmp_path_factory.mktemp("storage")))
            env.setenv("DEMO_MODE", "true")
            env.setenv("AUTH_MODE", "local")
            env.setenv("DEMO_SEED", "false")
            env.setenv("APP_ORIGIN", "http://localhost:3000")
            from app.db import engine

            try:
                with engine.connect() as conn:
                    assert conn.exec_driver_sql("SELECT current_schema()").scalar_one() == schema
                command.upgrade(Config(Path(__file__).parents[1] / "alembic.ini"), "head")
                from app.main import app

                yield app
            finally:
                engine.dispose()
    finally:
        with admin.begin() as conn:
            conn.execute(DropSchema(schema, cascade=True))
        admin.dispose()


@pytest.fixture
def client(api):
    with TestClient(api, base_url="http://localhost:3000") as test_client:
        yield test_client
