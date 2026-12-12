"""Opt-in acceptance run on four approved PDFs. No uploads, database or stored readings."""

import argparse
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app import drawing, vision


def require(condition, label):
    if not condition:
        raise SystemExit(f"Проверка не пройдена — {label}")


def check(name, path, expected, mass, material):
    sheet = drawing.describe(path)
    require(sheet["designation"] == name, f"обозначение {name}")
    variants = [(row["execution"], row["figure"]) for row in sheet["variants"]]
    require(variants == expected, f"таблица {name}")
    for execution, figure in variants or [("00", "1")]:
        title = f"{name}, исполнение {execution}"
        start = time.monotonic()
        result = vision.extract(
            path,
            execution=execution,
            figure=figure,
            regions=[{"page": 1, "bbox": [0, 0, 1, 1]}],
        )
        seconds = time.monotonic() - start
        fields = {r["field"]: r for r in result}
        values = {k: v["value"] for k, v in fields.items()}
        for field in result:
            x, y, w, h = field["bbox"]
            require(
                0 <= x < x + w <= 1 and 0 <= y < y + h <= 1 and field["page"] == 1,
                f"{title}, адрес источника",
            )
        require(
            values["mass"] == mass and values["material"] == material, f"{title}, штамп"
        )
        if name == "Вал 1":
            require(
                values["length"] == ("179.6" if execution == "00" else "199.6"), title
            )
            require(fields["length"]["lower"] == "-0.2", title)
            require(
                values["contact_patch"] == "80" and values["thread"] == "M5-6H", title
            )
            require(
                values["shaft_end"] == ("шлицевой" if execution == "00" else None),
                title,
            )
            require(len(fields["thread"]["related"]) == 1, f"{title}, разные выноски")
        elif name == "Вал 2":
            require(
                values["coating"] == ("Хтв.24" if int(execution) % 2 else "нет"), title
            )
            require(
                "17,5" in values["nitriding"] and values["thread"] == "M5-6H", title
            )
            if figure == "2":
                require(
                    values["diameter"] == "25k5" and values["length"] is None, title
                )
            else:
                require(
                    values["length"] == "141.9" and fields["length"]["lower"] == "-0.2",
                    title,
                )
        else:
            require(
                "ВЧ-50" in values["substitutes"] and "ВЧ-60" in values["substitutes"],
                title,
            )
            limits = ("Ø100", "Ø110") if name == "Корпус 1" else ("Ø67", "Ø77")
            require(
                all(limit in values["prohibited_defects"] for limit in limits), title
            )
            require(values["allowed_defects"].startswith("10."), title)
            require("26645-85" in values["casting_accuracy"], title)
            if name == "Корпус 1":
                require(
                    values["thread"] is None and len(fields["thread"]["related"]) == 2,
                    title,
                )
            else:
                require(
                    values["thread"] == "M8-6H"
                    and len(fields["thread"]["related"]) == 1,
                    title,
                )
        manual = sum(v is None for v in values.values())
        print(
            f"{title} · {seconds:.1f} с · полей {len(values)}, требуют уточнения {manual}",
            flush=True,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "files", nargs=4, type=Path, help="Сначала оба вала, затем оба корпуса"
    )
    args = parser.parse_args()
    require(
        os.getenv("MODEL_SOCKET", "").startswith("/"), "нужен локальный MODEL_SOCKET"
    )
    check("Вал 1", args.files[0], [("00", "1"), ("01", "2")], "3.59", "38Х2МЮА")
    check(
        "Вал 2",
        args.files[1],
        [(f"{i:02}", "2" if i in (2, 3) else "1") for i in range(6)],
        "1.21",
        "38Х2МЮА",
    )
    check("Корпус 1", args.files[2], [], "8.97", "ВЧ45")
    check("Корпус 2", args.files[3], [], "4.1", "ВЧ45")
    print("Контрольные проверки пройдены для всех десяти вариантов.")
