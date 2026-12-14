"""Versioned training checks. The registry is local and is never populated by the model."""

import re
from dataclasses import asdict, dataclass

from fastapi import APIRouter
from sqlalchemy import text

from app.drawing import CLAUSES, TABLE_FIELDS
from app.http import Access, Limit, Problem, missing

router = APIRouter()
RULESET_ID = "eskd-training-v1"
EDITION = "2026.12.13-r1"
BLOCKERS = ("rule_failed", "rule_needs_review")
_CATALOG = {
    "ГОСТ 2.113-75": "88da5791-5c13-4028-b642-1fbc039084c7",
    "ГОСТ 2.307-2011": "62de9da6-e1a7-4023-955e-7dd9777eaab6",
    "ГОСТ Р 2.316-2023": "25054f20-f35a-45ff-8d1f-1c198c35ea06",
    "ГОСТ Р 2.104-2023": "69d422a2-3c0e-4561-a521-0c99f9cf4417",
}


@dataclass(frozen=True)
class Rule:
    code: str
    edition: str
    clause: str
    description: str
    applies_to: str
    exceptions: tuple[str, ...]
    status: str = "training"


# Keep historic editions under their original IDs. Any rule or scope change needs a new one.
RULES = (
    Rule(
        "variant_binding",
        "ГОСТ 2.113-75",
        "пп. 4.1.4–4.1.8",
        "Сопоставить исполнение и номер рисунка с одной строкой таблицы.",
        "Групповой чертёж с графой «Рис.» и распознанными обозначениями.",
        (
            "Для вариантов отдельных элементов нумерация может отличаться.",
            "Отсутствие таблицы само по себе не доказывает ошибку.",
        ),
    ),
    Rule(
        "variable_data",
        "ГОСТ 2.113-75",
        "пп. 4.1.5, 4.1.9",
        "Сверить размер ØД и покрытие поверхности Л с ячейками выбранного исполнения.",
        "Таблица с соответствующими графами. Несколько исполнений могут использовать один рисунок.",
        (
            "Постоянные размеры могут быть указаны только на основном виде.",
            "Отсылки к отдельным пунктам проверяются вручную.",
        ),
    ),
    Rule(
        "dimension_units",
        "ГОСТ 2.307-2011",
        "пп. 4.7–4.8",
        "Проверить единицу линейного размера в карточке и наличие указания иной единицы в источнике.",
        "Линейная длина на размерной линии машиностроительного чертежа.",
        (
            "Для пояснительного текста и технических требований единица должна быть указана.",
            "Другие единицы и общие указания на листе требуют ручной проверки.",
        ),
    ),
    Rule(
        "requirement_numbers",
        "ГОСТ Р 2.316-2023",
        "пп. 6.6–6.8",
        "Проверить связь условия с отдельным нумерованным пунктом и различить запрет и разрешение.",
        "Распознанные пункты технических требований и связанные с ними значения.",
        (
            "Техническая характеристика имеет самостоятельную нумерацию.",
            "По части пунктов нельзя судить о непрерывности нумерации всего раздела.",
        ),
    ),
    Rule(
        "title_fields",
        "ГОСТ Р 2.104-2023",
        "п. 5.7, табл. 1, графы 3 и 5",
        "Сверить материал и массу с фрагментами основной надписи.",
        "Основная надпись чертежа детали после проверки применимости формы.",
        (
            "Материал-заменитель не определяет основную марку.",
            "Переменные данные могут быть вынесены в таблицу исполнений.",
            "На последующих листах возможна отсылка к первому листу.",
        ),
    ),
    Rule(
        "release_authorization",
        "Профиль предприятия",
        "ТЗ, NR-01",
        "Получить утверждённый профиль с применимыми редакциями и поправками.",
        "Официальный выпуск внутреннего листа сверки.",
        ("Для выпуска требуется утверждение редакции на предприятии.",),
        "unavailable",
    ),
)


def profile():
    return {
        "id": RULESET_ID,
        "edition": EDITION,
        "name": "ЕСКД · проверка чертежей",
        "applies_to": "Проверяются отдельные требования к чертежам. Для заключения о соответствии нужен нормоконтроль.",
        "required_fields": ["material", "mass"],
        "updated_at": "2026-12-12T21:00:00Z",
        "rules": [
            {
                **asdict(rule),
                "basis": "standard",
                "required": True,
                "evidence_ids": [],
                "source_url": ("https://protect.gost.ru/gost/details/" + _CATALOG[rule.edition])
                if rule.edition in _CATALOG
                else None,
            }
            for rule in RULES
        ],
    }


@router.get("/rulesets", operation_id="listRulesets")
def list_rulesets(project_id: str, db: Access, limit: Limit = 25, cursor: str | None = None):
    if cursor:
        raise Problem(400, "invalid_request", "Сбросьте фильтры и повторите поиск.")
    return {"items": [profile()], "next_cursor": None}


@router.get("/rulesets/{id}", operation_id="getRuleset")
def get_ruleset(project_id: str, id: str, db: Access):
    if id != RULESET_ID:
        raise missing()
    return profile()


def _reading(field):
    return (field.get("accepted") if field.get("confirmed") else field.get("proposed")) or {}


def sources(db, row, fields):
    """Only original PDF fragments in the same project, version, execution and figure."""
    ids = {i for f in fields for i in _reading(f).get("evidence_ids", [])}
    if not ids:
        return {}
    result = db.execute(
        text("""SELECT id,address,raw_text FROM evidence
          WHERE project_id=:project_id AND document_version_id=:drawing_version_id
            AND (execution IS NULL OR execution=:execution) AND (figure IS NULL OR figure=:figure)
            AND id = ANY(:ids)"""),
        {**row, "ids": list(ids)},
    ).mappings()
    refs = {entry["id"]: dict(entry) for entry in result}
    if any(f["field"] in ("mass", "material") and f["confirmed"] for f in fields):
        # The lexical index stores unambiguous stamp attributes computed by the
        # PDF parser. Never infer the nature of a crop from a model's label.
        from app import retrieval

        stamps = (
            db.execute(
                text(f"""SELECT f.evidence_id,f.metadata,e.address {retrieval.FRAGMENTS}
                WHERE {retrieval.ORIGINAL} AND d.version_id=:version
                  AND d.kind='drawing' AND f.kind='title'
                  AND (e.execution IS NULL OR e.execution=:execution)
                  AND (e.figure IS NULL OR e.figure=:figure)"""),
                {
                    "project": row["project_id"],
                    "version": row["drawing_version_id"],
                    "execution": row["execution"],
                    "figure": row["figure"],
                    "revision": retrieval.INDEX_VERSION,
                },
            )
            .mappings()
            .all()
        )
        for ref in refs.values():
            matches = [s for s in stamps if _contains(s["address"], ref["address"])]
            if len(matches) == 1:
                ref["stamp"] = matches[0]
    return refs


def _contains(stamp, region):
    if stamp["page"] != region["page"]:
        return False
    left, top, width, height = stamp["bbox"]
    x, y, w, h = region["bbox"]
    return left <= x and top <= y and x + w <= left + width and y + h <= top + height


def _stamp_matches(key, reading, ref):
    stamp = ref.get("stamp")
    expected = stamp and stamp["metadata"].get(key)
    if not expected or (key == "mass" and reading.get("unit") != "kg"):
        return False

    def normalized(value):
        return value.replace(",", ".").strip() if key == "mass" else value.strip()

    # A full stamp is trustworthy only by its indexed ID. A user-drawn box must
    # isolate the exact value and also lie within the verified stamp on this page.
    return normalized(reading["value"]) == normalized(expected) and (
        ref["id"] == stamp["evidence_id"]
        or normalized(ref["raw_text"] or "") == normalized(expected)
    )


def _result(rule, field, status, message, ids=()):
    if rule.status == "unavailable":
        status = "unavailable"
        message = "Редакция недоступна. Передайте вопрос службе стандартизации."
    return {
        "code": "rules_unavailable" if rule.code == "release_authorization" else rule.code,
        "rule_code": rule.code,
        "basis": "standard",
        "field": field,
        "status": status,
        "message": message,
        "evidence_ids": list(dict.fromkeys(ids)),
    }


def _binding(rule, row, selected, refs):
    if not (row.get("drawing_layout") or {}).get("variants"):
        return _result(
            rule,
            "execution",
            "unavailable",
            "Таблица исполнений не распознана. Уточните применимость по оригиналу.",
        )
    if not selected or selected["figure"] != row["figure"]:
        return _result(
            rule,
            "execution",
            "failed",
            "Нет однозначной пары исполнения и рисунка. Сверьте таблицу.",
        )
    ids = [i for i, ev in refs.items() if ev["address"] == selected["address"]]
    if not ids:
        return _result(
            rule,
            "execution",
            "needs_review",
            "Пара найдена, но ссылка на строку не сохранена. Проверьте таблицу.",
        )
    return _result(
        rule,
        "execution",
        "passed",
        f"Исполнение {row['execution']} и рис. {row['figure']} связаны одной строкой таблицы.",
        ids,
    )


def _units(value, source):
    if value.get("unit") != "mm":
        return "failed", "Для длины в карточке нужна единица мм. Проверьте пересчёт."
    if re.search(r"(?<![а-яa-z])(?:см|дм|м|мкм|дюйм\w*|cm|m|in)\b", source, re.IGNORECASE):
        return (
            "needs_review",
            "В источнике найдена другая единица. Проверьте масштаб величины и перевод в мм.",
        )
    if re.match(r"^\d+[.)]\s+", source):
        return "needs_review", "Проверьте явную единицу и контекст в тексте требования."
    nominal = value["value"].replace(",", ".")
    line = source.replace(",", ".").replace("−", "-")
    if not re.fullmatch(
        rf"{re.escape(nominal)}(?:\s*[+-]\s*\d+(?:\.\d+)?){{0,2}}(?:\s*(?:мм|mm))?",
        line,
        re.IGNORECASE,
    ):
        return "needs_review", "Проверьте размерную надпись и указание единиц на листе."
    return (
        "passed",
        "Длина записана в мм. В выбранной размерной надписи другая единица не обнаружена.",
    )


def _requirement(key, value, source):
    if "техническая характеристика" in source.casefold():
        return "needs_review", "Уточните раздел. Техническая характеристика нумеруется отдельно."
    number = re.match(r"^(\d+)[.)](?![.\d])", source)
    if not number or re.search(r"\s\d+[.)](?![.\d])", source):
        return "needs_review", "Выделите один пункт вместе с его номером и уточнениями."
    if key == "contact_patch":
        if not re.search(rf"(?<![\d.,]){re.escape(value['value'])}\s*%", source.replace(",", ".")):
            return "needs_review", "Проверьте процент прилегания и номер пункта на чертеже."
    else:
        recorded = re.match(r"^(\d+)[.)](?![.\d])", value["value"])
        if not recorded or recorded[1] != number[1]:
            return "needs_review", "Сопоставьте номер принятого требования с номером в источнике."
    if key in {"allowed_defects", "prohibited_defects"}:
        for record in (source, value["value"]):
            if not re.search(r"допуска|разреш|запрещ", record, re.IGNORECASE):
                return "needs_review", "Уточните формулировку ограничения и границы поверхности."
            forbidden = re.search(r"не\s+допуска|запрещ", record, re.IGNORECASE)
            if bool(forbidden) != (key == "prohibited_defects"):
                return (
                    "failed",
                    "Запрет и разрешение расходятся. Сопоставьте условия и области действия.",
                )
    return (
        "passed",
        f"Номер п. {number[1]} прочитан в выбранном фрагменте. Нумерацию всего раздела проверьте отдельно.",
    )


def _field_result(rule, field, selected, refs):
    key = field["field"]
    reading = _reading(field)
    ids = reading.get("evidence_ids", [])
    valid = [i for i in ids if i in refs]
    if not reading.get("value") or not ids or len(valid) != len(ids):
        return _result(
            rule,
            key,
            "needs_review",
            "Уточните значение и приложите его источник для текущего исполнения.",
            valid,
        )
    raw = refs[ids[0]]["raw_text"] or ""
    if rule.code == "variable_data":
        expected = selected.get(key) if selected else None
        if expected is None:
            return _result(
                rule, key, "unavailable", "Ячейка не определена. Проверьте таблицу вручную.", valid
            )
        if reading["value"].strip() != expected.strip():
            return _result(
                rule,
                key,
                "failed",
                "Значение расходится с ячейкой исполнения. Проверьте строку и заголовок.",
                valid,
            )
        if raw.strip() != expected.strip():
            return _result(
                rule, key, "needs_review", "Укажите фрагмент ячейки соответствующей строки.", valid
            )
        status, message = "passed", "Значение совпало с ячейкой выбранного исполнения."
    elif rule.code == "dimension_units":
        status, message = _units(reading, raw.strip())
    elif rule.code == "requirement_numbers":
        status, message = _requirement(key, reading, raw.strip())
    else:
        ref = refs[ids[0]]
        if not _stamp_matches(key, reading, ref):
            status, message = (
                "needs_review",
                "Реквизит не подтверждён разбором основной надписи. Проверьте ячейку и её значение.",
            )
        else:
            valid.append(ref["stamp"]["evidence_id"])
            status, message = (
                "passed",
                "Значение совпало с реквизитом основной надписи. Применимость формы проверяет инженер.",
            )
    if status == "passed" and not field["confirmed"]:
        status, message = "needs_review", "Сверьте фрагмент и подтвердите значение карточки."
    return _result(rule, key, status, message, valid)


def evaluate(row, fields, refs):
    """Emit only narrow checks. Release authority stays unavailable even if every value agrees."""
    options = (row.get("drawing_layout") or {}).get("variants", [])
    matches = [it for it in options if it["execution"] == row["execution"]]
    selected = matches[0] if len(matches) == 1 else None
    applicability = {
        "variable_data": TABLE_FIELDS,
        "dimension_units": ("length",),
        "requirement_numbers": (*CLAUSES, "contact_patch"),
        "title_fields": ("material", "mass"),
    }
    results = []
    for rule in RULES:
        if rule.code == "variant_binding":
            results.append(_binding(rule, row, selected, refs))
        elif rule.code == "release_authorization":
            results.append(_result(rule, "ruleset", "unavailable", "", []))
        else:
            keys = applicability[rule.code]
            for field in fields:
                if field["field"] in keys:
                    entry = selected if selected and selected["figure"] == row["figure"] else None
                    results.append(_field_result(rule, field, entry, refs))
            if rule.code == "title_fields":
                for key in keys:
                    if not any(f["field"] == key for f in fields):
                        results.append(
                            _result(
                                rule,
                                key,
                                "needs_review",
                                "Поле основной надписи не найдено. Проверьте форму и исходный лист.",
                            )
                        )
    return results
