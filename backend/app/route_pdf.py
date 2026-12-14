"""Private, printable study route. All inputs belong to the same checked snapshot."""

import re
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from threading import Lock

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

REG, BOLD = "RouteGolos", "RouteGolosBold"
_FONT_LOCK = Lock()
INK, RULE, SHADE, ACCENT = "#132D36", "#46616A", "#EDF2F3", "#075D53"
LEFT, WIDTH, HEIGHT = 12, 273, 210
STEP = 6
# All dimensions in millimetres. Each row, including a continuation, gets a line number.
A = (17, 20, 10, 16, 143, 56)
B = (110, 8, 16, 7, 8, 8, 12, 8, 20, 11, 27, 27)
M = (17, 10, 18, 11, 17, 13, 36, 91, 13, 36)
REF = (42, 231)
SHAPES = {
    "round": "Круг",
    "tube": "Труба",
    "block": "Брусок",
    "forging": "Поковка",
    "casting": "Отливка",
}
METHODS = {
    "turning": "Точение",
    "drilling": "Сверление",
    "milling": "Фрезерование",
    "tapping": "Нарезание резьбы метчиком",
    "thread_turning": "Резьботочение",
    "boring": "Растачивание",
    "reaming": "Развёртывание",
    "countersinking": "Зенкерование",
    "grinding": "Шлифование",
    "manual": "Ручной переход",
}
# The bundled family has no glyphs for several mechanical drawing symbols.
_ALIASES = str.maketrans({"⌀": "Ø", "\uf0c7": "Ø", "π": "пи", "Σ": "сумма", "₀": "0", "⁻": "−"})
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
_UNIT = re.compile(r"(?:мм|мкм|мин|м/мин|об/мин|кг|шт|см³|ч)\b|%")


def _fonts():
    with _FONT_LOCK:
        for name, file in ((REG, "golos-regular.ttf"), (BOLD, "golos-bold.ttf")):
            if name not in pdfmetrics.getRegisteredFontNames():
                pdfmetrics.registerFont(TTFont(name, str(Path(__file__).with_name("fonts") / file)))


def _text(value):
    clean = " ".join(_CONTROL.sub(" ", str(value or "—")).translate(_ALIASES).split())
    glyphs = pdfmetrics.getFont(REG).face.charToGlyph
    return "".join(c if ord(c) in glyphs else f"[U+{ord(c):04X}]" for c in clean) or "—"


def _number(value):
    return "—" if value is None else str(value).replace(".", ",").replace("-", "−")


def _stamp(value):
    if not value:
        return "—"
    return datetime.fromisoformat(value).astimezone(UTC).strftime("%d.%m.%Y %H:%M UTC")


def _join(*parts):
    return "  ·  ".join(str(p) for p in parts if p is not None and p != "")


def _values(data, fields):
    return _join(
        *(
            f"{label} {_number(data[key])}{unit}"
            for key, label, unit in fields
            if data.get(key) is not None
        )
    )


def _wrap(value, width, bold=False):
    """Measure actual glyphs. Long single identifiers must also fit in a cell."""
    value = _text(value)
    font = pdfmetrics.getFont(BOLD if bold else REG)
    widths = font.face.charWidths
    limit = (width - 3) * mm * 1000 / 8.5
    start = 0
    while start < len(value):
        end, weight, space = start, 0, None
        while end < len(value):
            weight += widths.get(ord(value[end]), font.face.defaultWidth)
            if weight > limit:
                break
            if value[end] == " " and not (value[end - 1].isdigit() and _UNIT.match(value, end + 1)):
                space = end
            end += 1
        if end < len(value) and space is not None and space > start:
            end = space
        end = max(start + 1, end)
        yield value[start:end]
        start = end + (value[end : end + 1] == " ")


def _rows(symbol, widths, cells, bold=False):
    parts = [list(_wrap(cell, width, bold)) for cell, width in zip(cells, widths, strict=True)]
    return [
        (symbol, widths, [part[i] if i < len(part) else "" for part in parts], bold)
        for i in range(max(map(len, parts)))
    ]


def _pages(groups, first, later):
    """Keep normal operation blocks together. Split unbounded text at physical lines."""
    pages = [[]]
    capacity = first
    for group in groups:
        if (
            pages[-1]
            and len(group) > capacity - len(pages[-1])
            and (len(group) <= later or capacity - len(pages[-1]) < 4)
        ):
            pages.append([])
            capacity = later
        for line in group:
            if len(pages[-1]) == capacity:
                pages.append([])
                capacity = later
            pages[-1].append(line)
    return pages


def _by_id(rows):
    return {row["id"]: row for row in rows}


def _machine(record):
    if not record:
        return "—"
    model = record.get("model")
    label = record.get("machine") or ""
    return _join(label, model if model and model not in label else None)


def _tool(item, *, assignment=False):
    unit = {"pcs": "шт.", "set": "компл."}.get(item.get("unit"), item.get("unit") or "")
    return _join(
        f"Строка {item.get('row_number', '—')}",
        item.get("raw_name"),
        f"на операцию {_number(item.get('quantity'))} {unit}" if assignment else None,
    )


def _mode(result):
    return _values(
        result,
        [
            ("speed_m_min", "v", " м/мин"),
            ("rpm", "n", " об/мин"),
            ("feed_mm_min", "Sм", " мм/мин"),
            ("time_min", "Т0", " мин"),
        ],
    )


def _dimensions(blank):
    return _values(
        blank.get("dimensions") or {},
        [
            ("diameter_mm", "Ø", ""),
            ("bore_mm", "отв. Ø", ""),
            ("length_mm", "L", ""),
            ("width_mm", "B", ""),
            ("height_mm", "H", ""),
        ],
    )


def _field(card, key, unit=None):
    values = set()
    for field in card.get("fields", []):
        if field["field"] == key and field.get("confirmed"):
            accepted = field.get("accepted") or {}
            if unit is None or accepted.get("unit") == unit:
                values.add(accepted.get("value"))
    return values.pop() if len(values) == 1 else None


def _per_side(data, result, marker, sources):
    """Use the calculation trace, including tolerance compensation and rounding."""
    basis = data.get("analytic")
    if not basis:
        return data.get("per_side_mm")
    names = {"rotation": "Тело вращения", "centres": "В центрах", "plane": "Плоскость"}
    values = {row["formula"].partition("=")[0].strip(): row["value"] for row in result["lines"]}
    sources(
        marker,
        _join(
            names[basis["method"]],
            _values(
                basis,
                [
                    ("rz_um", "Rz", " мкм"),
                    ("defect_um", "дефектный слой", " мкм"),
                    ("deviation_um", "пространственное отклонение", " мкм"),
                    ("setup_um", "погрешность установки", " мкм"),
                ],
            ),
        ),
    )
    sources(marker, _values(values, [("Zтр", "Zтр", " мм"), ("Zном", "Zном", " мм")]))
    return values.get("Zном")


def _transition(step, tr, result, surface, index, sources):
    marker = f"{step['number']} / {index}"
    times = result.get("time_min")
    details = _join(
        f"{index}. Установ {tr.get('setup') or '—'}",
        tr.get("title"),
        METHODS.get(tr["method"]),
        surface.get("name"),
        f"Т0 {_number(times)} мин" if not result.get("mode") and times else None,
    )
    lines = _rows("О", (262,), [details])
    if allowance := result.get("allowance"):
        data = tr.get("allowance") or {}
        nominal = _per_side(data, allowance, marker, sources)
        lines += _rows(
            "О",
            (262,),
            [
                _join(
                    f"Размер {_number(allowance['before_mm'])} → {_number(allowance['after_mm'])} мм",
                    f"Z на сторону {_number(nominal)} мм",
                    f"пределы {_number(allowance['minimum_mm'])}…{_number(allowance['maximum_mm'])} мм",
                )
            ],
        )
    if mode := result.get("mode"):
        lines += _rows("О", (262,), [_mode(mode)])
    elif estimate := result.get("estimate"):
        line = estimate["line"]
        lines += _rows(
            "О",
            (262,),
            [
                _join(
                    "Укрупнённая оценка",
                    line["label"],
                    f"{_number(estimate['time_min'])} мин",
                    "В нормы не входит",
                )
            ],
        )
        sources(
            marker,
            _join(
                f"Горбацевич и Шкред, 2007, прил. 1, с. {estimate['page']}",
                f"{line['formula']} = {line['substitution']} = {_number(line['value'])} мин",
                (tr.get("estimate") or {}).get("source"),
            ),
        )
    if (machine := result.get("machine")) and machine != step.get("machine"):
        lines += _rows("О", (262,), ["Оборудование перехода · " + _machine(machine)])
    if tool := result.get("tool"):
        lines += _rows("Т", (262,), [_tool(tool)])
    elif tr["method"] != "manual":
        lines += _rows("Т", (262,), ["Инструмент перехода не указан"])
    source = _join(
        surface.get("name"),
        "Припуск — " + tr["allowance"]["source"] if tr.get("allowance") else None,
        "Режим — " + tr["mode"]["source"] if tr.get("mode") else None,
        tr.get("manual_source"),
    )
    if source:
        sources(marker, source)
    if data := tr.get("allowance"):
        sources(
            marker,
            _values(
                data,
                [
                    ("per_side_mm", "Zном", " мм"),
                    ("lower_mm", "нижнее отклонение до обработки", " мм"),
                    ("upper_mm", "верхнее", " мм"),
                ],
            ),
        )
    if mode_input := tr.get("mode"):
        sources(
            marker,
            _values(
                mode_input,
                [
                    ("diameter_mm", "D", " мм"),
                    ("length_mm", "l", " мм"),
                    ("approach_mm", "врезание", " мм"),
                    ("overrun_mm", "перебег", " мм"),
                    ("count", "ходов", ""),
                    ("speed_m_min", "v", " м/мин"),
                    ("feed_mm_rev", "s", " мм/об"),
                    ("feed_mm_tooth", "sz", " мм/зуб"),
                    ("teeth", "зубьев", ""),
                    ("pitch_mm", "шаг", " мм"),
                    ("starts", "заходов", ""),
                    ("return_rpm", "реверс", " об/мин"),
                    ("selected_rpm", "принято", " об/мин"),
                    ("table_feed_mm_min", "стол", " мм/мин"),
                ],
            ),
        )
    return lines


def _operation(step, inputs, computed, surfaces, batch, sources):
    number = step["number"]
    title = _join(inputs.get("code"), step["title"])
    values = step.get("timing") or {}
    if values.get("example"):
        values = {}
    transitions = inputs.get("transitions", [])
    results = _by_id(computed.get("transitions", []))
    equipment = {}
    tools = {}
    if machine := step.get("machine"):
        equipment[machine["evidence_id"]] = machine
    used = set()
    for tr in results.values():
        if machine := tr.get("machine"):
            equipment[machine["evidence_id"]] = machine
        if tool := tr.get("tool"):
            tools[tool["row_id"]] = tool
            used.add(tool["row_id"])
    for tool in step.get("tools", []):
        tools[tool["row_id"]] = tool
    lines = _rows(
        "А", A, [inputs.get("shop"), inputs.get("station"), "—", number, title, "—"], True
    )
    lines += _rows(
        "Б",
        B,
        [
            _join(*map(_machine, equipment.values())),
            "—",
            "—",
            "—",
            "—",
            "—",
            "—",
            "1" if values else "—",
            _number(batch),
            "—",
            _number(values.get("setup_min")),
            _number(values.get("piece_min")),
        ],
    )
    description = _join(step.get("surface"), step.get("description"))
    if transitions and computed.get("basic_min") is not None:
        description = _join(description, f"Т0 по переходам {_number(computed['basic_min'])} мин")
    if description:
        lines += _rows("О", (262,), [description])
    sources(number, step["title"], True)
    if values:
        sources(
            f"{number} · Время",
            _values(
                values,
                [
                    ("basic_min", "Т0", " мин"),
                    ("auxiliary_min", "Тв", " мин"),
                    ("operative_min", "Топ", " мин"),
                    ("allowances_min", "Тоб.от", " мин"),
                    ("piece_min", "Тшт", " мин"),
                    ("setup_min", "Тпз", " мин"),
                    ("unit_min", "Тш-к", " мин"),
                    ("batch_min", "партия", " мин"),
                ],
            ),
        )
    for ident in step.get("evidence_ids", []):
        sources(f"{number} · Чертёж", ident)
    for item in equipment.values():
        sources(
            f"{number} · Станок",
            _join(
                _machine(item),
                f"лист {item['page']}",
                f"табл. {item['table']}" if item.get("table") else None,
                f"строка {item['row_number']}" if item.get("row_number") else None,
                f"Основание выбора · {item['resolution']}" if item.get("resolution") else None,
                item["evidence_id"],
            ),
        )
    for tool in tools.values():
        sources(
            f"{number} · Склад",
            _join(
                _tool(tool, assignment=True),
                tool.get("evidence_id"),
                tool.get("drawing_evidence_id"),
            ),
        )
    for i, tr in enumerate(transitions, 1):
        lines += _transition(
            step, tr, results.get(tr["id"], {}), surfaces.get(tr.get("surface_id"), {}), i, sources
        )
    if not transitions and (calc := step.get("calculation")):
        lines += _rows("О", (262,), [_mode(calc)])
        data = calc["inputs"]
        sources(
            f"{number} · Режим",
            _join(
                data.get("geometry_source"), data.get("regime_source"), data.get("machine_source")
            ),
        )
        for f in data.get("factors", []):
            sources(f"{number} · Поправка", _join(f["name"], _number(f["value"]), f["source"]))
    for key, tool in tools.items():
        if key not in used:
            lines += _rows("Т", (262,), [_tool(tool)])
    for item in values.get("components", []):
        rule = item["rule"]
        basis = (
            f"{_number(rule['value'])} % от Топ"
            if rule["unit"] == "percent"
            else f"{_number(rule['value'])} мин × {item['quantity']}"
        )
        sources(
            f"{number} · Норма",
            _join(
                rule["label"],
                f"{basis} = {_number(item['minutes'])} мин",
                rule["source"],
                f"с. {item['page']}" if item.get("page") else None,
                f"ред. {item['version']}" if item.get("version") else None,
                item.get("standard_id"),
            ),
        )
    for ref in step.get("references", []):
        sources(f"{number} · Пособие", _join(ref["title"], f"с. {ref['page']}", ref["evidence_id"]))
    return lines


def _content(card, plan):
    study = plan.get("engineering") or {}
    inputs = study.get("inputs") or {}
    blank = inputs.get("blank") or {}
    stock = study.get("blank") or {}
    surfaces = _by_id(inputs.get("surfaces", []))
    sizes = _by_id(study.get("surfaces", []))
    operations = _by_id(inputs.get("operations", []))
    computed = _by_id(study.get("operations", []))
    batch = plan.get("batch_size")
    summary = plan.get("time_summary") or {}
    final = plan.get("finalization") or {}
    trace = []

    def sources(key, value, bold=False):
        trace.append(_rows("", REF, [key, value], bold))

    sources(
        "Паспорт",
        _join(card["name"], f"Исполнение {card['execution']}", f"Рисунок {card['figure']}"),
        True,
    )
    sources(
        "Версии",
        _join(
            f"Редакция {card['revision']}",
            f"паспорт {card['version']}",
            f"исходные данные {card['input_version']}",
            plan.get("profile"),
            study.get("profile"),
        ),
    )
    if final:
        sources(
            "Согласование",
            _join(
                final["designation"],
                f"версия {final['version']}",
                final["author"],
                _stamp(final["at"]),
            ),
        )
    sources("Чертёж", card.get("drawing_version_id"))
    if plan.get("equipment_version_id"):
        sources("Ведомость", plan["equipment_version_id"])
    if plan.get("catalog_snapshot_id"):
        sources("Снимок склада", _join(plan["catalog_snapshot_id"], plan.get("as_of")))
    if plan.get("calculation_handbook_id"):
        sources("Пособие", _join("Горбацевич и Шкред, 2007", plan["calculation_handbook_id"]))
    if blank:
        sources(
            "Заготовка",
            _join(
                SHAPES.get(blank.get("shape")),
                blank.get("material"),
                _dimensions(stock),
                _values(stock, [("mass_kg", "масса", " кг"), ("volume_cm3", "объём", " см³")]),
                _values(blank, [("density_kg_m3", "плотность", " кг/м³")]) or "Плотность не задана",
                blank.get("source"),
            ),
        )
    elif material := _field(card, "material"):
        sources("Материал детали", material)
    for key, s in surfaces.items():
        # Older drafts used zero for an unknown allowance and repeated the
        # finished size as the initial size. A real calculated allowance is positive.
        size = sizes.get(key, {})
        if size.get("total_per_side_mm") == "0":
            size = {}
        sources(
            "Поверхность",
            _join(
                s["name"],
                _values(
                    s,
                    [
                        ("nominal_mm", "размер", " мм"),
                        ("lower_mm", "нижнее", " мм"),
                        ("upper_mm", "верхнее", " мм"),
                    ],
                ),
                "Отклонения не заданы" if s.get("lower_mm") is None else None,
                _values(
                    size,
                    [
                        ("initial_mm", "исходный", " мм"),
                        ("total_per_side_mm", "Z на сторону", " мм"),
                    ],
                ),
                s.get("source"),
                s.get("evidence_id"),
            ),
        )
    if summary:
        sources(
            "Время",
            _join(
                f"Учтено операций {summary['timed_count']} из {summary['operation_count']}",
                _values(
                    summary,
                    [
                        ("piece_min", "Тшт", " мин"),
                        ("setup_min", "Тпз", " мин"),
                        ("unit_min", "Тш-к", " мин"),
                        ("batch_min", "партия", " мин"),
                        ("batch_hours", "всего", " ч"),
                    ],
                ),
                "Заменить условные нормы" if summary.get("example") else None,
            ),
            True,
        )
    for issue in (plan.get("route_check") or study).get("issues", []):
        sources(
            "Требует сверки",
            _join(
                issue.get("operation_id"),
                issue.get("transition_id"),
                issue.get("surface_id"),
                issue["message"],
            ),
        )
    for warning in plan.get("warnings", []):
        sources("Примечание", warning)
    groups = []
    for op in plan["operations"]:
        ident = op["id"]
        groups.append(
            _operation(
                op, operations.get(ident, {}), computed.get(ident, {}), surfaces, batch, sources
            )
        )
    if not groups:
        groups.append(_rows("О", (262,), ["В маршруте пока нет операций."]))
    return _pages(groups, 18, 23), _pages(trace, 24, 24)


def _box(canvas, x, y, w, h, value="", *, bold=False, size=8.5, fill=None, align="left", color=INK):
    """Fixed inscription cells are abbreviated only when the full data is in the annex."""
    x = (LEFT + x) * mm
    bottom = (HEIGHT - y - h) * mm
    canvas.setStrokeColor(HexColor(RULE))
    if fill:
        canvas.setFillColor(HexColor(fill))
    canvas.rect(x, bottom, w * mm, h * mm, stroke=1, fill=int(bool(fill)))
    if not value:
        return
    font = BOLD if bold else REG
    value = _text(value)
    width = (w - 2.6) * mm
    scale = width / max(1, pdfmetrics.stringWidth(value, font, size))
    if scale < 1:
        size = max(6.6, size * scale)
        if pdfmetrics.stringWidth(value, font, size) > width:
            value = next(_wrap(value, w - 1, bold)) + "…"
    canvas.setFillColor(HexColor(color))
    canvas.setFont(font, size)
    baseline = bottom + h * mm / 2 - size * 0.34
    if align == "center":
        canvas.drawCentredString(x + w * mm / 2, baseline, value)
    else:
        canvas.drawString(x + 1.3 * mm, baseline, value)


def _line(canvas, y, widths, cells, height=STEP, **args):
    x = 0
    for width, cell in zip(widths, cells, strict=True):
        _box(canvas, x, y, width, height, cell, **args)
        x += width


def _header(canvas, card, plan, page, total, annex, continuation):
    final = plan.get("finalization") or {}
    title = "Приложение · Расчёты и источники" if annex else "Маршрутная карта"
    if continuation:
        title += f" · Продолжение операции {continuation}"
    state = "Согласовано пользователем" if final else "Черновик"
    kind = "Приложение" if annex else "Форма 1" if page == 1 else "Форма 1б"
    serial = re.sub("^pr-", "ПР-", card["series_id"])
    code = final.get("designation") or "—"
    canvas.setFillColor(HexColor(INK))
    canvas.setFont(BOLD, 14)
    canvas.drawString(LEFT * mm, (HEIGHT - 12) * mm, title)
    canvas.setFont(BOLD, 9)
    canvas.drawRightString(
        (LEFT + WIDTH) * mm,
        (HEIGHT - 12) * mm,
        f"ТехКонтроль   /   {state}   /   {kind}   /   Лист {page} из {total}",
    )
    _box(
        canvas,
        0,
        17,
        17,
        10,
        "МК",
        bold=True,
        fill=ACCENT,
        color="#FFFFFF",
        size=13,
        align="center",
    )
    _box(canvas, 17, 17, 122, 10, card["name"], bold=True, size=11)
    _box(canvas, 139, 17, 78, 10, "Обозначение   " + code, bold=True, size=9)
    _box(
        canvas,
        217,
        17,
        56,
        10,
        f"{serial}   ·   Ред. {card['revision']}",
        bold=True,
        align="center",
    )
    _line(
        canvas,
        27,
        (65, 63, 89, 56),
        [
            _join(f"Исполнение {card['execution']}", f"Рисунок {card['figure']}"),
            f"Паспорт {card['version']}  ·  Данные {card['input_version']}",
            _join(
                "Фиксация" if final else "Обновление",
                _stamp(final.get("at") or card.get("updated_at")),
            ),
            f"Партия  {_number(plan.get('batch_size'))} шт.",
        ],
        height=9,
        fill=SHADE,
        size=8.5,
    )
    if page == 1:
        signature_widths = (33, 20, 15) * 3 + (34, 20, 15)
        _line(
            canvas,
            36,
            signature_widths,
            [
                cell
                for role in ("Разработал", "Проверил", "Нормоконтроль", "Утвердил")
                for cell in (role, "Подпись", "Дата")
            ],
            height=4.5,
            fill=SHADE,
            size=7,
        )
        _line(canvas, 40.5, signature_widths, [""] * len(signature_widths), height=4.5)
    if annex:
        _line(
            canvas,
            36,
            REF,
            ["Раздел / операция", "Данные и основания расчёта"],
            height=8,
            fill=SHADE,
            bold=True,
        )
        return 44
    y = 36
    if page == 1:
        study = plan.get("engineering") or {}
        blank = (study.get("inputs") or {}).get("blank") or {}
        stock = study.get("blank") or {}
        _line(
            canvas,
            45,
            (11, 262),
            [
                "М01",
                _join(
                    "Материал заготовки" if blank else "Материал детали",
                    blank.get("material") or _field(card, "material") or "—",
                ),
            ],
            bold=True,
        )
        _line(
            canvas,
            51,
            (11, *M),
            [
                "",
                "Код",
                "ЕВ",
                "МД",
                "ЕН",
                "Н. расх.",
                "КИМ",
                "Заготовка",
                "Профиль и размеры, мм",
                "КД",
                "МЗ",
            ],
            fill=SHADE,
            align="center",
            size=7.6,
        )
        _line(
            canvas,
            57,
            (11, *M),
            [
                "М02",
                "—",
                "кг",
                _number(_field(card, "mass", "kg")),
                "—",
                "—",
                "—",
                SHAPES.get(blank.get("shape"), "—"),
                _dimensions(stock) or "—",
                "—",
                _number(stock.get("mass_kg")),
            ],
            align="center",
        )
        y = 63
    _line(
        canvas,
        y,
        (11, *A),
        ["А", "Цех", "Уч.", "РМ", "Опер.", "Код, наименование операции", "Обозначение документа"],
        fill=SHADE,
        bold=True,
        size=7.8,
        align="center",
    )
    _line(
        canvas,
        y + STEP,
        (11, *B),
        [
            "Б",
            "Код, наименование оборудования",
            "СМ",
            "Проф.",
            "Р",
            "УТ",
            "КР",
            "КОИД",
            "ЕН",
            "ОП",
            "Кшт",
            "Тпз, мин",
            "Тшт, мин",
        ],
        fill=SHADE,
        bold=True,
        size=7.6,
        align="center",
    )
    return y + STEP * 2


def _footer(canvas, plan, annex):
    final = plan.get("finalization") or {}
    summary = plan.get("time_summary") or {}
    status = "Заменить условные нормы" if summary.get("example") else "ТехКонтроль"
    if summary:
        status += f"  ·  Учтено {summary['timed_count']} из {summary['operation_count']}"
        if summary.get("batch_min"):
            status += f"  ·  {_number(summary['batch_min'])} мин"
    footer = (
        _join(f"Версия фиксации {final['version']}", final["author"])
        if final
        else "Согласование отсутствует"
    )
    _line(
        canvas, 190, (24, 116, 133), ["МК", footer, status], height=7, fill=SHADE, bold=True, size=8
    )
    canvas.setFont(REG, 8)
    canvas.setFillColor(HexColor(INK))
    height = 8 * mm
    canvas.drawString(LEFT * mm, height, "Производственный допуск отсутствует.")
    caption = (
        "Основания расчёта · Идентификаторы источников проекта"
        if annex
        else "По структуре ГОСТ 3.1118-82 и ГОСТ 3.1103-2011"
    )
    canvas.drawRightString((LEFT + WIDTH) * mm, height, caption)


def render_route(card: dict, plan: dict) -> bytes:
    """Render a draft or frozen study snapshot without opening documents or external URLs."""
    _fonts()
    route, notes = _content(card, plan)
    buf = BytesIO()
    canvas = Canvas(buf, pagesize=landscape(A4), pageCompression=1, invariant=1, lang="ru-RU")
    canvas.setTitle("Маршрутная карта · ТехКонтроль")
    canvas.setAuthor("ТехКонтроль")
    canvas.setCreator("ТехКонтроль")
    total = len(route) + len(notes)
    operation = None
    for page, rows in enumerate([*route, *notes], 1):
        annex = page > len(route)
        canvas.setLineWidth(0.45)
        first = rows[0]
        continuation = not annex and (first[0] != "А" or not first[2][3])
        y = _header(canvas, card, plan, page, total, annex, operation if continuation else None)
        for pos, (symbol, widths, values, bold) in enumerate(rows, 3 if page == 1 else 1):
            fill = "#E4F0EC" if bold else None
            if annex:
                _line(canvas, y, widths, values, fill=fill, bold=bold)
            else:
                if symbol == "А" and values[3]:
                    operation = values[3]
                _line(
                    canvas, y, (11, *widths), [f"{symbol}{pos:02}", *values], fill=fill, bold=bold
                )
            y += STEP
        end = 188 if annex else 183 if page == 1 else 186
        while y < end:
            _line(canvas, y, REF if annex else (11, 262), ["", ""])
            y += STEP
        _footer(canvas, plan, annex)
        canvas.showPage()
    canvas.save()
    return buf.getvalue()
