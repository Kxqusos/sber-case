"""Printed route cases use invented labels, times, equipment and drawing IDs."""

from copy import deepcopy

import pypdfium2 as pdf

from app.route_pdf import render_route


def sample(count=1):
    card = {
        "series_id": "pr-042",
        "name": 'Вал <img src="/missing"/> & привод',
        "execution": "00",
        "figure": "1",
        "revision": 2,
        "version": 11,
        "input_version": 4,
        "author_id": "demo",
        "drawing_version_id": "synthetic-pdf",
        "updated_at": "2026-12-13T21:12:15Z",
        "fields": [
            {"field": "mass", "confirmed": True, "accepted": {"value": "3.5", "unit": "kg"}}
        ],
    }
    machine = {
        "machine": "Токарный станок",
        "model": "Стенд М-01",
        "page": 7,
        "table": "5",
        "row_number": "11",
        "evidence_id": "synthetic-machine",
    }
    tool = {
        "raw_name": "Резец проходной Ø25",
        "row_number": 3400,
        "row_id": "r3400",
        "quantity": "2",
        "unit": "pcs",
        "evidence_id": "synthetic-tool",
        "catalog_snapshot_id": "s15",
    }
    surface = {
        "id": "surface1",
        "name": "Шейка вала",
        "kind": "outer",
        "axis": "diameter",
        "nominal_mm": "50",
        "lower_mm": "-0.2",
        "upper_mm": "0",
        "source": "Эскиз детали, рис. 1",
        "evidence_id": "example-surface",
    }
    step = {
        "number": "005",
        "title": "Токарная обработка",
        "kind": "turning",
        "description": "Обработать поверхность по эскизу.",
        "surface": "Наружный диаметр",
        "machine": machine,
        "tools": [tool],
        "evidence_ids": ["example-dimension"],
        "references": [{"title": "Методика выбора", "page": 51, "evidence_id": "example-guide"}],
        "timing": {
            "basic_min": "1.45",
            "piece_min": "2.16",
            "setup_min": "10",
            "example": False,
            "components": [
                {
                    "rule": {
                        "label": "Вспомогательное действие",
                        "value": "0.5",
                        "unit": "min",
                        "source": "Учебная таблица, с. 15",
                    },
                    "quantity": 1,
                    "standard_id": "demo-auxiliary",
                    "version": 1,
                    "minutes": "0.5",
                }
            ],
        },
    }
    operation = {
        "shop": "2",
        "station": "1",
        "code": "4110",
        "transitions": [
            {
                "id": "tr",
                "title": "Точить шейку вала",
                "setup": "А",
                "method": "turning",
                "surface_id": "surface1",
                "allowance": {
                    "per_side_mm": "1",
                    "lower_mm": "-0.1",
                    "upper_mm": "0.1",
                    "source": "Замер заготовки",
                },
                "mode": {
                    "diameter_mm": "52",
                    "length_mm": "96",
                    "approach_mm": "2",
                    "overrun_mm": "2",
                    "count": 2,
                    "speed_m_min": "90",
                    "feed_mm_rev": "0.25",
                    "source": "Таблица режимов, строка 17",
                },
            }
        ],
    }
    result = {
        "basic_min": "1.45",
        "transitions": [
            {
                "id": "tr",
                "machine": machine,
                "tool": tool,
                "time_min": "1.45",
                "allowance": {
                    "before_mm": "52",
                    "after_mm": "50",
                    "minimum_mm": "0.95",
                    "maximum_mm": "1.15",
                },
                "mode": {
                    "speed_m_min": "89.85",
                    "rpm": "550",
                    "feed_mm_min": "137.5",
                    "time_min": "1.45",
                },
            }
        ],
    }
    plan = {
        "equipment_version_id": "synthetic-machines",
        "catalog_snapshot_id": "s15",
        "as_of": "2026-06-15",
        "batch_size": 25,
        "operations": [],
        "time_summary": {
            "complete": True,
            "example": False,
            "timed_count": count,
            "operation_count": count,
            "batch_size": 25,
            "unit_min": "2.56",
            "batch_min": "64",
            "batch_hours": "1.066667",
            "piece_min": "2.16",
            "setup_min": "10",
        },
        "engineering": {
            "inputs": {
                "blank": {
                    "shape": "round",
                    "material": "Сталь 45",
                    "density_kg_m3": "7850",
                    "source": "Учебный сертификат № 4",
                },
                "surfaces": [surface],
                "operations": [],
            },
            "blank": {
                "dimensions": {"diameter_mm": "52", "length_mm": "220"},
                "mass_kg": "3.667",
                "volume_cm3": "467.217",
            },
            "surfaces": [
                {"id": "surface1", "initial_mm": "52", "final_mm": "50", "total_per_side_mm": "1"}
            ],
            "operations": [],
            "complete": True,
            "issues": [],
        },
        "route_check": {"complete": True, "issues": []},
        "finalization": {
            "version": 11,
            "author": "Анна Тестова",
            "at": "2026-12-13T21:12:15Z",
            "designation": "МК-УЧ-0042",
        },
    }
    for i in range(count):
        ident = f"op{i}"
        plan["operations"].append(deepcopy(step | {"id": ident, "number": f"{(i + 1) * 5:03d}"}))
        for obj, record in (
            (plan["engineering"]["inputs"], operation),
            (plan["engineering"], result),
        ):
            row = deepcopy(record | {"id": ident})
            row["transitions"][0]["id"] = f"tr{i}"
            obj["operations"].append(row)
    return card, plan


def read(data):
    pages = []
    with pdf.PdfDocument(data) as document:
        for i, page in enumerate(document, 1):
            assert tuple(map(round, page.get_size())) == (842, 595)
            layer = page.get_textpage()
            content = " ".join(layer.get_text_bounded().split())
            assert f"Лист {i} из {len(document)}" in content
            assert "ТехКонтроль" in content and "допуск" in content
            assert "Учебный проект" not in content
            pages.append(content)
            layer.close()
            page.close()
    return pages


def test_route_with_sources_and_unsigned_approval():
    card, plan = sample()
    original = deepcopy(plan)
    data = render_route(card, plan)
    assert plan == original and data == render_route(card, plan)
    assert b"/URI" not in data and b"/JavaScript" not in data
    text = " ".join(read(data))
    for label in (
        "Маршрутная карта",
        "МК-УЧ-0042",
        "ПР-042",
        "Анна Тестова",
        "13.12.2026 21:12 UTC",
        'Вал <img src="/missing"/> & привод',
        "Токарный станок",
        "Стенд М-01",
        "М01",
        "М02",
        "А03",
        "Б04",
        "О05",
        "Т",
        "Сталь 45",
        "Установ А",
        "Резец проходной Ø25",
        "Точить шейку вала",
        "Шейка вала",
        "137,5 мм/мин",
        "2,16",
        "Тпз",
        "Тшт",
        "25 шт.",
        "64 мин",
        "Учебный сертификат № 4",
        "Таблица режимов, строка 17",
        "Замер заготовки",
        "Эскиз детали, рис. 1",
        "Учебная таблица, с. 15",
        "synthetic-pdf",
        "synthetic-machines",
        "example-dimension",
        "example-surface",
        "example-guide",
        "synthetic-tool",
        "3400",
    ):
        assert label in text, label
    assert "Черновик" not in text


def test_missing_draft_does_not_invent_sources_values_or_signatures():
    card, plan = sample()
    del plan["engineering"], plan["finalization"], plan["time_summary"]
    plan["operations"] = []
    plan["route_check"] = {"complete": False, "issues": [{"message": "Нужно уточнить заготовку."}]}
    text = " ".join(read(render_route(card, plan)))
    assert "Черновик" in text and "Нужно уточнить заготовку." in text
    assert "Согласовано" not in text and "Сталь 45" not in text
    assert "Токарная обработка" not in text and "Анна Тестова" not in text


def test_route_multi_sheet_repeats_table_headers_and_preserves_long_cells():
    card, plan = sample(16)
    card["name"] = "Образец ⌀5 \x00 № 5"
    step = plan["operations"][-1]
    step["description"] = "Ж" * 1900 + " Конец описания"
    step["timing"]["piece_min"] = "123456789012345678901234.009"
    args = plan["engineering"]["inputs"]["operations"][-1]
    args["transitions"][0]["title"] = "Щ" * 220 + " Конец перехода"
    args["transitions"][0]["mode"]["source"] = "Ш" * 222 + " Конец источника"
    pages = read(render_route(card, plan))
    assert len(pages) > 4
    route = [p for p in pages if "Код, наименование операции" in p]
    assert len(route) > 1 and "Форма 1б" in route[1]
    assert all("Код, наименование оборудования" in p and "Тпз" in p for p in route)
    text = " ".join(pages)
    for symbol, count in (("Ж", 1900), ("Щ", 220), ("Ш", 222)):
        assert text.count(symbol) >= count
    for label in ("Образец Ø5", "Конец перехода", "Конец описания", "Конец источника", "080"):
        assert label in text


def test_one_long_operation_keeps_transition_order_and_ignores_legacy_operating_mode():
    card, plan = sample()
    study = plan["engineering"]
    step = plan["operations"][0]
    step["calculation"] = {"inputs": {"regime_source": "Лишний режим"}, "time_min": "8888"}
    entries = study["inputs"]["operations"][0]["transitions"]
    computed = study["operations"][0]["transitions"]
    for i in range(1, 40):
        ident = f"aux-{i}"
        entries.append(
            {
                "id": ident,
                "title": f"Действие №{i}",
                "setup": "Б",
                "method": "manual",
                "manual_min": "0.02",
                "manual_source": f"Учебный замер {i}",
            }
        )
        computed.append({"id": ident, "time_min": "0.02"})
    pages = read(render_route(card, plan))
    assert "Продолжение операции 005" in pages[1]
    text = " ".join(pages)
    assert "Лишний режим" not in text
    assert "40. Установ Б" in text and "Учебный замер 39" in text
    assert text.index("Действие №19") < text.index("Действие №39")


def test_archived_norm_is_not_published_as_a_working_time():
    card, plan = sample()
    plan["operations"][0]["timing"]["example"] = True
    plan.pop("time_summary")
    text = " ".join(read(render_route(card, plan)))
    assert "Учебная таблица, с. 15" not in text
    assert "2,16" not in text


def test_partial_times_and_percentage_basis_are_explicit_in_draft():
    card, plan = sample(2)
    del plan["finalization"], plan["operations"][1]["timing"]
    plan["time_summary"].update(complete=False, timed_count=1)
    step = plan["operations"][0]
    step["timing"]["components"].append(
        {
            "rule": {
                "value": "5",
                "unit": "percent",
                "label": "Обслуживание",
                "source": "Тестовый пример 5",
            },
            "quantity": 1,
            "minutes": "0.1",
        }
    )
    pages = read(render_route(card, plan))
    assert all("Учтено 1 из 2" in page and "Черновик" in page for page in pages)
    assert "5 % от Топ = 0,1 мин" in " ".join(pages)


def test_maximum_sequence_includes_last_transition_and_its_source():
    card, plan = sample(60)
    for branch in (plan["engineering"], plan["engineering"]["inputs"]):
        for i, op in enumerate(branch["operations"]):
            op["transitions"] = [op["transitions"][0] | {"id": f"{i}-{j}"} for j in range(4)]
    with pdf.PdfDocument(render_route(card, plan)) as document:
        page = document[len(document) - 1]
        layer = page.get_textpage()
        text = " ".join(layer.get_text_bounded().split())
        assert f"Лист {len(document)} из {len(document)}" in text
        assert "300 / 4" in text and "Таблица режимов, строка 17" in text
        layer.close()
        page.close()


def test_analytic_allowance_and_transition_times_render_from_actual_engineering_study():
    from test_engineering_api import cut

    from app import engineering_math

    card, plan = sample()
    inputs = plan["engineering"]["inputs"]
    inputs["blank"]["length_mm"] = "125"
    inputs["surfaces"][0].update(id="face", nominal_mm="40", lower_mm="0")
    rough = cut("rough", 44, 500, "synthetic-machine")
    rough["allowance"].update(
        per_side_mm=None,
        lower_mm="-0.2",
        upper_mm="0.2",
        source="Учебный расчёт по таблице 4.2",
        analytic={
            "rz_um": "200",
            "defect_um": "200",
            "deviation_um": "300",
            "setup_um": "400",
            "method": "rotation",
        },
    )
    inputs["operations"][0]["transitions"] = [rough, cut("finish", 42, 625, "synthetic-machine")]
    result = engineering_math.calculate(engineering_math.EngineeringInput(**inputs))
    assert result["complete"]
    step = plan["operations"][0]
    computed = result["operations"][0]
    assert computed["basic_min"] == "1.8"
    for move in computed["transitions"]:
        move["machine"] = step["machine"]
        move["tool"] = step["tools"][0]
    plan["engineering"] = result
    del plan["time_summary"], plan["finalization"], step["timing"]
    text = " ".join(read(render_route(card, plan)))
    for label in (
        "Z на сторону 1 мм",
        "Zтр 0,9 мм",
        "Zном 1 мм",
        "Rz 200 мкм",
        "Учебный расчёт по таблице 4.2",
        "Т0 по переходам 1,8 мин",
        "Т0 1 мин",
        "Т0 0,8 мин",
        "Паспорт 13, с. 1",
        "Карта 3, с. 1",
    ):
        assert label in text, label
    assert "Z на сторону —" not in text
    assert text.count("на операцию 2 шт.") == 1


def test_draft_prints_reference_estimate_and_source_separately_from_cutting_time():
    from app import engineering_math as em

    card, plan = sample()
    inputs = plan["engineering"]["inputs"]
    inputs["blank"].update(length_mm="100", diameter_mm="55", density_kg_m3=None)
    inputs["surfaces"][0].update(lower_mm=None, upper_mm=None)
    tr = inputs["operations"][0]["transitions"][0]
    tr.update(
        mode=None,
        allowance=None,
        estimate={"length_mm": "12.5", "count": 2, "source": "Замер двух шеек, лист 2"},
    )
    study = em.calculate(em.EngineeringInput(**inputs))
    plan["engineering"] = study
    plan["route_check"] = {"complete": False, "issues": study["issues"]}
    del plan["time_summary"], plan["finalization"], plan["operations"][0]["timing"]
    text = " ".join(read(render_route(card, plan)))
    for label in (
        "Укрупнённая оценка",
        "Черновая обточка за один проход",
        "0,2125 мин",
        "В нормы не входит",
        "Замер двух шеек, лист 2",
        "прил. 1, с. 146",
        "0,17 × 50 × 12,5 × 2 / 1000",
        "Отклонения не заданы",
        "Плотность не задана",
    ):
        assert label in text, label
    for absent in (
        "Т0 0,2125",
        "Т0 по переходам",
        "Z на сторону 0",
        "исходный 50",
        "Таблица режимов, строка 17",
        "об/мин",
        "мм/мин",
    ):
        assert absent not in text, absent


def test_legacy_incomplete_surface_has_no_phantom_start_or_zero_allowance():
    card, plan = sample()
    study = plan["engineering"]
    study["surfaces"][0].update(initial_mm="50", total_per_side_mm="0")
    study["inputs"]["operations"][0]["transitions"][0]["allowance"] = None
    study["operations"][0]["transitions"][0]["allowance"] = None
    text = " ".join(read(render_route(card, plan)))
    assert "размер 50 мм" in text
    assert "исходный 50" not in text and "Z на сторону 0" not in text
