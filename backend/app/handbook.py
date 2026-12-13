"""Private DjVu reference corpus. Every passage belongs to one physical scan."""

import re
from collections import defaultdict
from pathlib import Path

from app import djvu
from app.reference_import import publish, run_cli

INDEX_VERSION = "djvu-3"
MAX_PASSAGE = 1050

# Match the section's own heading, not a page number, drawing name or a test answer.
_TOPICS = (
    ("blank", r"выбор заготов"),
    ("route", r"выбор варианта технологического маршрут"),
    ("machines", r"выбор (?:металлорежущих станков|универсального оборудован)"),
    ("allowance", r"расчет припуск"),
    ("cutting", r"расчет режимов резан"),
    ("timing", r"расчет технической нормы врем"),
    ("records", r"оформление технологической документ"),
    ("tooling", r"проектирования инструментальных налад"),
)
_HINTS = {
    "blank": r"заготов|способ получен|поковк|прокат",
    "route": r"маршрут|последовательност[ьи] операц",
    "machines": r"станк|станок|оборудован",
    "allowance": r"припуск",
    "cutting": r"режим\w* резан|скорост\w* резан|подач\w* (?:на|при)",
    "timing": r"тшт|тпз|тп-з|штучн|норм\w* врем|подготовительно-заключ|нормирован",
    "records": r"документ|оформ\w* (?:маршрутн|операционн)",
    "tooling": r"наладк|инструмент|оснастк",
}

# Navigation questions for the engineer, never a proof of machine suitability.
_WHY = {
    "blank": "Сопоставьте материал и конструкцию детали, серийность выпуска и способ получения заготовки.",
    "route": "Сравните затраты на варианты маршрута до выбора последовательности обработки.",
    "machines": "Одного габарита недостаточно. Сверьте метод обработки, точность, шероховатость и припуск.",
    "allowance": "Для расчёта припуска уточните маршрут и способ получения заготовки.",
    "cutting": "Соберите сведения о станке, способе обработки и детали перед расчётом режимов.",
    "timing": "Разделите время на деталь и на подготовку партии. Для расчёта нужны условия операции и нормативы.",
    "records": "Сверьте состав маршрутных и операционных документов с требованиями предприятия.",
    "tooling": "Проверьте совместимость режущего и вспомогательного инструмента в выбранной наладке.",
}


def _links_for(step):
    match step["kind"]:
        case "preparation" | "casting":
            return ("blank", "allowance", "route")
        case "turning" | "milling" | "threading" | "drilling":
            return ("machines", "tooling", "cutting")
        case "inspection":
            return ("records", "timing")
        case _:
            return ("route", "records")


def attach_references(db, project_id, steps):
    """Resolve the actual indexed heading and source in this project on every read."""
    from sqlalchemy import text

    from app import retrieval

    records = db.execute(
        text(f"""
        SELECT DISTINCT ON (f.metadata->>'topic')
            f.evidence_id, f.document_version_id, f.metadata,
            CAST(e.address->>'page' AS integer) AS page
        {retrieval.FRAGMENTS}
        WHERE {retrieval.ORIGINAL}
            AND d.kind='handbook' AND f.kind='handbook'
            AND f.metadata->>'anchor'='true' AND f.metadata->>'topic' IS NOT NULL
            AND e.address->>'type'='djvu'
        ORDER BY f.metadata->>'topic',d.created_at DESC,d.version_id,page,f.evidence_id
    """),
        {"project": project_id, "revision": retrieval.INDEX_VERSION},
    ).mappings()
    anchors = {}
    for row in records:
        meta = row["metadata"]
        topic = meta["topic"]
        if topic not in _WHY or not meta.get("title"):
            continue
        title = meta["title"]
        if meta.get("section"):
            title = f"§ {meta['section']}. {title}"
        anchors[topic] = {
            "evidence_id": row["evidence_id"],
            "document_version_id": row["document_version_id"],
            "page": row["page"],
            "section": meta.get("section"),
            "title": title,
            "topic": topic,
            "reason": _WHY[topic],
        }
    for step in steps:
        step["references"] = [anchors[key] for key in _links_for(step) if key in anchors]


def topics(query):
    lowered = query.casefold().replace("ё", "е")
    return [key for key, pattern in _HINTS.items() if re.search(pattern, lowered)]


def _prepare(path, preview):
    pages = djvu.inspect_book(path)
    preview.write_bytes(djvu.render_page(path, 1, 1000))
    return pages


def import_handbook(data: bytes, filename: str):
    return publish(data, filename, kind="handbook", suffix=".djvu", prepare=_prepare)


def _clean(raw, page):
    # Discard only an isolated footer matching the physical page. Never
    # concatenate pages, even if a word or formula appears to continue.
    raw = re.sub(rf"\n[ \t]*{page}\s*$", "", raw)
    raw = re.sub(r"(?<=[а-яё])[-\u00ad][ \t]*\r?\n[ \t]*(?=[а-яё])", "", raw)
    return " ".join(raw.split())


def _passages(body):
    while len(body) > MAX_PASSAGE:
        stop = max(body.rfind(sep, 410, MAX_PASSAGE) for sep in (". ", "! ", "? "))
        if stop < 410:
            stop = body.rfind(" ", 400, MAX_PASSAGE)
        cut = stop + 1 if stop >= 0 else MAX_PASSAGE
        yield body[:cut].strip()
        body = body[cut:].lstrip()
    if body:
        yield body


def _heading(label, body):
    """Use a bookmark only if its heading can be located in the original text."""
    number = re.match(r"^(\d+\.\d+)\.?\s+", label)
    title = label[number.end() :] if number else label
    words = re.findall(r"[а-яёa-z]+", title.casefold().replace("ё", "е"))
    if not words:
        return None
    pattern = r"\W+".join(re.escape(word) for word in words[:6])
    found = re.search(r"(?<!\w)" + pattern + r"(?!\w)", body.casefold().replace("ё", "е"))
    if not found:
        return None
    start = found.start()
    if number:
        prefix = re.search(r"(?<![\d.])(\d+\.\d+)\.?\s*$", body[:start])
        if prefix:
            if prefix[1] != number[1]:
                return None
            start = prefix.start()
    meta = {"title": title}
    if number:
        meta["section"] = number[1]
    normal = " ".join(words)
    area = body[found.start() : found.start() + len(title) + 25].casefold().replace("ё", "е")
    for code, query in _TOPICS:
        if re.search(query, normal) and re.search(query, area):
            meta["topic"] = code
            break
    return start, meta


def split_pages(pages, bookmarks):
    """The last matching bookmark on a page supersedes its enclosing chapter."""
    outline = defaultdict(list)
    for number, title in bookmarks:
        outline[number].append(title)
    current = {}
    for number, raw in enumerate(pages, 1):
        body = _clean(raw, number)
        marks = []
        for title in outline[number]:
            marker = _heading(title, body)
            if marker:
                marks.append(marker)
        # A chapter heading can share a page with the first subsection. The
        # chapter title must not be attributed to the preceding subsection.
        if (outline[number] and not marks) or re.match(r"^глава\s+\d+\b", body, re.IGNORECASE):
            current = {}
        starts = [(0, current), *sorted(marks, key=lambda pair: pair[0])]
        for i, (start, header) in enumerate(starts):
            end = starts[i + 1][0] if i + 1 < len(starts) else len(body)
            current = header
            for index, passage in enumerate(_passages(body[start:end].strip())):
                if not passage:
                    continue
                metadata = dict(header)
                if i and not index:
                    metadata["anchor"] = "true"
                yield {
                    "kind": "handbook",
                    "text": passage,
                    "address": {"type": "djvu", "page": number},
                    "metadata": metadata,
                }


def chunks(path: Path, pages: int):
    return split_pages(djvu.read_text(path, pages), djvu.outline(path))


if __name__ == "__main__":
    run_cli(import_handbook, "handbook.djvu")
