"""Local dimensional chains, stock geometry and times for sequential transitions."""

from decimal import ROUND_CEILING, Decimal, localcontext
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from app.machining import PI, CalculationError, Measure, Source, _line, _show

PROFILE = "engineering-1"
PENDING_SETUP = "Уточнить установ"
_ZERO = Decimal(0)
_MM = Decimal("0.000001")
_THREADS = {"tapping", "thread_turning"}
_AXES = {"outer": {"diameter"}, "inner": {"bore"}, "plane": {"length", "width", "height"}}
_DIMS = ("diameter", "bore", "length", "width", "height")
# Appendix 1 of the 2007 edition. These coefficients apply only to estimates
# from finished geometry. They do not enter the cutting or timing profiles.
_ESTIMATES = {
    "turning": ("outer", Decimal("0.17"), 146, "Черновая обточка за один проход"),
    "drilling": ("inner", Decimal("0.52"), 146, "Сверление отверстий"),
    "boring": ("inner", Decimal("0.18"), 146, "Растачивание отверстий на токарном станке"),
    "reaming": ("inner", Decimal("0.86"), 146, "Чистовое развёртывание"),
    "tapping": ("inner", Decimal("0.4"), 147, "Нарезание резьбы метчиком"),
    "thread_turning": ("outer", Decimal(19), 147, "Нарезание резьбы на валу"),
}
_THREAD_DIAMETERS = {"tapping": (10, 24), "thread_turning": (32, 120)}


def _positive(value: str) -> str:
    if Decimal(value) <= 0:
        raise ValueError("Укажите положительную величину.")
    return value


Positive = Annotated[Measure, AfterValidator(_positive)]
Deviation = Annotated[str, Field(pattern=r"^-?(?:0|[1-9][0-9]{0,5})(?:\.[0-9]{1,6})?$")]
Key = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")]
Identifier = Annotated[str, Field(pattern=r"^[^\s/?#\x00-\x1f]+$", max_length=160)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[^\x00-\x1f]*$")]


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class BlankInput(_Input):
    shape: Literal["round", "tube", "block", "casting", "forging"]
    material: Text = Field(min_length=1, max_length=100)
    density_kg_m3: Positive | None
    source: Source
    diameter_mm: Positive | None = None
    bore_mm: Positive | None = None
    length_mm: Positive | None = None
    width_mm: Positive | None = None
    height_mm: Positive | None = None
    volume_cm3: Positive | None = None


class SurfaceInput(_Input):
    id: Key
    name: Text = Field(min_length=1, max_length=120)
    kind: Literal["outer", "inner", "plane"]
    axis: Literal["diameter", "bore", "length", "width", "height", "local"]
    nominal_mm: Positive
    lower_mm: Deviation | None
    upper_mm: Deviation | None
    source: Source
    evidence_id: Identifier | None = None

    @model_validator(mode="after")
    def dimensions(self):
        if self.axis != "local" and self.axis not in _AXES[self.kind]:
            raise ValueError("Проверьте ось размера для этой поверхности.")
        if (self.lower_mm is None) != (self.upper_mm is None):
            raise ValueError("Задайте оба отклонения размера или оставьте оба неизвестными.")
        if self.lower_mm is None:
            return self
        if Decimal(self.lower_mm) > Decimal(self.upper_mm):
            raise ValueError("Нижнее отклонение больше верхнего.")
        if Decimal(self.nominal_mm) + Decimal(self.lower_mm) <= 0:
            raise ValueError("Минимальный размер должен быть положительным.")
        return self


class AllowanceBasis(_Input):
    rz_um: Measure
    defect_um: Measure
    deviation_um: Measure
    setup_um: Measure
    method: Literal["rotation", "centres", "plane"]


class AllowanceInput(_Input):
    per_side_mm: Positive | None
    analytic: AllowanceBasis | None = None
    lower_mm: Deviation
    upper_mm: Deviation
    source: Source

    @model_validator(mode="after")
    def basis(self):
        if (self.per_side_mm is None) == (self.analytic is None):
            raise ValueError("Выберите один способ задания припуска.")
        if Decimal(self.lower_mm) > Decimal(self.upper_mm):
            raise ValueError("Проверьте отклонения предыдущего размера.")
        return self


class CutInput(_Input):
    diameter_mm: Positive
    length_mm: Positive
    approach_mm: Measure
    overrun_mm: Measure
    count: int = Field(ge=1, le=10000)
    speed_m_min: Positive
    feed_mm_rev: Positive | None = None
    feed_mm_tooth: Positive | None = None
    teeth: int | None = Field(default=None, ge=1, le=500)
    pitch_mm: Positive | None = None
    starts: int | None = Field(default=None, ge=1, le=20)
    return_rpm: Positive | None = None
    selected_rpm: Positive | None = None
    table_feed_mm_min: Positive | None = None
    source: Source


class SurfaceEstimateInput(_Input):
    length_mm: Positive
    count: int = Field(ge=1, le=10000)
    source: Source


class TransitionInput(_Input):
    id: Key
    title: Text = Field(min_length=1, max_length=240)
    setup: Text = Field(min_length=1, max_length=60)
    surface_id: Key | None = None
    method: Literal[
        "turning",
        "drilling",
        "milling",
        "tapping",
        "thread_turning",
        "boring",
        "reaming",
        "countersinking",
        "grinding",
        "manual",
    ]
    machine_evidence_id: Identifier | None = None
    tool_row_id: Identifier | None = None
    allowance: AllowanceInput | None = None
    mode: CutInput | None = None
    # Preserve the shape of older transition_basis snapshots used for time comparisons.
    estimate: SurfaceEstimateInput | None = Field(default=None, exclude_if=lambda v: v is None)
    manual_min: Positive | None = None
    manual_source: Source | None = None

    @model_validator(mode="after")
    def method_fields(self):
        if self.estimate is not None:
            if self.mode is not None:
                raise ValueError("Выберите либо режим, либо укрупнённую оценку.")
            if self.method not in _ESTIMATES or not self.surface_id:
                raise ValueError("Для оценки нужны подходящий метод и поверхность с диаметром.")
        if self.method == "manual":
            if self.mode is not None or self.allowance is not None:
                raise ValueError("Ручной переход не использует режим резания и припуск.")
        elif self.manual_min is not None or self.manual_source is not None:
            raise ValueError("Время режущего перехода определяют по режиму.")
        if self.method in _THREADS and self.mode and self.mode.starts is None:
            self.mode = self.mode.model_copy(update={"starts": 1})
        return self


class RoutingOperationInput(_Input):
    id: Identifier
    shop: Text = Field(max_length=60)
    station: Text = Field(max_length=60)
    code: Text = Field(max_length=60)
    transitions: list[TransitionInput] = Field(max_length=40)


class EngineeringInput(_Input):
    blank: BlankInput | None = None
    surfaces: list[SurfaceInput] = Field(max_length=100)
    operations: list[RoutingOperationInput] = Field(min_length=1, max_length=60)

    @model_validator(mode="after")
    def unique_references(self):
        surfaces = {s.id for s in self.surfaces}
        steps = [t for op in self.operations for t in op.transitions]
        if len(steps) > 240:
            raise ValueError("В маршруте допускается до 240 переходов.")
        if (
            len(surfaces) != len(self.surfaces)
            or len({o.id for o in self.operations}) != len(self.operations)
            or len({t.id for t in steps}) != len(steps)
        ):
            raise ValueError(
                "Идентификаторы поверхностей, операций и переходов должны быть уникальны."
            )
        if any(t.surface_id and t.surface_id not in surfaces for t in steps):
            raise ValueError("Выберите поверхность из текущего маршрута.")
        return self


class EngineeringRequest(_Input):
    version: int = Field(ge=1)
    equipment_version_id: Identifier | None
    inputs: EngineeringInput


class _Incomplete(CalculationError):
    """Missing information blocks completion, but should not prevent saving a draft."""


_FEEDS = {
    "milling": {"feed_mm_tooth", "teeth"},
    "tapping": {"pitch_mm", "starts", "return_rpm"},
    "thread_turning": {"pitch_mm", "starts"},
    "grinding": {"table_feed_mm_min"},
}
_FIELDS = {"feed_mm_rev", *set().union(*_FEEDS.values())}


def _motion(step):
    """Return display trace and full precision T₀. Only sequential identical strokes are summed."""
    if step.method == "manual":
        if not step.manual_min or not step.manual_source:
            raise _Incomplete("Укажите время ручного перехода и его источник.")
        return None, Decimal(step.manual_min)
    mode = step.mode
    if not mode:
        raise _Incomplete("Укажите режим обработки и его источник.")
    needed = _FEEDS.get(step.method, {"feed_mm_rev"})
    supplied = {key for key in _FIELDS if getattr(mode, key) is not None}
    if supplied - needed:
        raise CalculationError("Уберите параметры подачи, не относящиеся к методу перехода.")
    diameter, speed = Decimal(mode.diameter_mm), Decimal(mode.speed_m_min)
    limit = 1000 * speed / (PI * diameter)
    rpm = Decimal(mode.selected_rpm) if mode.selected_rpm else limit
    if rpm > limit:
        raise CalculationError("Принятая частота вращения выше расчётной.")
    if needed - supplied:
        hint = {
            "milling": "Укажите подачу на зуб и число зубьев фрезы.",
            "grinding": "Укажите минутную подачу стола.",
            "tapping": "Укажите шаг резьбы и обороты обратного хода.",
            "thread_turning": "Укажите шаг резьбы.",
        }
        raise _Incomplete(hint.get(step.method, "Укажите подачу на оборот."))
    length = Decimal(mode.length_mm) + Decimal(mode.approach_mm) + Decimal(mode.overrun_mm)
    actual = PI * diameter * rpm / 1000 if mode.selected_rpm else speed
    lines = [
        _line(
            "Длина хода",
            "L = l + l₁ + l₂",
            f"{mode.length_mm} + {mode.approach_mm} + {mode.overrun_mm}",
            length,
            "мм",
        ),
        _line(
            "Расчётная частота",
            "n = 1000 × v / (π × D)",
            f"1000 × {speed} / (π × {diameter})",
            limit,
            "об/мин",
        ),
    ]
    if mode.selected_rpm:
        lines.append(
            _line(
                "Скорость при принятых оборотах",
                "vпр = π × D × nпр / 1000",
                f"π × {diameter} × {rpm} / 1000",
                actual,
                "м/мин",
            )
        )
    n = _show(rpm)
    if step.method == "milling":
        feed = Decimal(mode.feed_mm_tooth) * mode.teeth * rpm
        formula, terms = "Sм = s_z × z × n", f"{mode.feed_mm_tooth} × {mode.teeth} × {n}"
    elif step.method in _THREADS:
        lead = Decimal(mode.pitch_mm) * mode.starts
        feed = lead * rpm
        formula, terms = "Sм = P × k × n", f"{mode.pitch_mm} × {mode.starts} × {n}"
    elif step.method == "grinding":
        feed = Decimal(mode.table_feed_mm_min)
        formula, terms = "Sм = Sстола", mode.table_feed_mm_min
    else:
        feed = Decimal(mode.feed_mm_rev) * rpm
        formula, terms = "Sм = s × n", f"{mode.feed_mm_rev} × {n}"
    lines.append(_line("Минутная подача", formula, terms, feed, "мм/мин"))
    minutes = length * mode.count / feed
    expression = "T₀ = L × i / Sм"
    values = f"{_show(length)} × {mode.count} / {_show(feed)}"
    if step.method == "tapping":
        reverse = lead * Decimal(mode.return_rpm)
        lines.append(
            _line(
                "Подача обратного хода",
                "Sобр = P × k × nобр",
                f"{mode.pitch_mm} × {mode.starts} × {mode.return_rpm}",
                reverse,
                "мм/мин",
            )
        )
        minutes += length * mode.count / reverse
        expression = "T₀ = L × i / Sм + L × i / Sобр"
        values += f" + {_show(length)} × {mode.count} / {_show(reverse)}"
    lines.append(_line("Основное время перехода", expression, values, minutes, "мин"))
    return {
        "rpm": n,
        "speed_m_min": _show(actual),
        "feed_mm_min": _show(feed),
        "time_min": _show(minutes),
        "lines": lines,
    }, minutes


def duration(operation: dict) -> Decimal:
    """Recompute from the saved input, never sum the rounded display values."""
    steps = RoutingOperationInput.model_validate(operation).transitions
    if not steps:
        raise _Incomplete("Для расчёта времени укажите переходы.")
    with localcontext(prec=80):
        return sum((_motion(step)[1] for step in steps), _ZERO)


def _ceil_mm(value):
    return value.quantize(_MM, rounding=ROUND_CEILING)


def _analytic_minimum(basis, surface, lines):
    """Table 4.2, p. 62. The centres example on p. 89 omits setup error."""
    rz, defect = Decimal(basis.rz_um), Decimal(basis.defect_um)
    deviation, error = Decimal(basis.deviation_um), Decimal(basis.setup_um)
    if (surface.kind == "plane") != (basis.method == "plane"):
        raise CalculationError("Выберите расчёт припуска для заданного типа поверхности.")
    if basis.method == "centres":
        if error:
            raise CalculationError(
                "При установке в центрах погрешность установки должна быть нулевой."
            )
        combined, tail, terms = deviation, "ρ", f"{deviation}"
    elif basis.method == "plane":
        combined, tail, terms = deviation + error, "ρ + ε", f"{deviation} + {error}"
    else:
        combined = (deviation**2 + error**2).sqrt()
        tail, terms = "√(ρ² + ε²)", f"√({deviation}² + {error}²)"
    minimum = _ceil_mm((rz + defect + combined) / 1000)
    lines.append(
        _line(
            "Требуемый минимум на сторону · округление вверх до 0,000001 мм",
            f"Zтр = (Rz + T + {tail}) / 1000",
            f"({rz} + {defect} + {terms}) / 1000",
            minimum,
            "мм",
        )
    )
    return minimum


def _allowance(surface, step, after, lower, upper):
    """A is the preceding dimension. B is the result. Pair like limits on preset machines."""
    a = step.allowance
    lo, hi = Decimal(a.lower_mm), Decimal(a.upper_mm)
    inner = surface.kind == "inner"
    k = 1 if surface.kind == "plane" else 2
    lines = []
    if a.analytic:
        required = _analytic_minimum(a.analytic, surface, lines)
        # Solve the minimum-allowance equation for Znom, including both deviations.
        left, right = (hi, upper) if inner else (lower, lo)
        nominal = _ceil_mm(required + (left - right) / k)
        difference = "ESа − ESб" if inner else "EIб − EIа"
        lines.append(
            _line(
                "Номинальный припуск на сторону · округление вверх",
                f"Zном = Zтр + ({difference}) / {k}",
                f"{_show(required)} + ({left} − ({right})) / {k}",
                nominal,
                "мм",
            )
        )
    else:
        nominal = Decimal(a.per_side_mm)
    if nominal <= 0:
        raise CalculationError("Проверьте номинальный припуск и отклонения предыдущего размера.")
    before = after + (-k if inner else k) * nominal
    sign = "−" if inner else "+"
    lines.append(
        _line(
            "Размер до перехода",
            f"A = B {sign} {k} × Zном",
            f"{_show(after)} {sign} {k} × {_show(nominal)}",
            before,
            "мм",
        )
    )
    al, ah, bl, bh = before + lo, before + hi, after + lower, after + upper
    solid = inner and before == 0 and step.method == "drilling" and lo == hi == 0
    if not solid and (before <= 0 or al <= 0):
        raise CalculationError(
            "Размер до обработки должен быть положительным. Для сверления из сплошного материала укажите нулевые отклонения."
        )
    if solid:
        # The previous hole does not exist. Its hypothetical tolerance cannot
        # be used as if a hole of diameter zero had been measured.
        limits = (("Bmin", bl, None), ("Bmax", bh, None))
    else:
        if ah - al < bh - bl:
            raise CalculationError(
                "Для предварительно настроенного станка допуск до перехода не может быть уже допуска после него."
            )
        if inner:
            limits = (("Bmax − Amax", bh, ah), ("Bmin − Amin", bl, al))
        else:
            limits = (("Amin − Bmin", al, bl), ("Amax − Bmax", ah, bh))
    minimum, maximum = (
        (left - (right if right is not None else _ZERO)) / k for _, left, right in limits
    )
    if minimum < 0 or minimum > maximum:
        raise CalculationError("Предельные размеры дают отрицательный или противоречивый припуск.")
    method = (
        "сверление из сплошного материала" if solid else "одноимённые пределы, настроенный станок"
    )
    for label, code, limit, value in (
        ("Минимум", "min", limits[0], minimum),
        ("Максимум", "max", limits[1], maximum),
    ):
        expression, left, right = limit
        terms = _show(left) if solid else f"{_show(left)} − {_show(right)}"
        lines.append(
            _line(
                f"{label} на сторону · {method}",
                f"Z{code} = ({expression}) / {k}",
                f"({terms}) / {k}",
                value,
                "мм",
            )
        )
    return (
        {
            "before_mm": _show(before),
            "after_mm": _show(after),
            "minimum_mm": _show(minimum),
            "maximum_mm": _show(maximum),
            "lines": lines,
        },
        before,
        lo,
        hi,
        nominal,
    )


def _issue(message, operation=None, step=None, surface=None):
    return {
        "message": message,
        "operation_id": operation.id if operation else None,
        "transition_id": step.id if step else None,
        "surface_id": surface.id if surface else (step.surface_id if step else None),
    }


def _operation(op, by_surface, issues):
    rows = []
    total = _ZERO
    if not op.transitions:
        issues.append(_issue("Добавьте переходы операции.", op))
        total = None
    for step in op.transitions:
        row = {
            "id": step.id,
            "machine": None,
            "tool": None,
            "allowance": None,
            "mode": None,
            "time_min": None,
        }
        rows.append(row)
        if step.setup == PENDING_SETUP:
            issues.append(_issue("Укажите фактический установ перехода.", op, step))
        if step.surface_id:
            by_surface[step.surface_id].append((op, step, row))
        elif step.method != "manual":
            issues.append(_issue("Выберите обрабатываемую поверхность.", op, step))
        if step.method != "manual" and step.method not in _THREADS and not step.allowance:
            issues.append(_issue("Задайте припуск и укажите его источник.", op, step))
        try:
            row["mode"], minutes = _motion(step)
        except _Incomplete as exc:
            issues.append(_issue(str(exc), op, step))
            total = None
        except CalculationError as exc:
            raise CalculationError(f"Переход «{step.title}». {exc}") from exc
        else:
            row["time_min"] = _show(minutes)
            if total is not None:
                total += minutes
    return {
        "id": op.id,
        "basic_min": _show(total) if total is not None else None,
        "transitions": rows,
    }


def estimate_range(method, diameter_mm):
    """Return a violated handbook range for both suggestions and manual input."""
    limits = _THREAD_DIAMETERS.get(method)
    if limits and not limits[0] <= Decimal(diameter_mm) <= limits[1]:
        return limits
    return None


def _estimate(surface, step):
    expected, coefficient, page, label = _ESTIMATES[step.method]
    diameter = Decimal(surface.nominal_mm)
    if surface.kind != expected:
        raise CalculationError(f"Переход «{step.title}». Проверьте вид поверхности для оценки.")
    if limits := estimate_range(step.method, diameter):
        low, high = limits
        raise CalculationError(
            f"Переход «{step.title}». Оценка применима к диаметру от {low} до {high} мм."
        )
    estimate = step.estimate
    length = Decimal(estimate.length_mm)
    minutes = coefficient * diameter * length * estimate.count / 1000
    line = _line(
        label,
        "t ≈ C × d × l × i / 1000",
        f"{coefficient} × {diameter} × {length} × {estimate.count} / 1000",
        minutes,
        "мин",
    )
    return {"time_min": line["value"], "page": page, "line": line}


def _surface(surface, chain, bounds, issues):
    final = Decimal(surface.nominal_mm)
    result = {
        "id": surface.id,
        "initial_mm": None,
        "final_mm": _show(final),
        "total_per_side_mm": None,
        "lines": [],
    }
    if not chain:
        issues.append(_issue("Привяжите поверхность к переходу.", surface=surface))
    for _, step, row in chain:
        if step.estimate:
            row["estimate"] = _estimate(surface, step)
    if surface.lower_mm is None:
        if any(step.allowance for _, step, _ in chain):
            raise CalculationError(
                f"Поверхность «{surface.name}». Для припуска укажите оба отклонения размера."
            )
        issues.append(_issue("Уточните нижнее и верхнее отклонения размера.", surface=surface))
        return result
    current, lower, upper = final, Decimal(surface.lower_mm), Decimal(surface.upper_mm)
    values = []
    for _, step, row in reversed(chain):
        if step.allowance is None:
            if step.method not in _THREADS and step.method != "manual":
                # The missing preceding size invalidates the rest of the reverse chain.
                return result
            continue
        try:
            row["allowance"], current, lower, upper, nominal = _allowance(
                surface, step, current, lower, upper
            )
        except CalculationError as exc:
            raise CalculationError(
                f"Поверхность «{surface.name}», переход «{step.title}». {exc}"
            ) from exc
        values.append(nominal)
    if not values:
        return result
    if surface.axis != "local":
        # Unsupported sections, e.g. a thread alone, cannot determine a tap drill
        # or a stock bore. Use only a dimensional chain with explicit allowances.
        compare = min if surface.kind == "inner" else max
        bounds[surface.axis] = compare(bounds.get(surface.axis, current), current)
    total = sum(values, _ZERO)
    result["initial_mm"] = _show(current)
    result["total_per_side_mm"] = _show(total)
    result["lines"].append(
        _line(
            "Суммарный номинальный припуск на сторону",
            "Zобщ = Σ Zном",
            " + ".join(_show(z) for z in reversed(values)),
            total,
            "мм",
        )
    )
    return result


_REQUIRED = {
    "round": ("diameter", "length"),
    "tube": ("diameter", "bore", "length"),
    "block": ("length", "width", "height"),
}
_DIMENSION = {
    "diameter": "наружный диаметр",
    "bore": "диаметр отверстия",
    "length": "длину",
    "width": "ширину",
    "height": "высоту",
}


def _blank(blank, bounds, issues):
    """Nominal envelope and geometric volume. Input density is always in kg/m³."""
    shape = blank.shape
    fields = _REQUIRED.get(shape, _DIMS)
    dimensions = {f"{axis}_mm": None for axis in _DIMS}
    lines = []
    for axis in _DIMS:
        key = f"{axis}_mm"
        supplied = getattr(blank, key)
        if axis not in fields:
            if supplied:
                raise CalculationError(
                    f"Для выбранной формы уберите {_DIMENSION[axis]} из размеров заготовки."
                )
            continue
        bound = bounds.get(axis)
        value = Decimal(supplied) if supplied else bound
        if bound is not None and (value > bound if axis == "bore" else value < bound):
            raise CalculationError(
                f"Проверьте {_DIMENSION[axis]} заготовки по размерам до обработки."
            )
        if not value:
            if shape in _REQUIRED:
                issues.append(_issue(f"Уточните {_DIMENSION[axis]} заготовки."))
            continue
        dimensions[key] = value
    diameter, bore, length, width, height = dimensions.values()
    if bore and diameter and bore >= diameter:
        raise CalculationError("Диаметр отверстия заготовки должен быть меньше наружного диаметра.")
    volume = mass = None
    if shape not in _REQUIRED:
        if blank.volume_cm3:
            volume = Decimal(blank.volume_cm3)
            lines.append(_line("Объём по источнику", "V = Vисх", _show(volume), volume, "см³"))
        else:
            issues.append(_issue("Укажите объём отливки или поковки по источнику."))
    elif blank.volume_cm3:
        raise CalculationError("Задавайте объём вручную только для отливки или поковки.")
    elif all(dimensions[f"{axis}_mm"] is not None for axis in fields):
        if shape == "block":
            volume = length * width * height / 1000
            formula, terms = "L × B × H", f"{length} × {width} × {height}"
        elif shape == "tube":
            volume = PI * (diameter**2 - bore**2) * length / 4000
            formula, terms = "π × (D² − d²) × L / 4", f"π × ({diameter}² − {bore}²) × {length} / 4"
        else:
            volume = PI * diameter**2 * length / 4000
            formula, terms = "π × D² × L / 4", f"π × {diameter}² × {length} / 4"
        lines.append(
            _line("Объём заготовки", f"V = {formula} / 1000", f"{terms} / 1000", volume, "см³")
        )
    if blank.density_kg_m3 is None:
        issues.append(_issue("Для расчёта массы укажите плотность материала заготовки."))
    elif volume is not None:
        mass = volume * Decimal(blank.density_kg_m3) / 1_000_000
        lines.append(
            _line(
                "Масса заготовки",
                "m = V × ρ / 10⁶",
                f"{_show(volume)} × {blank.density_kg_m3} / 10⁶",
                mass,
                "кг",
            )
        )
    return {
        "dimensions": {k: _show(v) if v is not None else None for k, v in dimensions.items()},
        "volume_cm3": _show(volume) if volume is not None else None,
        "mass_kg": _show(mass) if mass is not None else None,
        "lines": lines,
    }


def calculate(inputs: EngineeringInput) -> dict:
    """Compute one local study. Resource eligibility and passport version are checked by the API."""
    issues = []
    by_surface = {surface.id: [] for surface in inputs.surfaces}
    bounds = {}
    with localcontext(prec=80):
        operations = [_operation(op, by_surface, issues) for op in inputs.operations]
        surfaces = [
            _surface(surface, by_surface[surface.id], bounds, issues) for surface in inputs.surfaces
        ]
        blank = None
        if inputs.blank:
            blank = _blank(inputs.blank, bounds, issues)
        elif any(t.method != "manual" for op in inputs.operations for t in op.transitions):
            issues.append(_issue("Задайте форму заготовки, материал, плотность и источник."))
    return {
        "profile": PROFILE,
        "inputs": inputs.model_dump(),
        "blank": blank,
        "surfaces": surfaces,
        "operations": operations,
        "issues": issues,
        "complete": not issues,
    }
