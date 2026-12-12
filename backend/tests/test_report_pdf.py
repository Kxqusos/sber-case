"""Printed content checks for FR-15 / AT-13 and the layout part of AT-15."""

import pypdfium2 as pdf

from app.report_pdf import render_draft


def test_a4_draft_preserves_sources_decisions_and_print_boundaries():
    reading = {
        "value": "179.6",
        "unit": "mm",
        "lower": "-0.2",
        "upper": "0",
        "evidence_ids": ["length"],
    }
    source = {
        "author_name": "Анна Котова",
        "generated_at": "2026-12-12T10:15:01Z",
        "as_of": "2026-06-15",
        "pages": 2,
        "filename": "Чертёж.pdf",
        "sha256": "a" * 64,
    }
    card = {
        "name": 'Вал <img src="/missing"/> & привод',
        "author_id": "anna",
        "series_id": "pr-024",
        "revision": 1,
        "version": 3,
        "execution": "00",
        "figure": "1",
        "blockers": ["open_findings", "rules_unavailable"],
        "fields": [
            {
                "field": "length",
                "raw_value": "199,6",
                "unit": "mm",
                "confirmed": True,
                "accepted": reading,
            }
        ],
        "findings": [
            {
                "state": "open",
                "field": "contact_patch",
                "message": "Требование не учтено. Сверьте ⌀23,5H6 с пунктом 5.",
                "evidence_ids": ["note"],
            }
        ],
        "tool_request": {
            "unit": "pcs",
            "marking": "М5-6Н",
            "quantity": "2",
            "evidence_id": "thread",
        },
        "selected_tool": {
            "selection": {"row_id": "r1259"},
            "raw_name": "Метчик М5 6Н",
            "available": "14",
        },
    }
    event = {
        "event_type": "decisions",
        "actor_id": "anna",
        "version": 2,
        "occurred_at": "2026-12-12T10:14:00Z",
        "decisions": [
            {"field": "length", "action": "correct", "reason": "Сверено по рисунку 1", **reading}
        ],
    }
    drawing = {"type": "pdf", "page": 2, "bbox": [0.25, 0.1, 0.05, 0.05]}
    evidence = {
        "length": {"address": drawing, "figure": "1", "raw_text": "179,6−0,2"},
        "note": {"address": drawing, "raw_text": "≥ 80%\x00 " + "Ш" * 3800 + " конец записи"},
        "thread": {"address": drawing, "raw_text": "М5-6Н"},
        "stock-1259": {
            "address": {
                "type": "sheet",
                "sheet": "Лист1",
                "row_from": 1259,
                "row_to": 1259,
                "column_from": "A",
                "column_to": "B",
            },
            "raw_text": "Метчик",
        },
    }

    pages = []
    with pdf.PdfDocument(render_draft(card, source, evidence, [event])) as doc:
        assert len(doc) > 1
        for number, page in enumerate(doc, 1):
            assert tuple(map(round, page.get_size())) == (595, 842)
            layer = page.get_textpage()
            content = " ".join(layer.get_text_bounded().split())
            assert "Черновик" in content
            assert f"Страница {number} из {len(doc)}" in content
            assert "не резервирует" in content
            pages.append(content)
            layer.close()
            page.close()
    text = " ".join(pages)
    for expected in (
        'Вал <img src="/missing"/> & привод',
        "ПР-024",
        "Исполнение 00",
        "12.12.2026 10:15 UTC",
        "199,6 мм",
        "179,6 мм",
        "Нижнее −0,2 мм",
        "Верхнее 0 мм",
        "Сверено по рисунку 1",
        "Требование не учтено",
        "Ø23,5H6",
        "Выпуск заблокирован",
        "Снимок склада · 15.06.2026",
        "Строка 1259",
        "2 шт.",
        "14 шт.",
        "Лист1 · A1259:B1259",
        "Лист 2 · рис. 1",
        "≥ 80%",
        "конец записи",
    ):
        assert expected in text
    assert text.count("Ш") == 3800
