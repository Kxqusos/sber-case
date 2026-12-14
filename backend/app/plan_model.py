"""Private route hypotheses. The model picks local options, never claims or evidence IDs."""

import json
import os
import re
from collections import Counter
from http.client import HTTPException

from app import vision
from app.operations import GENERIC_LABELS, LABELS

PROMPT_VERSION = "route-choices-4"
SYSTEM = """Ты помогаешь технологу сравнить варианты предварительного маршрута.
Для заготовки и каждого шага выбери по одному коду только из его вариантов.
Учитывай профиль детали, размер партии, подтверждённость длины, ограничения ведомости и наличие инструмента.
Если предложено несколько способов обработки, предпочти проверяемую гипотезу по форме детали.
Не считай предварительный отбор по длине доказательством пригодности оборудования.
Твоя цель — выдвинуть проверяемую гипотезу по имеющимся признакам детали и партии.
При явном требовании к отливке рассматривай литую заготовку. Для вала сравни заготовки по условиям поставки.
При нехватке данных выбирай проверку или запрос сведений. Партия не определяет количество инструмента.
Не добавляй и не переставляй шаги. Не назначай станок, режимы, нормы времени или допуск в производство.
Верни только объект JSON с предложенными ключами и выбранными кодами."""

# All proposals are conditional. Never infer blank size from the part's nominal dimensions.
ASK_BLANK = (
    "Уточнить вид заготовки",
    "Согласуйте материал, форму поставки и исходные размеры с заготовительным участком.",
)
ROUND = (
    "Гипотеза — круглый прокат",
    "Для вала с наружным точением сравните доступный сортамент с наибольшим диаметром и припусками. Уточните состояние поставки материала.",
)
FORGING = (
    "Гипотеза — поковка",
    "Для вала сопоставьте поковку с прокатом по перепадам диаметров, расходу материала и затратам на подготовку партии.",
)
CAST = (
    "Гипотеза — отливка",
    "На чертеже корпуса есть требование к точности отливки. Для выбора участка запросите её массу до обработки и припуски.",
)
# A deliberately narrow input profile, not a normative material classifier.
# Do not suggest wrought stock based on a shaft name alone or on a substitute grade.
_STEEL = re.compile(
    r"(?:СТАЛЬ(?:\s+[0-9]{1,2})?|СТ[0-9]{1,2}|(?:СТАЛЬ\s+)?[0-9]{2}(?:[ХГМНСФВТРЮБКД][0-9]{0,2}){1,6}А?)"
)


def _blanks(plan, op):
    if op["kind"] == "casting" and plan["part_kind"] in {"housing", "unknown"}:
        return {
            "casting": CAST,
            "clarify": (
                "Проверить поставку отливки",
                "Чертёж задаёт точность отливки. Сравните заказ готовой отливки с возможностями литейного участка после уточнения массы заготовки.",
            ),
        }
    if plan["part_kind"] == "shaft" and op["kind"] == "preparation":
        prefix = LABELS["material"] + " — "
        first = op["reason"].partition(" · ")[0]
        grade = first.removeprefix(prefix).strip().upper()
        if (
            first.startswith(prefix)
            and _STEEL.fullmatch(grade)
            and any(s["kind"] == "turning" for s in plan["operations"])
        ):
            return {
                "round": ROUND,
                "forging": FORGING,
                "clarify": (
                    "Сравнить круглый прокат и поковку",
                    "Уточните наибольший диаметр, перепады сечений и доступный сортамент. Сравните расход материала и затраты на подготовку партии для обоих вариантов.",
                ),
            }
    return {"clarify": ASK_BLANK}


def _options(plan, op):
    """The allowed menu depends on this exact operation, never on a model-generated label."""
    kind = op["kind"]
    if kind == "preparation":
        options = {
            "supply": (
                "Сверить поставку",
                "Запросите сертификат материала и доступные формы поставки.",
            ),
            "envelope": (
                "Проверить габариты",
                "Для подбора заготовки нужны размеры до обработки с учётом припусков.",
            ),
        }
        if plan.get("batch_size"):
            options["lot"] = (
                "Сравнить варианты поставки партии",
                "Проверьте доступный объём материала, минимальную партию поставщика и остаток после раскроя.",
            )
        return options
    if kind == "casting":
        return {
            "casting_mass": (
                "Проверить массу отливки",
                "Диапазон литейного участка относится к отливке до обработки. Запросите её массу у литейщика.",
            ),
            "casting_drawing": (
                "Сопоставить чертежи детали и отливки",
                "Проверьте точность отливки и распределение припусков. Для подбора участка отдельно нужна масса отливки.",
            ),
        }
    if kind == "turning" and plan["part_kind"] == "shaft":
        options = {
            "setup": (
                "Проверить схему установки вала",
                "Уточните способ базирования, длину закрепления и доступ к торцам до выбора станка.",
            ),
            "envelope": (
                "Сверить размеры заготовки",
                "Сопоставьте фактическую длину обработки и наибольший диаметр заготовки с паспортом станка.",
            ),
        }
        if plan.get("length_basis") in {"confirmed", "proposed"} and any(
            m["status"] == "candidate" for m in op["machines"]
        ):
            options["centers"] = (
                "Рассмотреть точение в центрах",
                "Для наружных поверхностей проверьте наличие центровых отверстий и возможность опоры на обоих торцах. Согласуйте схему с технологом.",
            )
            options["chuck"] = (
                "Рассмотреть точение в патроне",
                "Оцените возможность зажима заготовки, доступ к торцу и необходимость дополнительной опоры. Проверьте оснастку участка.",
            )
        if plan.get("length_basis") != "confirmed":
            options["length"] = (
                "Уточнить габарит вала",
                "Сверьте длину именно на выбранном рисунке. Диаметр ступени не заменяет габарит.",
            )
        if any(m["status"] == "conflict" for m in op["machines"]):
            options["passport"] = (
                "Сопоставить паспорта станков",
                "Предельные параметры в ведомости расходятся. До выбора установки уточните инвентарные номера и паспортные ограничения.",
            )
        return options
    if kind == "drilling":
        return {
            "depth": (
                "Сверить глубину отверстий",
                "Проверьте выход инструмента и измерение глубины для каждой группы отверстий.",
            ),
            "finish": (
                "Уточнить чистовую обработку",
                "Сопоставьте требуемую точность и шероховатость с выбранным способом обработки.",
            ),
        }
    if kind == "turning" and plan["part_kind"] in {"unknown", "housing"}:
        return {
            "surface": (
                "Уточнить поверхность диаметра",
                "Найдите размерные стрелки на виде или разрезе и определите, к какой поверхности они относятся.",
            ),
            "fit": (
                "Сверить поле допуска",
                "Проверьте номинал и регистр букв обозначения до выбора способа обработки и контроля.",
            ),
        }
    if kind == "milling" and plan["part_kind"] == "shaft":
        return {
            "profile": (
                "Сверить профиль шлицев",
                "До выбора способа формирования шлицев проверьте профиль и способ центрирования соединения.",
            ),
            "spline_tool": (
                "Проверить специальную оснастку",
                "Для шлицевого конца согласуйте профиль инструмента и наличие средств контроля шлицев.",
            ),
        }
    if kind == "milling" and plan["part_kind"] == "housing":
        return {
            "bases": (
                "Рассмотреть обработку от общих баз",
                "Проверьте, какие плоские участки корпуса можно обработать с одного установа.",
            ),
            "access": (
                "Проверить доступ к плоскостям",
                "Уточните расположение зажимов и доступ фрезы к каждому участку корпуса.",
            ),
        }
    if kind == "threading":
        if (
            op.get("callout_count", len(op["evidence_ids"])) != 1
            or op["title"] == "Проверка резьбовых отверстий"
        ):
            return {
                "callout": (
                    "Разделить выноски",
                    "Выберите одну группу отверстий. Даже одинаковые надписи могут относиться к разным поверхностям.",
                ),
                "thread_scope": (
                    "Уточнить обозначение резьбы",
                    "Сверьте размер, шаг и поле допуска у выбранной стрелки. До этого подбор метчика остаётся открытым.",
                ),
            }
        options = {
            "hole": (
                "Уточнить тип отверстия",
                "Сверьте глубину и выход резьбы, чтобы отличить сквозное отверстие от глухого.",
            ),
            "gauge": (
                "Проверить способ контроля резьбы",
                "Согласуйте средство контроля для указанного размера и поля допуска.",
            ),
        }
        if plan.get("tool_matches") or plan.get("tool_previews"):
            options["tap"] = (
                "Рассмотреть обработку метчиком",
                "Сравните шаг, тип метчика и применимость к материалу. Совпадения маркировки на складе недостаточно.",
            )
        return options
    if kind == "finishing" and op["title"] == "Проверка покрытия":
        return {
            "zone": (
                "Уточнить границы покрытия",
                "По обозначению на чертеже проверьте покрываемые участки и исключения.",
            ),
            "stage": (
                "Сверить стадию контроля",
                "Определите, к какому состоянию поверхности относятся размеры и допуски.",
            ),
        }
    if kind == "finishing" and op["title"] == "Покрытие поверхности Л":
        return {
            "mask": (
                "Уточнить границы покрытия",
                "Сверьте поверхность Л и защиту соседних участков по выбранному исполнению.",
            ),
            "size": (
                "Проверить размеры с покрытием",
                "Уточните, к какой стадии нанесения покрытия относятся размеры и как контролируется поверхность Л.",
            ),
        }
    if kind == "finishing" and op["title"] == "Проверка азотирования":
        return {
            "zones": (
                "Разметить зоны азотирования",
                "Согласуйте перечень упрочняемых поверхностей и границы исключений до передачи на участок.",
            ),
            "hardness": (
                "Уточнить контроль упрочнения",
                "Проверьте, где требуется контролировать слой и твёрдость после азотирования.",
            ),
        }
    if kind == "inspection" and plan["part_kind"] == "unknown":
        return {
            "scope": (
                "Уточнить границы контроля",
                "Сопоставьте проверяемую зону и исключения с соответствующим пунктом чертежа.",
            ),
            "criteria": (
                "Согласовать способ проверки",
                "Уточните критерий приёмки, метод измерения и средство контроля.",
            ),
        }
    if kind == "inspection" and plan["part_kind"] == "housing":
        return {
            "zones": (
                "Составить схему зон контроля",
                "Разделите зоны запрета и остальные участки. Критерии этих зон нельзя объединять.",
            ),
            "defects": (
                "Сверить критерии приёмки участка",
                "Для выбранной поверхности используйте только относящийся к ней пункт с его исключениями.",
            ),
        }
    if kind == "inspection" and plan["part_kind"] == "shaft":
        return {
            "pair": (
                "Проверить сопряжение",
                "Уточните сопрягаемую деталь и границы поверхностей, к которым относится требование прилегания.",
            ),
            "contact": (
                "Согласовать контроль пятна контакта",
                "Зафиксируйте способ оценки площади контакта именно на указанных поверхностях.",
            ),
        }
    return {}


def _menu(plan):
    steps = plan.get("operations") or []
    if plan.get("part_kind") not in ("shaft", "housing", "unknown") or not 1 <= len(steps) <= 16:
        return None
    menus = {}
    blank = None
    for op in steps:
        key = "op_" + op["number"]
        if not re.fullmatch("op_[0-9]{3}", key) or key in menus or not op["evidence_ids"]:
            return None
        if op["kind"] in ("preparation", "casting"):
            if blank is not None:
                return None
            blank = op
            menus["blank"] = _blanks(plan, op)
        menus[key] = _options(plan, op)
        if not menus[key]:
            return None
    return menus, blank


def _result(plan, menu, choices=None):
    info = {
        "status": "fallback" if menu else "insufficient",
        "model": None,
        "prompt_version": PROMPT_VERSION,
        "blank": None,
        "steps": [],
    }
    if not menu:
        return info
    menus, blank = menu
    if choices is not None:
        if (
            not isinstance(choices, dict)
            or choices.keys() != menus.keys()
            or any(
                not isinstance(code, str) or code not in menus[key] for key, code in choices.items()
            )
        ):
            raise ValueError
        info.update(status="generated", model=vision.MODEL_VERSION)
        for op in plan["operations"]:
            key = "op_" + op["number"]
            method, rationale = menus[key][choices[key]]
            info["steps"].append(
                {
                    "number": op["number"],
                    "method": method,
                    "rationale": rationale,
                    "evidence_ids": list(op["evidence_ids"]),
                }
            )
    if blank:
        rows = menus["blank"]
        title, reason = rows[choices["blank"]] if choices else next(iter(rows.values()))
        info["blank"] = {
            "title": title,
            "reason": reason,
            "evidence_ids": list(blank["evidence_ids"]),
        }
    return info


def fallback(plan: dict) -> dict:
    return _result(plan, _menu(plan))


def _context(plan, menus):
    # No raw file text, user comments, identifiers or stock labels reach the prompt.
    # Features are reconstructed from the server-generated operation records.
    facts = {}
    for op in plan["operations"]:
        labels = (LABELS | GENERIC_LABELS) if plan["part_kind"] == "unknown" else LABELS
        fields = [name for name in labels.values() if name + " — " in op["reason"]]
        counts = Counter(m["status"] for m in op["machines"])
        facts["op_" + op["number"]] = {
            "тип": op["kind"],
            "поля": fields,
            "источники": len(op["evidence_ids"]),
            "оборудование": {
                s: counts[s] for s in ("conflict", "candidate", "unknown", "exceeds") if counts[s]
            },
        }
    return {
        "тип_детали": plan["part_kind"],
        "партия_шт": plan.get("batch_size"),
        "длина": plan.get("length_basis", "missing"),
        "операции": facts,
        "совпадений_для_проверки": len(plan.get("tool_previews") or []),
        "совпадений_по_подтверждённой_выноске": len(plan.get("tool_matches") or []),
        "варианты": {
            key: {code: method for code, (method, _) in options.items()}
            for key, options in menus.items()
        },
    }


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError
    return result


def _complete(plan, menus):
    schema = {
        "type": "object",
        "additionalProperties": False,
        "required": list(menus),
        "properties": {k: {"type": "string", "enum": list(v)} for k, v in menus.items()},
    }
    body = {
        "model": "qwen3-vl-8b",
        "temperature": 0,
        "max_tokens": 384,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "route", "strict": True, "schema": schema},
        },
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": json.dumps(_context(plan, menus), ensure_ascii=False)},
        ],
    }
    conn = vision._SocketHTTP("localhost", timeout=20)
    try:
        conn.request(
            "POST",
            "/v1/chat/completions",
            body=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
        )
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError
        raw = response.read(32769)
        if len(raw) > 32768:
            raise ValueError
        choice = json.loads(raw, object_pairs_hook=_unique)["choices"][0]
        if choice["finish_reason"] != "stop":
            raise ValueError
        output = choice["message"]["content"]
        if not isinstance(output, str) or len(output) > 2048:
            raise ValueError
        return json.loads(output, object_pairs_hook=_unique)
    finally:
        conn.close()


def propose(plan: dict) -> dict:
    menu = _menu(plan)
    if not menu or not os.getenv("MODEL_SOCKET", "").startswith("/"):
        return _result(plan, menu)
    try:
        return _result(plan, menu, _complete(plan, menu[0]))
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        RecursionError,
        HTTPException,
        vision.VisionError,
    ):
        return _result(plan, menu)
