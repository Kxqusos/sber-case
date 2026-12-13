"""Reproducible, educational calculations for constant-feed, sequential cuts."""

from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy import text

PROFILE = "machining-1"
BOOK_SHA = "c8b73ad16edbed60e93dac061eb89d36044d7f32f1b8f395dad1723102b824af"
PI = Decimal("3.1415926535897932384626433832795028841971693993751058209749445923")
Measure = Annotated[str, Field(pattern=r"^(?:0|[1-9][0-9]{0,5})(?:\.[0-9]{1,6})?$")]
Source = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=3, max_length=240, pattern=r"^[^\x00-\x1f]+$"
    ),
]


class Factor(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    target: Literal["speed", "feed"]
    name: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=60, pattern=r"^[^\x00-\x1f]+$"
        ),
    ]
    value: Measure
    source: Source

    @model_validator(mode="after")
    def positive(self):
        if Decimal(self.value) <= 0:
            raise ValueError
        return self


class MachiningInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    diameter_mm: Measure
    length_mm: Measure
    approach_mm: Measure
    overrun_mm: Measure
    count: int = Field(ge=1, le=10000)
    feed_mm_rev: Measure
    base_speed_m_min: Measure
    selected_rpm: Measure | None = None
    selected_feed_mm_rev: Measure | None = None
    factors: list[Factor] = Field(max_length=4)
    geometry_source: Source
    regime_source: Source
    machine_source: Source | None = None

    @model_validator(mode="after")
    def positive(self):
        values = (
            self.diameter_mm,
            self.length_mm,
            self.feed_mm_rev,
            self.base_speed_m_min,
            self.selected_rpm,
            self.selected_feed_mm_rev,
        )
        if any(Decimal(value) <= 0 for value in values if value is not None):
            raise ValueError
        return self


class CalculationError(ValueError):
    """A cross-field error safe to show to the engineer."""


def handbook_id(db, project_id: str) -> str | None:
    """Page numbers are specific to the verified edition, never to the newest import."""
    return db.scalar(
        text("""SELECT d.version_id FROM documents d JOIN jobs j
            ON j.project_id=d.project_id AND j.version_id=d.version_id
            WHERE d.project_id=:project AND d.kind='handbook' AND d.sha256=:sha
                AND d.pages=256 AND j.status='succeeded'"""),
        {"project": project_id, "sha": BOOK_SHA},
    )


def _show(value: Decimal) -> str:
    # Six decimal places for normal readings. Never print zero for a positive value.
    places = min(-6, value.adjusted() - 5)
    rounded = value.quantize(Decimal(1).scaleb(places), rounding=ROUND_HALF_UP)
    return format(rounded.normalize(), "f")


def _line(label, formula, substitution, value, unit):
    return {
        "label": label,
        "formula": formula,
        "substitution": substitution.replace(".", ","),
        "value": _show(value),
        "unit": unit,
    }


def _correct(base, factors, target, symbol, label, unit):
    values = [Decimal(base), *(Decimal(f.value) for f in factors if f.target == target)]
    result = Decimal(1)
    for value in values:
        result *= value
    formula = f"{symbol} = {symbol}н" + "".join(f" × k{i}" for i in range(1, len(values)))
    return result, _line(label, formula, " × ".join(_show(v) for v in values), result, unit)


def _validate(kind, data):
    if kind not in {"turning", "drilling"}:
        raise CalculationError("Расчёт доступен для продольного точения и сверления.")
    names = {(f.target, " ".join(f.name.casefold().split())) for f in data.factors}
    if len(names) != len(data.factors):
        raise CalculationError("Дважды указана одна поправка. Проверьте названия коэффициентов.")
    feed_count = sum(f.target == "feed" for f in data.factors)
    if feed_count > (1 if kind == "drilling" else 0):
        raise CalculationError(
            "Поправка подачи доступна только для сверления и применяется один раз."
        )
    if len(data.factors) - feed_count > (3 if kind == "drilling" else 2):
        raise CalculationError("Проверьте число поправок скорости для выбранной операции.")
    if (data.selected_rpm or data.selected_feed_mm_rev) and not data.machine_source:
        raise CalculationError(
            "Укажите источник принятых оборотов или подачи, например страницу паспорта станка."
        )


def calculate(kind: str, data: MachiningInput) -> dict:
    """One setup, constant diameter, feed and speed, identical sequential strokes."""
    _validate(kind, data)
    with localcontext(prec=80):
        return _calculate(kind, data)[0]


def duration(snapshot: dict) -> Decimal:
    """Keep the original precision when multiplying working time by batch size."""
    if snapshot["profile"] != PROFILE:
        raise CalculationError("Обновите расчёт режимов перед нормированием.")
    with localcontext(prec=80):
        return _calculate(snapshot["kind"], MachiningInput(**snapshot["inputs"]))[1]


def _calculate(kind, data):
    turning = kind == "turning"
    diameter = Decimal(data.diameter_mm)
    length = Decimal(data.length_mm)
    lead = Decimal(data.approach_mm)
    extra = Decimal(data.overrun_mm)
    travel = length + lead + extra
    speed, speed_line = _correct(
        data.base_speed_m_min, data.factors, "speed", "v", "Скорость с поправками", "м/мин"
    )
    feed, feed_line = _correct(
        data.feed_mm_rev, data.factors, "feed", "s", "Подача на оборот", "мм/об"
    )
    theoretical = 1000 * speed / (PI * diameter)
    rpm = Decimal(data.selected_rpm) if data.selected_rpm else theoretical
    accepted = Decimal(data.selected_feed_mm_rev) if data.selected_feed_mm_rev else feed
    if rpm > theoretical:
        raise CalculationError("Принятые обороты превышают расчётные. Проверьте ступень станка.")
    if accepted > feed:
        raise CalculationError("Принятая подача превышает расчётную. Проверьте ступень станка.")
    actual_speed = PI * diameter * rpm / 1000 if data.selected_rpm else speed
    advance = accepted * rpm
    minutes = travel * data.count / advance
    symbol = "Dmax" if turning else "d"
    n = "nпр" if data.selected_rpm else "n"
    s = "sпр" if data.selected_feed_mm_rev else "s"
    lines = [
        _line(
            "Длина одного рабочего хода",
            "L = l + l₁ + l₂" if turning else "L = l + l₁",
            f"{length} + {lead} + {extra}" if turning else f"{length} + ({lead} + {extra})",
            travel,
            "мм",
        ),
        speed_line,
        feed_line,
        _line(
            "Расчётные обороты",
            f"n = 1000 × v / (π × {symbol})",
            f"1000 × {_show(speed)} / (π × {diameter})",
            theoretical,
            "об/мин",
        ),
    ]
    if data.selected_rpm:
        lines.append(
            _line(
                "Скорость при принятых оборотах",
                f"vпр = π × {symbol} × nпр / 1000",
                f"π × {diameter} × {rpm} / 1000",
                actual_speed,
                "м/мин",
            )
        )
    lines.extend(
        [
            _line(
                "Минутная подача",
                f"Sм = {s} × {n}",
                f"{accepted} × {_show(rpm)}",
                advance,
                "мм/мин",
            ),
            _line(
                "Основное время на деталь",
                "T₀ = L × i / Sм",
                f"{_show(travel)} × {data.count} / {_show(advance)}",
                minutes,
                "мин",
            ),
        ]
    )
    notes = []
    if not data.selected_rpm or not data.selected_feed_mm_rev:
        missing = "обороты и подачу"
        if data.selected_feed_mm_rev:
            missing = "обороты"
        elif data.selected_rpm:
            missing = "подачу"
        notes.append(f"Сверьте {missing} с паспортом станка. Использованы расчётные значения.")
    if not data.factors:
        notes.append("Поправки не заданы. Проверьте применимость исходных значений.")
    notes.append(
        "Только одинаковые последовательные проходы при постоянном диаметре и режиме."
        if turning
        else "Сверление без прерываний. Вывод сверла и позиционирование между отверстиями не учтены."
    )
    notes.append("Т₀ учитывает рабочие ходы. Для Тшт и Тпз используйте нормирование операции.")
    # Appendix 1 gives an independent estimate per surface, not a speed factor.
    coefficient = Decimal("0.17" if turning else "0.52")
    estimate = _line(
        "Черновая обточка за один проход" if turning else "Сверление одного отверстия",
        "T₀ ≈ C × d × l × 10⁻³",
        f"{coefficient} × {diameter} × {length} × 10⁻³",
        coefficient * diameter * length / 1000,
        "мин",
    )
    return {
        "profile": PROFILE,
        "kind": kind,
        "inputs": data.model_dump(),
        "rpm": _show(rpm),
        "speed_m_min": _show(actual_speed),
        "feed_mm_min": _show(advance),
        "time_min": _show(minutes),
        "lines": lines,
        "estimate": estimate,
        "warnings": notes,
        "pages": [235, 93, 111, 112, 101, 146] if turning else [237, 238, 93, 111, 112, 101, 146],
    }, minutes
