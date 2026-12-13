"""Authenticated retrieval. Queries stay in POST bodies, outside access-log URLs."""

from typing import Annotated, Literal

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, StringConstraints

from app import retrieval
from app.http import Access

router = APIRouter()
Identifier = Annotated[str, StringConstraints(pattern=r"^[^\s/?#\x00]+$", max_length=160)]


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    query: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=500, pattern=r"^[^\x00]+$"
        ),
    ]
    mode: Literal["text", "vector", "hybrid"] = "text"
    scope: Literal["project", "handbook"] = "project"
    handbook_section: (
        Annotated[str, StringConstraints(pattern=r"^[0-9]{1,4}\.[0-9]{1,4}$")] | None
    ) = None
    card_id: Identifier | None = None
    document_version_id: Identifier | None = None
    execution: Identifier | None = None
    answer: bool = True


@router.get("/search/status", operation_id="getSearchStatus")
def search_status(project_id: str, db: Access):
    return retrieval.status(db, project_id)


@router.post("/search", operation_id="searchDocuments")
def search_documents(project_id: str, data: SearchRequest, db: Access):
    result = retrieval.search(db, project_id, **data.model_dump(exclude={"answer"}))
    if data.answer:
        from app import answers

        try:
            answer = answers.synthesize(data.query, result["items"])
            if answer is not None:
                ids = {item["evidence_id"] for item in result["items"]}
                if not set(answer["evidence_ids"]).issubset(ids):
                    raise ValueError
            result["answer"] = answer
        except (OSError, RuntimeError, ValueError, TypeError, KeyError):
            result["answer"] = {
                "status": "unavailable",
                "text": "Не удалось подготовить ответ. Проверьте найденные фрагменты.",
                "evidence_ids": [],
            }
    return result
