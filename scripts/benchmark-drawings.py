"""Локальная проверка чтения выносок и справочных оценок. Без сервера и модели."""

import argparse
import json
import os
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
# Importing the application constructs a lazy SQLAlchemy engine. Never consult
# the user's connection or open a database for this stand-alone calculation.
os.environ["DATABASE_URL"] = "postgresql+psycopg://postgres@/offline?host=/dev/null"
from app import drawing, engineering_math, surface_routing

ANGLES = (0, 90, 180, 270)
WIDTH, HEIGHT = 820, 620
D = Decimal


@dataclass(frozen=True)
class Case:
    text: str
    kind: str | None = None
    size: str | None = None
    fit: str | None = None
    count: int | None = None
    length: str | None = None
    pitch: str | None = None
    limits: tuple[str | None, str | None] = (None, None)
    # Independent reference, Gorbatsevich & Shkred 2007, appendix 1, pp. 146–147.
    coefficient: str | None = None

    def expected(self):
        return (
            self.kind,
            self.size,
            self.fit,
            self.count,
            self.length,
            self.pitch,
            *self.limits,
        )

    def minutes(self):
        if self.coefficient:
            return (
                D(self.coefficient) * D(self.size) * D(self.length) * self.count / 1000
            )


# Answers are only used after extraction. Each block occupies one sheet.
BLOCKS = {
    "holes": [
        Case(
            "7 отв. Ø13 глуб. 15,8", "hole", "13", None, 7, "15.8", coefficient="0.52"
        ),
        Case(
            "3 отв. Ø9,4±0,1 глуб. 21",
            "hole",
            "9.4",
            None,
            3,
            "21",
            None,
            ("-0.1", "0.1"),
            "0.52",
        ),
        Case(
            "2 отверстия Ø18 глубина 17 мм",
            "hole",
            "18",
            None,
            2,
            "17",
            coefficient="0.52",
        ),
        Case("5 отв. Ø6.8 мм L=11", "hole", "6.8", None, 5, "11", coefficient="0.52"),
    ],
    "taps": [
        Case("9 отв. М10-6Н глуб. 14", "tap", "10", "6Н", 9, "14", coefficient="0.4"),
        Case(
            "6 отв. M16x2-6H глубина 22",
            "tap",
            "16",
            "6H",
            6,
            "22",
            "2",
            coefficient="0.4",
        ),
        Case(
            "3 отв. М24×3-7Н L=32", "tap", "24", "7Н", 3, "32", "3", coefficient="0.4"
        ),
        Case("4 отв. M6-6H глуб. 8", "tap", "6", "6H", 4, "8"),
    ],
    "fits": [
        Case(
            "Ø33h7 (0/−0,025) L=16",
            "outer",
            "33",
            "h7",
            None,
            "16",
            None,
            ("-0.025", "0"),
        ),
        Case("Ø55H8(+0,046)", "hole", "55", "H8"),
        Case("Ø68k6", "outer", "68", "k6"),
        Case("Ø74,5H7", "hole", "74.5", "H7"),
    ],
    "incomplete": [
        Case("M36×2-6g L=12", "thread", "36", "6g", None, "12", "2"),
        Case("8 отв. М14х1,5-6Н", "tap", "14", "6Н", 8, None, "1.5"),
        Case("Наружный Ø67 ±0,3", "outer", "67", limits=("-0.3", "0.3")),
        Case("Отверстие Ø22 глуб. 51", "hole", "22", None, None, "51"),
    ],
    "wording": [
        Case(
            "6 отв. Ø8 глубиной 28 мм", "hole", "8", None, 6, "28", coefficient="0.52"
        ),
        Case("Наружный Ø27 длиной 54 мм", "outer", "27", None, None, "54"),
        Case(
            "3 отв. M20-6H длина резьбы 19",
            "tap",
            "20",
            "6H",
            3,
            "19",
            coefficient="0.4",
        ),
        Case("Внутренний Ø40H7 длина участка 26", "hole", "40", "H7", None, "26"),
    ],
    "ambiguous": [
        Case("Ø72"),
        Case("Ø18H7 или Ø26H7"),
        Case("2 отв. Ø36h7 глуб. 18"),
        Case("3 отв. М14-6H глуб. 12 или 17"),
    ],
    "reject": [
        Case("Не обрабатывать Ø57h8"),
        Case("2 отв. Ø16 глуб. 0"),
        Case("Р6М5-6Н"),
        Case("4 отв. Ø15 глуб. 3 см"),
    ],
    "inches": [
        Case("Ø12h7"),
        Case("5 отв. Ø14 глуб. 25"),
        Case("Ø23H7"),
        Case("3 отв. М12-6H глуб. 25"),
    ],
}

PARTS = (("s1", "00", "1"), ("s2", "03", "2"), ("h1", "00", "1"), ("h2", "00", "1"))


def render(path, block, angle):
    pdf = Canvas(str(path), pagesize=(WIDTH, HEIGHT))
    pdf.setFont("TestGolos", 11)
    pdf.drawString(
        40, 35, "Все размеры в дюймах" if block == "inches" else "Все размеры в мм"
    )
    centres = []
    for i, case in enumerate(BLOCKS[block]):
        x, y = (140 + i * 180, 325) if angle % 180 else (410, 125 + 120 * i)
        centres.append((x / WIDTH, 1 - y / HEIGHT))
        pdf.saveState()
        pdf.translate(x, y)
        pdf.rotate(angle)
        pdf.line(-149, -27, -127, -4)
        pdf.line(-127, -4, 127, -4)
        pdf.drawCentredString(0, 0, case.text)
        pdf.restoreState()
    pdf.showPage()
    pdf.save()
    return centres


def key(mark):
    return tuple(
        mark.get(k)
        for k in (
            "kind",
            "nominal_mm",
            "fit",
            "count",
            "length_mm",
            "pitch_mm",
            "lower_mm",
            "upper_mm",
        )
    )


def extract(path, execution, figure, repeats, timing):
    first = None
    for run in range(repeats):
        start = perf_counter()
        marks = drawing.analyze(path, 1).surfaces(execution, figure)
        timing.append(perf_counter() - start)
        if run and marks != first:
            raise RuntimeError("Разные результаты повторного разбора.")
        if not run:
            first = marks
    return first


def calculate(marks):
    """Supply only synthetic link IDs and empty operation shells, without any SQL."""
    grouped = defaultdict(list)
    candidates = []
    for i, item in enumerate(marks):
        eid = f"loc-{i}"
        mark = {**item, "text": item["raw_text"], "evidence_id": eid}
        op = surface_routing._group(mark, {})
        grouped[op].append(eid)
        candidates.append({**mark, "operation_id": op})
    if not candidates:
        return {}
    plan = {
        "version": 1,
        "equipment_version_id": None,
        "operations": [
            {"id": op, "kind": op, "evidence_ids": links}
            for op, links in grouped.items()
        ],
    }
    pairs = surface_routing.suggestions({"surface_marks": marks}, plan, candidates)[
        "suggestions"
    ]
    inputs = engineering_math.EngineeringInput(
        surfaces=[s["surface"] for s in pairs],
        operations=[
            {
                "id": op,
                "shop": "",
                "code": "",
                "station": "",
                "transitions": [
                    s["transition"] for s in pairs if s["operation_id"] == op
                ],
            }
            for op in grouped
        ],
    )
    results = engineering_math.calculate(inputs)
    move_to_zone = {
        s["transition"]["id"]: int(s["surface"]["evidence_id"].split("-")[1])
        for s in pairs
    }
    estimates = {}
    for op in results["operations"]:
        if op["basic_min"] is not None:
            raise RuntimeError("Укрупнённая оценка попала в основное время.")
        for row in op["transitions"]:
            if est := row.get("estimate"):
                estimates[move_to_zone[row["id"]]] = D(est["time_min"])
    return estimates


def score(path, group, angle, repeats, timing):
    centres = render(path, group, angle)
    marks = extract(path, "00", "1", repeats, timing)
    estimates = calculate(marks)
    found = defaultdict(list)
    result = Counter()
    for i, mark in enumerate(marks):
        x, y, w, h = mark["bbox"]
        zone = [
            j
            for j, (cx, cy) in enumerate(centres)
            if abs(cx - x - w / 2) < 0.04 and abs(cy - y - h / 2) < 0.04
        ]
        if len(zone) == 1:
            found[zone[0]].append(i)
        else:
            result["outside"] += 1
            result["extra_estimates"] += int(i in estimates)
    for j, case in enumerate(BLOCKS[group]):
        indices = found[j]
        actual = [estimates[i] for i in indices if i in estimates]
        if case.kind:
            result["positive"] += 1
            exact = len(indices) == 1 and key(marks[indices[0]]) == case.expected()
            result["correct" if exact else "wrong" if indices else "missed"] += 1
        else:
            result["negative"] += 1
            result["false_positive" if indices else "rejected"] += 1
        if (expected := case.minutes()) is not None:
            result["expected_estimates"] += 1
            result[
                "correct_estimates"
                if actual == [expected]
                else "bad_estimates"
                if actual
                else "absent_estimates"
            ] += 1
        else:
            result["extra_estimates"] += len(actual)
    return result


def signatures(surfaces):
    """Only explicit diameter/thread labels. Compare multiplicities, not identities."""
    counts = Counter()
    for surface in surfaces:
        name = surface["name"].translate(str.maketrans("МНх×,", "MHxx."))
        for match in re.finditer(
            r"([ØM])(\d+(?:\.\d+)?)(?:x(\d+(?:\.\d+)?))?(?:-?(\d+[GHgh]|[A-Za-z]+\d+))?",
            name,
        ):
            symbol, size, pitch, fit = match.groups()
            if D(size) != D(surface["nominal_mm"]) or surface["kind"] not in (
                "inner",
                "outer",
            ):
                continue
            counts[
                symbol, surface["kind"], D(size), fit, D(pitch) if pitch else None
            ] += 1
            break
    return counts


def originals(files, snapshots, repeats):
    times = []
    summary = {}
    for path, (code, execution, figure) in zip(files, PARTS, strict=True):
        marks = extract(path, execution, figure, repeats, times)
        row = {
            "candidates": len(marks),
            "estimated": len(calculate(marks)),
            "with_count": sum(m["count"] is not None for m in marks),
            "with_length": sum(m["length_mm"] is not None for m in marks),
        }
        if snapshots:
            saved = json.loads((snapshots / f"{code}-result.json").read_text())
            if (saved["execution"], saved["figure"]) != (execution, figure):
                raise ValueError("Исполнение в снимке не совпадает с заданным.")
            manual = signatures(saved["engineering"]["inputs"]["surfaces"])
            auto = Counter(
                (
                    "M" if m["kind"] in {"tap", "thread"} else "Ø",
                    "inner" if m["kind"] in {"hole", "tap"} else "outer",
                    D(m["nominal_mm"]),
                    (m["fit"] or "").replace("Н", "H") or None,
                    D(m["pitch_mm"]) if m.get("pitch_mm") else None,
                )
                for m in marks
            )
            row["matched_signatures"] = (auto & manual).total()
            row["distinct_signatures"] = len(auto)
        summary[code] = row
    return {
        "results": summary,
        "median_ms": round(median(times) * 1000, 2),
        "runs": len(times),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--files",
        nargs=4,
        type=Path,
        help="Четыре PDF в порядке Вал 1, Вал 2, Корпус 1, Корпус 2",
    )
    parser.add_argument(
        "--snapshots",
        type=Path,
        help="Локальный каталог ранее подготовленных маршрутов P1",
    )
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    if args.repeats < 1 or (args.snapshots and not args.files):
        parser.error("Нужен хотя бы один прогон. Для сверки со снимками укажите PDF.")
    pdfmetrics.registerFont(
        TTFont("TestGolos", str(ROOT / "backend/app/fonts/golos-regular.ttf"))
    )
    timings = []
    totals = Counter(
        wrong=0,
        false_positive=0,
        outside=0,
        bad_estimates=0,
        extra_estimates=0,
        missed=0,
        absent_estimates=0,
    )
    groups = defaultdict(Counter)
    angles = defaultdict(Counter)
    with TemporaryDirectory() as tmp:
        for i, group in enumerate(BLOCKS):
            for angle in ANGLES:
                result = score(
                    Path(tmp) / f"{i}-{angle}.pdf", group, angle, args.repeats, timings
                )
                totals.update(result)
                groups[group].update(result)
                angles[angle].update(result)
    report = {
        "synthetic": {
            "pages": len(BLOCKS) * len(ANGLES),
            "totals": totals,
            "by_group": dict(groups),
            "by_rotation": dict(angles),
            "median_ms": round(median(timings) * 1000, 2),
            "runs": len(timings),
        }
    }
    if args.files:
        report["originals"] = originals(args.files, args.snapshots, args.repeats)
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
