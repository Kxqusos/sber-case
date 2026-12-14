import os
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated

from fastapi import Depends
from sqlalchemy import Connection, create_engine

engine = create_engine(
    os.environ["DATABASE_URL"],
    pool_pre_ping=True,
    hide_parameters=True,
    connect_args={"connect_timeout": 4},
)
storage = Path(os.getenv("STORAGE_DIR", "storage")).resolve()
demo_mode = os.getenv("DEMO_MODE", "").lower() == "true"
# Legacy sample records may only be exposed by isolated test fixtures.
demo_seed = False
origins = {
    s.strip() for s in os.getenv("APP_ORIGIN", "http://localhost:3000").split(",") if s.strip()
}


def transaction() -> Iterator[Connection]:
    with engine.begin() as connection:
        yield connection


# Commit before sending the response, including the 202 for a durable import.
DB = Annotated[Connection, Depends(transaction, scope="function")]
