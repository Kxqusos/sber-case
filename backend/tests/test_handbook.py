from app.handbook import MAX_PASSAGE, split_pages


def test_physical_pages_and_boundaries_with_multiple_headings():
    first = "2.3. Выбор заготовки"
    second = "2.4. Выбор варианта технологического маршрута"
    chapter = "Глава 3. Выбор металлорежущих станков"
    third = "3.1. Выбор универсального оборудования"
    pages = [
        "",
        first + "\nВарианты заго-\nтовки.\n2",
        "Окончание текста. " + second + "\nСравним маршруты.",
        chapter.upper() + "\n" + third + "\nУсловия выбора.",
        "Продолжение раздела.",
        "3.8. Расчет припусков",
        "Текст после несовпадающей закладки.",
    ]
    outline = [(2, first), (3, second), (4, chapter), (4, third), (6, "3.2. Расчет припусков")]
    hits = list(split_pages(pages, outline))
    assert [h["address"]["page"] for h in hits] == [2, 3, 3, 4, 4, 5, 6, 7]
    assert hits[0]["text"].endswith("Варианты заготовки.")
    assert [h["metadata"].get("section") for h in hits] == [
        "2.3",
        "2.3",
        "2.4",
        None,
        "3.1",
        "3.1",
        None,
        None,
    ]
    assert [i for i, h in enumerate(hits) if h["metadata"].get("anchor")] == [0, 2, 4]
    assert hits[4]["metadata"]["topic"] == "machines"


def test_split_limits_and_single_anchor_on_a_long_page():
    title = "4.1. Расчет припусков"
    text = "Сведения о заготовке. " * 120 + "а" * 2500
    hits = list(split_pages([title + " " + text], [(1, title)]))
    assert len(hits) > 4
    assert all(0 < len(h["text"]) <= MAX_PASSAGE for h in hits)
    assert all(h["metadata"]["section"] == "4.1" for h in hits)
    assert [h for h in hits if "anchor" in h["metadata"]] == hits[:1]
    assert "".join(h["text"] for h in hits).replace(" ", "") == (title + text).replace(" ", "")
