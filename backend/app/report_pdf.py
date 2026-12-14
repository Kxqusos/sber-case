"""Private, printable draft. No file names or drawing data go into PDF metadata."""

import re
from datetime import UTC, date, datetime
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import (
    CondPageBreak,
    LongTable,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    TableStyle,
)

INK, TEAL, MUTED = "#122B34", "#05725F", "#47616A"
WIDTH, HEIGHT = A4
MARGIN = 40
AREA = WIDTH - 2 * MARGIN
REG, BOLD = "Golos", "GolosBold"
NAMES = {
    "length": "Длина",
    "contact_patch": "Прилегание",
    "material": "Материал",
    "mass": "Масса",
    "shaft_end": "Конец вала",
    "thread": "Резьба",
    "diameter": "Размер ØД",
    "coating": "Покрытие поверхности Л",
    "nitriding": "Азотирование",
    "substitutes": "Материалы-заменители",
    "casting_accuracy": "Точность отливки",
    "prohibited_defects": "Запрет дефектов",
    "allowed_defects": "Допустимые дефекты",
    "execution": "Исполнение",
    "ruleset": "Выпуск",
}
UNITS = {"mm": "мм", "kg": "кг", "pcs": "шт.", "set": "компл."}
ACTIONS = {
    "confirm": "Подтверждено",
    "correct": "Исправлено",
    "request_clarification": "Запрошено уточнение",
    "reopen": "Открыто повторно",
    "dismiss": "Замечание отклонено",
}
BLOCKERS = {
    "rules_unavailable": "Утверждённый профиль стандартов недоступен.",
    "rule_failed": "Есть расхождения по правилам проверки.",
    "rule_needs_review": "Часть проверок требует уточнения.",
    "open_findings": "Остались открытые замечания.",
    "unconfirmed_fields": "Не все поля подтверждены.",
    "tool_selection_required": "Позиция склада не подтверждена.",
    "job_pending": "Проверка продолжается.",
    "not_checked": "Сверка ещё не выполнена.",
}


def _stamp(value):
    if not value:
        return "—"
    return datetime.fromisoformat(value).astimezone(UTC).strftime("%d.%m.%Y %H:%M UTC")


def _measure(value, unit=None):
    if value is None:
        return "—"
    if re.fullmatch(r"[+-]?\d+(?:\.\d+)?", str(value)):
        value = str(value).replace(".", ",").replace("-", "−")
    return f"{value} {UNITS.get(unit, unit)}" if unit else str(value)


def _value(item):
    if not item or item.get("value") is None:
        return "—"
    lines = [_measure(item["value"], item.get("unit"))]
    for key, label in (("lower", "Нижнее"), ("upper", "Верхнее")):
        if item.get(key) is not None:
            lines.append(label + " " + _measure(item[key], item.get("unit")))
    if item.get("scope"):
        lines.append(item["scope"])
    return "\n".join(lines)


def _p(text, size=9, color=INK, bold=False, **style):
    # Dynamic strings are text, including anything which looks like ReportLab markup.
    safe = re.sub(r"[\x00-\x09\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", " ", str(text))
    safe = safe.replace("⌀", "Ø").replace("\uf0c7", "Ø")
    return Paragraph(
        escape(safe).replace("\n", "<br/>"),
        ParagraphStyle(
            "draft",
            fontName=BOLD if bold else REG,
            fontSize=size,
            leading=size * 1.36,
            textColor=HexColor(color),
            **style,
        ),
    )


def _table(headers, proportions, rows):
    cells = [[_p(label, 8, "#FFFFFF", True) for label in headers]]
    # Split very long values *before* pagination. One untrusted cell can span several pages.
    for row in rows:
        chunks = [
            [cell[i : i + 280] for i in range(0, len(cell), 280)] or [""]
            for cell in (
                " ".join(str(item).split()) if str(item).count("\n") > 8 else str(item)
                for item in row
            )
        ]
        for n in range(max(map(len, chunks))):
            cells.append(
                [
                    _p(group[n] if n < len(group) else "", 8.6, INK if i else TEAL, not i)
                    for i, group in enumerate(chunks)
                ]
            )
    return LongTable(
        cells,
        colWidths=[AREA * weight / sum(proportions) for weight in proportions],
        repeatRows=1,
        style=TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), HexColor(INK)),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [HexColor("#F0F6F5"), HexColor("#FFFFFF")]),
                ("LINEBELOW", (0, 1), (-1, -1), 0.35, HexColor("#D4E1E0")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]
        ),
    )


class _DraftCanvas(Canvas):
    def showPage(self):
        # A forward form reference prints the final count without replaying sensitive content.
        self.setFillColor(HexColor(INK))
        self.setFont(BOLD, 13)
        self.drawString(MARGIN, HEIGHT - 40, "ТехКонтроль")
        self.setFont(REG, 9)
        self.drawString(MARGIN + 104, HEIGHT - 40, "Внутренний лист сверки")
        self.setFillColor(HexColor("#FFF0D6"))
        self.roundRect(WIDTH - MARGIN - 90, HEIGHT - 47, 90, 24, 6, fill=1, stroke=0)
        self.setFillColor(HexColor("#874806"))
        self.setFont(BOLD, 10)
        self.drawCentredString(WIDTH - MARGIN - 45, HEIGHT - 39, "Черновик")
        self.setStrokeColor(HexColor("#CEDCDB"))
        for y in (HEIGHT - 59, 49):
            self.line(MARGIN, y, WIDTH - MARGIN, y)
        self.setFillColor(HexColor(MUTED))
        self.setFont(REG, 8)
        self.drawString(
            MARGIN, 32, "Не разрешает производство, не резервирует и не списывает инструмент."
        )
        self.drawRightString(WIDTH - MARGIN - 16, 32, f"Страница {self.getPageNumber()} из")
        self.doForm("total")
        super().showPage()

    def save(self):
        total = self.getPageNumber() - 1
        self.beginForm("total")
        self.setFillColor(HexColor(MUTED))
        self.setFont(REG, 8)
        self.drawString(WIDTH - MARGIN - 13, 32, str(total))
        self.endForm()
        super().save()


def _location(item):
    a = item["address"]
    if a["type"] == "sheet":
        first = f"{a['column_from']}{a['row_from']}"
        last = f"{a['column_to']}{a['row_to']}"
        return f"{a['sheet']} · {first}:{last}"
    if a["type"] == "pdf":
        x, y, w, h = a["bbox"]
        area = " × ".join(_measure(f"{v * 100:.2f}", "%") for v in (w, h))
        origin = " / ".join(_measure(f"{v * 100:.2f}", "%") for v in (x, y))
        figure = f" · рис. {item['figure']}" if item.get("figure") else ""
        return f"Лист {a['page']}{figure}\n{origin} · {area}"
    return " · ".join(str(v) for k, v in a.items() if k != "type")


def render_draft(card: dict, source: dict, evidence: dict[str, dict], events: list[dict]) -> bytes:
    """Render a snapshot, keeping unconfirmed proposals separate from human decisions."""
    fonts = Path(__file__).with_name("fonts")
    if REG not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(REG, str(fonts / "golos-regular.ttf")))
        pdfmetrics.registerFont(TTFont(BOLD, str(fonts / "golos-bold.ttf")))
    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=MARGIN - 6,
        rightMargin=MARGIN - 6,
        topMargin=68,
        bottomMargin=60,
        title="Лист сверки · Черновик",
        author="ТехКонтроль",
    )
    story = []
    refs = {}

    def links(ids):
        return " ".join(f"[{refs.setdefault(i, len(refs) + 1)}]" for i in ids or [])

    def section(text):
        story.extend(
            [
                CondPageBreak(115),
                Spacer(1, 13),
                _p(text, 12, INK, True, keepWithNext=True, spaceAfter=7),
            ]
        )

    number = re.sub("^pr-", "ПР-", card["series_id"])
    author = source.get("author_name") or card["author_id"]
    story.extend(
        [
            _p(
                f"{number}   /   Редакция {card['revision']}   /   Версия {card['version']}",
                10,
                TEAL,
                True,
            ),
            _p(card["name"], 23, INK, True, spaceBefore=3, spaceAfter=3),
            _p(
                f"Исполнение {card['execution']}   ·   Рисунок {card['figure']}   ·   "
                f"Автор {author}   ·   {_stamp(source.get('generated_at'))}",
                9,
                MUTED,
            ),
        ]
    )
    reasons = [BLOCKERS.get(b, b) for b in card.get("blockers", [])]
    if reasons:
        story.append(
            _p(
                "Выпуск заблокирован. " + " ".join(reasons),
                9,
                "#78440A",
                spaceBefore=12,
                spaceAfter=5,
                backColor=HexColor("#FFF3DE"),
                borderPadding=5,
            )
        )

    section("Данные чертежа")
    field_rows = []
    for field in card["fields"]:
        if groups := field.get("thread_groups"):
            for index, group in enumerate(groups, 1):
                field_rows.append(
                    [
                        f"Резьба · {index}",
                        field.get("raw_value") or "—",
                        group["raw_text"] + " " + links([group["evidence_id"]]),
                        group["value"] if group["confirmed"] else "Сверить по чертежу",
                    ]
                )
            continue
        proposed = field.get("proposed") or {}
        accepted = field.get("accepted") if field["confirmed"] else {}
        raw = _measure(field["raw_value"], field.get("unit"))
        field_rows.append(
            [
                NAMES.get(field["field"], field["field"]),
                raw + " " + links(field.get("evidence_ids")),
                _value(proposed) + " " + links(proposed.get("evidence_ids")),
                _value(accepted) + " " + links(accepted.get("evidence_ids"))
                if accepted
                else "Не подтверждено",
            ]
        )
    if field_rows:
        story.append(
            _table(["Поле", "В карточке", "Предложение", "Принято"], [21, 21, 29, 29], field_rows)
        )
    else:
        story.append(_p("Поля ещё не заполнены."))
    section("Замечания")
    states = {"open": "Открыто", "resolved": "Устранено", "dismissed": "Отклонено"}
    issues = sorted(card["findings"], key=lambda f: f["state"] != "open")
    if issues:
        rows = [
            [
                states[f["state"]],
                NAMES.get(f["field"], f["field"]),
                f["message"] + " " + links(f["evidence_ids"]),
            ]
            for f in issues
        ]
        story.append(_table(["Состояние", "Поле", "Наблюдение"], [19, 23, 58], rows))
    else:
        story.append(_p("В карточке нет зарегистрированных замечаний.", 9, MUTED))

    section("Заявка на инструмент")
    tool = card.get("tool_request") or {}
    selected = card.get("selected_tool")
    as_of = (
        date.fromisoformat(source["as_of"]).strftime("%d.%m.%Y")
        if source.get("as_of")
        else "не загружен"
    )
    story.append(_p(f"Снимок склада · {as_of}", 9, MUTED, spaceAfter=6))
    if tool:
        quantity = _measure(tool.get("quantity"), tool["unit"])
        position = selected["raw_name"] if selected else "Не выбрана"
        available = _measure(selected["available"], tool["unit"]) if selected else "—"
        if selected:
            row_number = selected["selection"]["row_id"].removeprefix("r")
            position += f" · Строка {row_number} " + links(["stock-" + row_number])
        row = [tool["marking"] + " " + links([tool["evidence_id"]]), quantity, position, available]
        story.append(_table(["Выноска", "Заявка", "Позиция", "Остаток"], [19, 16, 49, 16], [row]))
    else:
        story.append(_p("Потребность не указана. Позиция не выбрана."))

    if source.get("rules") and source.get("ruleset"):
        profile = source["ruleset"]
        section("Проверки по ЕСКД")
        story.append(
            _p(
                f"{profile['name']} · {profile['edition']} · {profile['id']}. "
                "Результаты относятся только к отдельным признакам.",
                9,
                MUTED,
                spaceAfter=7,
            )
        )
        labels = {
            "passed": "Проверено",
            "needs_review": "Уточнить",
            "failed": "Расхождение",
            "unavailable": "Недоступно",
        }
        registry = {rule["code"]: rule for rule in profile["rules"]}
        rows = []
        for result in source["rules"]:
            rule = registry.get(result["rule_code"])
            reference = f"{rule['edition']}\n{rule['clause']}" if rule else "Редакция недоступна"
            rows.append(
                [
                    NAMES.get(result["field"], result["field"]),
                    reference,
                    labels.get(result["status"], "Уточнить"),
                    result["message"] + " " + links(result["evidence_ids"]),
                ]
            )
        story.append(
            _table(["Поле", "Ориентир", "Результат", "Наблюдение"], [19, 26, 17, 38], rows)
        )

    section("Пределы проверки")
    checks = []
    if card.get("check_run_id"):
        checks.append("Проверены подтверждения полей.")
    if selected:
        checks.append("Для выбранной позиции сверены маркировка, единица и остаток на дату снимка.")
    checks.append("Нормативный контроль по ГОСТ не выполнен.")
    story.append(_p(" ".join(checks), 9, MUTED))
    section("Решения по версиям")
    decisions = []
    for event in reversed(events):
        actor = author if event.get("actor_id") == card["author_id"] else event.get("actor_id")
        stamp = f"Версия {event['version']} · {actor or 'Система'}\n{_stamp(event['occurred_at'])}"
        for change in event.get("decisions", []):
            key = change.get("field", "")
            text = [NAMES.get(key, key), ACTIONS[change["action"]]]
            if "value" in change:
                text.append(_value(change))
            text += [
                change.get("reason"),
                change.get("question"),
                links(change.get("evidence_ids")),
            ]
            decisions.append([stamp, " · ".join(filter(None, text))])
        if event["event_type"] == "tool_selected":
            decisions.append(
                [
                    stamp,
                    "Выбор инструмента · "
                    + event.get("reason", "")
                    + " "
                    + links(event.get("evidence_ids")),
                ]
            )
    if decisions:
        story.append(
            _table(["Версия, исполнитель и время", "Действие и основание"], [34, 66], decisions)
        )
    else:
        story.append(_p("Решения пока не зафиксированы.", 9, MUTED))

    section("Источники")
    story.append(
        _p(
            f"{source['filename']} · Редакция {source.get('revision', 1)} · Листов {source['pages']}",
            9,
            INK,
            True,
        )
    )
    story.append(_p("SHA-256 чертежа · " + source["sha256"], 7.6, MUTED, spaceAfter=7))
    if refs:
        story.append(
            _p(
                "На листе указаны X / Y от левого верхнего угла и ширина × высота в процентах.",
                8,
                MUTED,
                spaceAfter=6,
            )
        )
        rows = []
        for id_, n in refs.items():
            item = evidence.get(id_)
            address = _location(item) if item else "Адрес недоступен"
            quote = item.get("raw_text") if item else None
            rows.append([f"[{n}]", address, quote or "См. выделенную область оригинала."])
        story.append(_table(["№", "Адрес", "Запись источника"], [8, 41, 51], rows))
    doc.build(story, canvasmaker=_DraftCanvas)
    return buf.getvalue()
