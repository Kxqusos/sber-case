# /// script
# requires-python = ">=3.13"
# dependencies = ["httpx==0.28.1", "jsonschema==4.26.0", "pypdf==7.1.1", "pyyaml==6.0.3"]
# ///
"""Проверка демостенда через Next.js. Оставляет один учебный PDF и черновик."""

import argparse
import time
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import httpx
import yaml
from jsonschema import Draft202012Validator
from pypdf import PdfWriter

API = "/api/v1"
SPEC = Path(__file__).resolve().parents[1] / "openapi.yaml"


def check(condition: object, message: str) -> None:
    if not condition:
        raise SystemExit(message)


def run(client: httpx.Client) -> None:
    components = yaml.safe_load(SPEC.read_text(encoding="utf-8"))["components"]

    def body(response: httpx.Response, schema: str, expected: int = 200) -> dict:
        check(
            response.status_code == expected,
            f"{schema} — HTTP {response.status_code}, ожидался {expected}",
        )
        check(
            "application/json" in response.headers.get("content-type", ""),
            f"{schema} — ожидался JSON",
        )
        data = response.json()
        validator = Draft202012Validator(
            {"components": components, "$ref": f"#/components/schemas/{schema}"}
        )
        error = next(validator.iter_errors(data), None)
        if error:
            raise SystemExit(f"{schema} — нарушено правило {error.validator} в {error.json_path}")
        return data

    user = body(client.post(f"{API}/demo/session"), "User")
    check(body(client.get(f"{API}/me"), "User") == user, "Сессия не сохранилась")
    projects = body(client.get(f"{API}/projects"), "ProjectPage")["items"]
    check(projects, "Нет учебного проекта")
    project = f"{API}/projects/{projects[0]['id']}"
    cards = f"{project}/cards"
    body(client.get(cards), "CardSummaryPage")

    pdf = PdfWriter()
    pdf.add_blank_page(width=595, height=842)
    stream = BytesIO()
    pdf.write(stream)
    upload = client.post(
        f"{project}/documents",
        headers={"Idempotency-Key": str(uuid4())},
        data={"kind": "drawing"},
        files={"file": ("smoke.pdf", stream.getvalue(), "application/pdf")},
    )
    accepted = body(upload, "ImportAccepted", 202)
    location = upload.headers.get("location")
    check(location == f"{project}/jobs/{accepted['job_id']}", "Неверный Location задания")
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        job = body(client.get(location), "Job")
        check(job["id"] == accepted["job_id"] and job["type"] == "import", "Получено чужое задание")
        if job["status"] == "succeeded":
            break
        check(job["status"] not in {"failed", "cancelled"}, "Сбой импорта PDF")
        time.sleep(0.4)
    else:
        raise SystemExit("За 30 секунд задание не завершилось. Проверьте worker.")

    version_id = accepted["document_version_id"]
    version = f"{project}/document-versions/{version_id}"
    preview = client.get(f"{version}/preview")
    check(
        preview.status_code == 200 and preview.headers.get("x-page-count") == "1",
        "Ошибка числа листов",
    )
    check(preview.content.startswith(b"\x89PNG\r\n\x1a\n"), "Превью не в формате PNG")
    content = client.get(f"{version}/content")
    check(
        content.status_code == 200 and content.content == stream.getvalue(),
        "Исходный PDF не совпал",
    )

    name = f"Тест {uuid4().hex[:12]}"
    draft = {"name": name, "drawing_version_id": version_id, "execution": "00", "figure": "1"}
    headers = {"Idempotency-Key": str(uuid4())}
    created = client.post(cards, headers=headers, json=draft)
    card = body(created, "CardCreated", 201)
    replay = body(client.post(cards, headers=headers, json=draft), "CardCreated", 201)
    check(replay == card, "Повтор команды создал другую карточку")
    filters = {"q": name, "stage": "draft", "author_id": user["id"]}
    matches = body(client.get(cards, params=filters), "CardSummaryPage")["items"]
    check([item["id"] for item in matches] == [card["id"]], "Ошибка поиска черновика")

    detail = f"{cards}/{card['id']}"
    current = client.get(detail)
    data = body(current, "Card")
    check(all(data[k] == v for k, v in draft.items()), "Поля черновика не сохранились")
    etag = current.headers.get("etag")
    check(etag and etag == created.headers.get("etag"), "Неверная метка версии черновика")
    headers = {"If-Match": etag, "Idempotency-Key": str(uuid4())}
    patch = {"name": f"{name} v2"}
    updated = client.patch(detail, headers=headers, json=patch)
    changed = body(updated, "Card")
    check(
        changed["name"] == patch["name"] and changed["version"] == data["version"] + 1,
        "Ошибка PATCH",
    )
    check(updated.headers.get("etag") not in {None, etag}, "Метка версии не обновилась")
    headers["Idempotency-Key"] = str(uuid4())
    stale = client.patch(detail, headers=headers, json={"name": name})
    body(stale, "ApiError", 412)
    check(body(client.get(detail), "Card") == changed, "Устаревшая запись изменила карточку")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base-url", default="http://localhost:3000", help="Адрес интерфейса без /api/v1"
    )
    origin = parser.parse_args().base_url.rstrip("/")
    with httpx.Client(
        base_url=origin, headers={"Origin": origin}, trust_env=False, timeout=15
    ) as client:
        run(client)
    print("OK — сессия, реестр, импорт и превью PDF, черновик, повтор команды и защита версии.")
