# /// script
# requires-python = ">=3.13"
# dependencies = ["httpx==0.28.1", "jsonschema==4.26.0", "pypdf==7.1.1", "pyyaml==6.0.3"]
# ///
"""Проверка через Next.js. Запускать только на временной базе с тестовым PDF."""

import argparse
import hashlib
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
            raise SystemExit(
                f"{schema} — нарушено правило {error.validator} в {error.json_path}"
            )
        return data

    user = body(client.post(f"{API}/demo/session"), "User")
    check(body(client.get(f"{API}/me"), "User") == user, "Сессия не сохранилась")
    projects = body(client.get(f"{API}/projects"), "ProjectPage")["items"]
    check(projects, "Нет доступного проекта")
    project = f"{API}/projects/{projects[0]['id']}"
    cards = f"{project}/cards"
    body(client.get(cards), "CardSummaryPage")
    profiles = body(client.get(f"{project}/rulesets"), "RulesetPage")["items"]
    check(profiles and profiles[0]["rules"], "Нет профиля проверок")
    body(client.get(f"{project}/search/status"), "SearchStatus")
    methods = body(
        client.post(
            f"{project}/search",
            json={"query": "припуск", "scope": "handbook", "answer": False},
        ),
        "SearchResult",
    )
    check(
        all(
            item["kind"] == "handbook" and item["address"]["type"] == "djvu"
            for item in methods["items"]
        ),
        "В поиске по методикам появились фрагменты других источников",
    )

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
    check(
        location == f"{project}/jobs/{accepted['job_id']}", "Неверный Location задания"
    )
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        job = body(client.get(location), "Job")
        check(
            job["id"] == accepted["job_id"] and job["type"] == "import",
            "Получено чужое задание",
        )
        if job["status"] == "succeeded":
            break
        check(job["status"] not in {"failed", "cancelled"}, "Сбой импорта PDF")
        time.sleep(0.4)
    else:
        raise SystemExit("За 30 секунд задание не завершилось. Проверьте worker.")

    version_id = accepted["document_version_id"]
    version = f"{project}/document-versions/{version_id}"
    layout = body(client.get(f"{version}/layout"), "DrawingLayout")
    check(
        layout["kind"] == "unknown"
        and not layout["variants"]
        and not layout["callouts"],
        "На пустом листе появились вымышленные выноски или исполнения",
    )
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
    sheet = client.get(f"{version}/pages/1")
    check(
        sheet.status_code == 200 and sheet.headers.get("x-filename") == "smoke.pdf",
        "Ошибка листа",
    )
    check(
        sheet.content.startswith(b"\x89PNG") and sheet.headers["x-page-count"] == "1",
        "Нет листа",
    )
    body(client.get(f"{version}/pages/2"), "ApiError", 404)

    name = f"Тест {uuid4().hex[:12]}"
    draft = {
        "name": name,
        "drawing_version_id": version_id,
        "batch_size": 25,
        "execution": "00",
        "figure": "1",
    }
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
    check(
        etag and etag == created.headers.get("etag"), "Неверная метка версии черновика"
    )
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
    check(
        body(client.get(detail), "Card") == changed,
        "Устаревшая запись изменила карточку",
    )

    # Exercise the manual path in CI. It needs no inference host, secret or real drawing.
    def write_headers() -> dict:
        return {
            "Idempotency-Key": str(uuid4()),
            "If-Match": client.get(detail).headers["etag"],
        }

    def wait_for(response: httpx.Response, kind: str) -> dict:
        task = body(response, "CardJobAccepted", 202)
        path = response.headers["location"]
        check(path == f"{project}/jobs/{task['job_id']}", "Неверная ссылка на задание")
        for _ in range(75):
            job = body(client.get(path), "Job")
            check(job["type"] == kind, "Неверный тип задания")
            if job["status"] == "succeeded":
                return job["result"]
            check(
                job["status"] not in {"failed", "cancelled"}, f"Ошибка задания {kind}"
            )
            time.sleep(0.4)
        raise SystemExit(f"Превышено время ожидания {kind}")

    manual = body(
        client.post(f"{detail}/manual-review", headers=write_headers()), "Card"
    )
    check(manual["stage"] == "review", "Не открыт ручной режим")
    region = {"type": "pdf", "page": 1, "bbox": [0.2, 0.1, 0.4, 0.3]}
    evidence = body(
        client.post(
            f"{version}/evidence",
            headers={"Idempotency-Key": str(uuid4())},
            json={"address": region, "execution": "00", "figure": "1"},
        ),
        "Evidence",
        201,
    )
    crop = client.get(f"{project}/evidence/{evidence['id']}/image")
    check(
        crop.status_code == 200 and crop.content.startswith(b"\x89PNG"),
        "Ошибка фрагмента",
    )
    change = {
        "field": "length",
        "action": "correct",
        "reason": "Синтетический тест",
        "value": "12.5",
        "lower": "-0.2",
        "unit": "mm",
        "evidence_ids": [evidence["id"]],
    }
    wait_for(
        client.post(
            f"{detail}/decisions", headers=write_headers(), json={"items": [change]}
        ),
        "check",
    )
    reviewed = body(client.get(detail), "Card")
    checks = body(client.get(f"{detail}/checks"), "CheckRunPage")["items"]
    check(
        reviewed["ruleset_id"] == profiles[0]["id"] == checks[0]["ruleset_id"]
        and any(r.get("rule_code") for r in checks[0]["results"]),
        "Сверка не связана с правилами",
    )
    plan = body(client.get(f"{detail}/process-plan"), "ProcessPlan")
    suggestions = body(
        client.get(f"{detail}/process-plan/engineering/suggestions", params={"version": plan["version"]}),
        "EngineeringSuggestions",
    )
    check(not suggestions["suggestions"], "На пустом листе появились переходы")
    check(
        plan["version"] == reviewed["version"]
        and plan["batch_size"] == 25
        and plan["part_kind"] == "unknown"
        and not plan["operations"]
        and plan["warnings"],
        "По пустому листу нельзя назначать операции",
    )
    proposal = body(
        client.post(f"{detail}/process-plan/proposal", json={"version": plan["version"]}),
        "PlanProposal",
    )
    check(
        proposal["status"] == "insufficient" and not proposal["steps"] and not proposal["blank"],
        "Нет данных для выбора заготовки или операций",
    )
    body(client.get(f"{version}/equipment-review"), "ApiError", 404)
    step = {
        "id": "manual-" + uuid4().hex,
        "kind": "inspection",
        "title": "Сверка размера",
        "surface": "Торец",
        "description": "Сопоставить результаты измерений с выбранным листом.",
        "machine_evidence_id": None,
    }
    plan_url = f"{detail}/process-plan"
    body(
        client.post(
            plan_url + "/tools/search",
            json={
                "version": plan["version"],
                "kind": "drill",
                "operation_kind": "drilling",
                "quantity": "2",
                "unit": "pcs",
                "diameter_mm": "5",
            },
        ),
        "ApiError",
        422,
    )
    inputs = {
        "diameter_mm": "10",
        "length_mm": "18",
        "approach_mm": "2",
        "overrun_mm": "0",
        "count": 4,
        "feed_mm_rev": "0.1",
        "base_speed_m_min": "25",
        "factors": [
            {"target": "speed", "name": "Условная поправка", "value": "0.8", "source": "Пример М-02"}
        ],
        "selected_rpm": "600",
        "machine_source": "Пример М-02",
        "geometry_source": "Пример М-02",
        "regime_source": "Пример М-02",
    }
    preview = body(
        client.post(
            plan_url + "/calculation",
            json={"version": plan["version"], "kind": "drilling", "inputs": inputs},
        ),
        "MachiningPreview",
    )
    check(
        preview["calculation"]["time_min"] == "1.333333"
        and preview["calculation"]["estimate"]["value"] == "0.0936",
        "Расчёт рабочих ходов или оценка одного отверстия не совпали с примером М-02",
    )
    drilling = dict(
        step, id="manual-" + uuid4().hex, kind="drilling", title="Сверление",
        surface="Четыре отверстия", description="Проверка расчёта М-02.", calculation=inputs,
    )
    edit_headers = write_headers()
    edit = {"operations": [step, drilling], "equipment_version_id": plan["equipment_version_id"]}
    edited = body(client.put(plan_url, headers=edit_headers, json=edit), "Card")
    manual = body(client.get(plan_url), "ProcessPlan")
    check(
        manual["edited"]
        and manual["operations"][0]["origin"] == "manual"
        and manual["operations"][0]["tools"] == []
        and manual["operations"][1]["calculation"] == preview["calculation"]
        and edited["plan_edit"]["operations"][0]["id"] == step["id"]
        and edited["input_version"] == reviewed["input_version"],
        "Правка маршрута изменила исходные данные",
    )
    standards = body(client.get(f"{project}/time-standards"), "TimeStandardList")
    check(any(row["page"] == 214 for row in standards["items"]), "Нет норм из пособия")
    check(not any(item["example"] for item in standards["items"]), "В справочнике есть условные значения")
    rows = []
    # Inputs belong solely to this disposable smoke test, never to the shared catalogue.
    for operation in manual["operations"]:
        values = [("auxiliary", "0.5", "min"), ("service_rest", "8", "percent"),
                  ("setup_total", "10", "min")]
        if not operation.get("calculation"):
            values.insert(0, ("basic", "1", "min"))
        rows.append({
            "id": operation["id"],
            "items": [
                {"quantity": 1, "manual": {
                    "category": category, "label": "Проверка " + category, "value": value,
                    "unit": unit, "source": "Одноразовый сценарий проверки",
                }}
                for category, value, unit in values
            ],
        })
    timing = {"version": manual["version"], "equipment_version_id": manual["equipment_version_id"], "operations": rows}
    suggestions = body(client.post(plan_url + "/timing/suggestions", json={
        "version": manual["version"], "equipment_version_id": manual["equipment_version_id"],
        "operation_id": drilling["id"],
    }), "TimingSuggestions")
    check(suggestions["basic_source"] == "calculation" and suggestions["basic_min"] == "1.333333",
          "Не удалось взять основное время из режимов операции")
    study = body(client.post(plan_url + "/timing/preview", json=timing), "TimingPreview")
    check(
        study["time_summary"]["batch_min"] == "110"
        and not study["time_summary"]["example"] and study["time_summary"]["complete"],
        "Тпз должно учитываться один раз на операцию для всей партии",
    )
    timed = body(client.put(plan_url + "/timing", headers=write_headers(), json=timing), "Card")
    check(
        timed["plan_edit"]["time_summary"] == study["time_summary"]
        and body(client.get(plan_url), "ProcessPlan")["operations"][1]["timing"]["from_calculation"],
        "Не сохранены нормы или связь с расчётом режимов",
    )
    source = "Одноразовый сценарий проверки"
    engineering = {
        "version": timed["version"], "equipment_version_id": manual["equipment_version_id"],
        "inputs": {
            "blank": {"shape": "block", "material": "Сталь", "density_kg_m3": "7850",
                      "length_mm": "50", "width_mm": "50", "height_mm": "20", "source": source},
            "surfaces": [{
                "id": "hole", "name": "Отверстие", "kind": "inner", "axis": "local",
                "nominal_mm": "10", "lower_mm": "0", "upper_mm": "0", "source": source,
                "evidence_id": evidence["id"],
            }],
            "operations": [
                {"id": step["id"], "shop": "2", "station": "1", "code": "0100", "transitions": []},
                {"id": drilling["id"], "shop": "2", "station": "1", "code": "0200", "transitions": [
                    {"id": "drill", "title": "Сверлить", "setup": "А", "method": "drilling",
                     "surface_id": "hole",
                     "allowance": {"per_side_mm": "5", "lower_mm": "0", "upper_mm": "0", "source": source},
                     "mode": {"diameter_mm": "10", "length_mm": "18", "approach_mm": "2", "overrun_mm": "0",
                              "count": 4, "speed_m_min": "20", "feed_mm_rev": "0.1",
                              "selected_rpm": "600", "source": source}}
                ]},
            ],
        },
    }
    work = body(client.post(plan_url + "/engineering/preview", json=engineering), "EngineeringStudy")
    check(work["blank"]["mass_kg"] == "0.3925" and not work["complete"],
          "Не совпала масса заготовки или не обнаружены пропуски")
    saved = body(client.put(plan_url + "/engineering", headers=write_headers(), json=engineering), "Card")
    checked = body(client.get(plan_url), "ProcessPlan")
    check(checked["engineering"] == work and not checked["route_check"]["complete"]
          and checked["operations"][1]["transition_time_min"] == "1.333333",
          "Расчёт переходов не соответствует сохранённому маршруту")
    sheet = client.get(plan_url + "/route-card.pdf", params={"version": saved["version"]})
    check(sheet.content.startswith(b"%PDF") and "no-store" in sheet.headers["cache-control"],
          "Черновик маршрутной карты недоступен")
    cleared = body(
        client.put(
            plan_url,
            headers=write_headers(),
            json={"operations": None, "equipment_version_id": None},
        ),
        "Card",
    )
    check(
        cleared["plan_edit"] is None
        and body(client.put(plan_url, headers=edit_headers, json=edit), "Card") == edited
        and not body(client.get(plan_url), "ProcessPlan")["edited"],
        "Повтор команды затёр более свежую версию маршрута",
    )
    result = body(
        client.post(
            f"{project}/search",
            json={
                "query": "Обозначение",
                "card_id": card["id"],
                "document_version_id": version_id,
                "mode": "hybrid",
            },
        ),
        "SearchResult",
    )
    check(
        not result["items"] and result["answer"]["status"] == "insufficient",
        "Для пустого листа нельзя придумывать ответ",
    )
    length = next(f for f in reviewed["fields"] if f["field"] == "length")
    check(
        length["confirmed"] and length["accepted"]["value"] == "12.5",
        "Решение не сохранено",
    )
    result = wait_for(
        client.post(
            f"{detail}/reports", headers=write_headers(), json={"mode": "draft"}
        ),
        "report",
    )
    draft = body(client.get(f"{detail}/reports"), "ReportPage")["items"][0]
    check(
        draft["mode"] == "draft" and draft["id"] == result["report_id"],
        "Ошибка статуса PDF",
    )
    check(
        draft["content_url"] == f"{detail}/reports/{draft['id']}/content",
        "Ошибка ссылки на PDF",
    )
    pdf = client.get(draft["content_url"])
    check(
        pdf.status_code == 200 and pdf.content.startswith(b"%PDF-"),
        "Ошибка скачивания PDF",
    )
    check(
        hashlib.sha256(pdf.content).hexdigest() == draft["sha256"],
        "Неверный хеш черновика",
    )
    body(client.get(f"{detail}/history"), "HistoryEventPage")
    check(
        body(client.get(detail), "Card")["stage"] == "review", "Черновик изменил стадию"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base-url",
        default="http://localhost:3000",
        help="Адрес интерфейса без /api/v1",
    )
    origin = parser.parse_args().base_url.rstrip("/")
    with httpx.Client(
        base_url=origin, headers={"Origin": origin}, trust_env=False, timeout=15
    ) as client:
        run(client)
    print(
        "OK — реестр, PDF, версии, ручная сверка, редактор маршрута, история и SHA-256."
    )
