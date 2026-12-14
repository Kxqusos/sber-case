"""Recalculate exported GET process-plan JSON offline. No database or application imports.

Usage: python3 scripts/verify-route.py plan.json [plan2.json ...]
The audit checks arithmetic and references inside each snapshot. A partial draft
can pass. The report does not verify external evidence, catalogue values or approval.
"""

import argparse
import json
from collections import defaultdict
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal, localcontext
from math import prod
from pathlib import Path

PI = Decimal("3.1415926535897932384626433832795028841971693993751058209749445923")
# Горбацевич и Шкред, 2007, прил. 1. Surface kind, coefficient, page, diameter limits.
ESTIMATES = {
    "turning": ("outer", "0.17", 146, None),
    "drilling": ("inner", "0.52", 146, None),
    "boring": ("inner", "0.18", 146, None),
    "reaming": ("inner", "0.86", 146, None),
    "tapping": ("inner", "0.4", 147, (10, 24)),
    "thread_turning": ("outer", "19", 147, (32, 120)),
}


def number(raw):
    if isinstance(raw, bool):
        raise TypeError
    value = Decimal(str(raw))
    if not value.is_finite() or abs(value.adjusted()) > 75:
        raise ValueError
    return value


def rendered(value):
    # Compare at display precision only. Carry full precision into dependent checks.
    unit = Decimal(1).scaleb(min(-6, value.adjusted() - 5))
    return value.quantize(unit, rounding=ROUND_HALF_UP)


def ceiling(value):
    return value.quantize(Decimal("0.000001"), rounding=ROUND_CEILING)


class Audit:
    def __init__(self):
        self.errors = []
        self.checks = 0
        self.estimates = []
        self.coverage = dict.fromkeys(
            (
                "known_transition_times",
                "timed_operations",
                "limits",
                "allowances",
                "unlinked_surfaces",
                "missing_surface_links",
            ),
            0,
        )

    def require(self, ok, path):
        if not ok:
            self.errors.append(path)

    def compare(self, path, row, **fields):
        for key, expected in fields.items():
            saved = (row or {}).get(key)
            if expected is None:
                self.require(saved is None, f"{path}.{key}: нет исходных данных")
            else:
                self.checks += 1
                wanted = rendered(number(expected))
                if saved is None or number(saved) != wanted:
                    self.errors.append(f"{path}.{key}: ожидалось {wanted.normalize():f}")

    def pair(self, path, inputs, outputs):
        ids = [r["id"] for r in inputs]
        self.require(
            len(ids) == len(set(ids)) and ids == [r["id"] for r in outputs],
            f"{path}: идентификаторы или порядок",
        )
        return zip(inputs, outputs)

    def estimate(self, path, method, data, surface, result):
        kind, coefficient, page, bounds = ESTIMATES[method]
        d = number(surface["nominal_mm"])
        self.require(
            surface["kind"] == kind and (not bounds or bounds[0] <= d <= bounds[1]),
            f"{path}.estimate: неприменимая формула",
        )
        length, count = number(data["length_mm"]), number(data["count"])
        self.require(
            d > 0
            and length > 0
            and 1 <= count <= 10000
            and count == int(count)
            and bool(data["source"].strip()),
            f"{path}.estimate: исходные данные",
        )
        minutes = number(coefficient) * d * length * count / 1000
        self.estimates.append(minutes)
        self.require(result["page"] == page, f"{path}.estimate.page")
        self.compare(path + ".estimate", result, time_min=minutes)
        self.compare(path + ".estimate.line", result["line"], value=minutes)

    def motion(self, path, method, data, result, legacy=False):
        diameter = number(data["diameter_mm"])
        speed = number(data["base_speed_m_min" if legacy else "speed_m_min"])
        if legacy:

            def corrected(value, target):
                return value * prod(
                    number(f["value"]) for f in data["factors"] if f["target"] == target
                )

            speed = corrected(speed, "speed")
            limit = corrected(number(data["feed_mm_rev"]), "feed")
            feed = number(data.get("selected_feed_mm_rev") or limit)
            self.require(0 < feed <= limit, path + ".selected_feed_mm_rev")
            approx = number(ESTIMATES[method][1]) * diameter * number(data["length_mm"]) / 1000
            self.compare(path + ".estimate", result["estimate"], value=approx)
        elif method == "milling":
            tooth, teeth = data.get("feed_mm_tooth"), data.get("teeth")
            feed = number(tooth) * number(teeth) if tooth and teeth else None
        elif method in ("thread_turning", "tapping"):
            feed = data.get("pitch_mm") and number(data["pitch_mm"]) * number(
                data.get("starts") or 1
            )
            if method == "tapping" and not data.get("return_rpm"):
                feed = None
        elif method == "grinding":
            feed = data.get("table_feed_mm_min")
        else:
            feed = data.get("feed_mm_rev")
        if feed is None:
            self.require(not result, path + ": неполный режим")
            return None
        max_rpm = speed * 1000 / (PI * diameter)
        rpm = number(data.get("selected_rpm") or max_rpm)
        self.require(diameter > 0 and 0 < rpm <= max_rpm and number(feed) > 0, path + ": режим")
        advance = number(feed) if method == "grinding" else rpm * number(feed)
        length = sum(number(data[k]) for k in ("length_mm", "approach_mm", "overrun_mm"))
        travel = length * number(data["count"])
        minutes = travel / advance
        if method == "tapping":
            minutes += travel / (feed * number(data["return_rpm"]))
        self.compare(
            path,
            result,
            rpm=rpm,
            speed_m_min=PI * diameter * rpm / 1000,
            feed_mm_min=advance,
            time_min=minutes,
        )
        return minutes

    def transition(self, path, operation, move, row, surface):
        for key, link, collection, ref in (
            ("tool", "tool_row_id", "tools", "row_id"),
            ("machine", "machine_evidence_id", "machines", "evidence_id"),
        ):
            target = move.get(link)
            allowed = {r[ref] for r in operation.get(collection, [])}
            if key == "machine" and operation.get("machine"):
                allowed = {operation["machine"][ref]}
            self.require(
                (row.get(key) or {}).get(ref) == target and (not target or target in allowed),
                f"{path}.{link}",
            )
        method, mode, estimate = move["method"], move.get("mode"), move.get("estimate")
        if estimate:
            self.require(not mode and method != "manual", path + ": оценка вместе с режимом")
            if surface:
                self.estimate(path, method, estimate, surface, row["estimate"])
        else:
            self.require(not row.get("estimate"), path + ".estimate")
        duration = None
        if mode:
            duration = self.motion(path + ".mode", method, mode, row.get("mode"))
        else:
            self.require(not row.get("mode"), path + ".mode")
            if method == "manual" and move.get("manual_min") and move.get("manual_source"):
                duration = number(move["manual_min"])
        self.compare(path, row, time_min=duration)
        self.coverage["known_transition_times"] += duration is not None
        return duration

    def chain(self, surface, result, steps):
        path = "surface." + surface["id"]
        final = current = number(surface["nominal_mm"])
        lo, hi = surface["lower_mm"], surface["upper_mm"]
        self.require((lo is None) == (hi is None), path + ": непарные отклонения")
        known = lo is not None and hi is not None
        self.coverage["limits"] += known
        if known:
            lo, hi = number(lo), number(hi)
            self.require(-final < lo <= hi, path + ": пределы")
        # Signed scale maps a one-sided allowance to a change in nominal size.
        scale = {"plane": 1, "outer": 2, "inner": -2}[surface["kind"]]
        total = Decimal(0)
        for move, row in reversed(steps):
            allowance = move.get("allowance")
            if allowance is None or not known:
                self.require(not row.get("allowance"), path + ": неподтверждённый припуск")
                if allowance and surface["lower_mm"] is None:
                    self.errors.append(path + ": припуск без допуска")
                if move["method"] not in ("manual", "tapping", "thread_turning"):
                    known = False
                continue
            low, high = number(allowance["lower_mm"]), number(allowance["upper_mm"])
            if basis := allowance.get("analytic"):
                p, e = number(basis["deviation_um"]), number(basis["setup_um"])
                self.require(
                    (basis["method"] == "plane") == (scale == 1)
                    and (basis["method"] != "centres" or not e),
                    path + ".analytic",
                )
                offset = {
                    "rotation": (p * p + e * e).sqrt(),
                    "plane": p + e,
                    "centres": p,
                }[basis["method"]]
                needed = ceiling(
                    (number(basis["rz_um"]) + number(basis["defect_um"]) + offset) / 1000
                )
                correction = lo - low if scale > 0 else hi - high
                z = ceiling(needed + correction / scale)
            else:
                z = number(allowance["per_side_mm"])
            before = current + scale * z
            solid = scale < 0 and before == low == high == 0 and move["method"] == "drilling"
            self.require(
                z > 0 and (solid or (before + low > 0 and high - low >= hi - lo)),
                path + ": допуск",
            )
            limits = sorted((z + (low - lo) / scale, z + (high - hi) / scale))
            self.require(limits[0] >= 0, path + ": отрицательный припуск")
            self.compare(
                "transition." + move["id"],
                row["allowance"],
                before_mm=before,
                after_mm=current,
                minimum_mm=limits[0],
                maximum_mm=limits[1],
            )
            self.coverage["allowances"] += 1
            current, lo, hi, total = before, low, high, total + z
        initial = current if known and total else None
        self.compare(
            path,
            result,
            final_mm=final,
            initial_mm=initial,
            total_per_side_mm=total if initial is not None else None,
        )
        return initial

    def blank(self, raw, result, bounds):
        if not raw:
            self.require(not result, "blank")
            return
        shape = raw["shape"]
        dims = {}
        axes = {
            "round": "diameter length",
            "tube": "diameter bore length",
            "block": "width length height",
        }
        for axis in axes.get(shape, "diameter bore length width height").split():
            key = axis + "_mm"
            value = number(raw[key]) if raw.get(key) else bounds.get(axis)
            if value and axis in bounds:
                self.require(
                    value <= bounds[axis] if axis == "bore" else value >= bounds[axis],
                    key,
                )
            self.compare("blank", result["dimensions"], **{key: value or None})
            dims[axis] = value
        volume = None
        if shape in ("casting", "forging"):
            if raw.get("volume_cm3"):
                volume = number(raw["volume_cm3"])
        elif all(dims.values()):
            area = (
                dims["width"] * dims["height"]
                if shape == "block"
                else (PI * (dims["diameter"] ** 2 - dims.get("bore", 0) ** 2) / 4)
            )
            volume = area * dims["length"] / 1000
            self.require(volume > 0, "blank.volume_cm3")
        mass = (
            volume * number(raw["density_kg_m3"]) / 1000000
            if volume and raw.get("density_kg_m3")
            else None
        )
        self.compare("blank", result, volume_cm3=volume, mass_kg=mass)

    def engineering(self, plan, report):
        study = plan.get("engineering")
        if not study:
            return {}
        raw = study["inputs"]
        surfaces = {s["id"]: s for s in raw["surfaces"]}
        report["surfaces"] = len(raw["surfaces"])
        report["transitions"] = sum(len(o["transitions"]) for o in raw["operations"])
        chains, durations, ids = defaultdict(list), {}, set()
        self.require(
            [s["id"] for s in plan["operations"]] == [s["id"] for s in raw["operations"]],
            "operations.id",
        )
        for step, (op, out) in zip(
            plan["operations"],
            self.pair("operations", raw["operations"], study["operations"]),
        ):
            path = "operation." + op["id"]
            times = []
            for move, row in self.pair(path, op["transitions"], out["transitions"]):
                ref = move.get("surface_id")
                key = "transition." + move["id"]
                self.require(move["id"] not in ids, key + ": повтор")
                ids.add(move["id"])
                self.require(
                    ref in surfaces or ref is None and not move.get("estimate"),
                    key + ".surface_id",
                )
                if ref:
                    chains[ref].append((move, row))
                elif move["method"] != "manual":
                    self.coverage["missing_surface_links"] += 1
                times.append(self.transition(key, step, move, row, surfaces.get(ref)))
            basic = sum(times) if times and None not in times else None
            self.compare(path, out, basic_min=basic)
            if times:
                self.require(
                    step.get("transition_basis") == op and not step.get("calculation"),
                    path + ".transition_basis",
                )
                self.compare(path, step, transition_time_min=basic)
                durations[op["id"]] = basic
        bounds = {}
        for surface, result in self.pair("surfaces", raw["surfaces"], study["surfaces"]):
            axis = surface["axis"]
            if not chains[surface["id"]]:
                self.coverage["unlinked_surfaces"] += 1
            initial = self.chain(surface, result, chains[surface["id"]])
            if initial is not None and axis != "local":
                bounds[axis] = (min if axis == "bore" else max)(bounds.get(axis, initial), initial)
        self.blank(raw.get("blank"), study.get("blank"), bounds)
        if study.get("complete"):
            self.require(
                not self.coverage["unlinked_surfaces"]
                and not self.coverage["missing_surface_links"]
                and self.coverage["limits"] == len(surfaces)
                and self.coverage["known_transition_times"] == report["transitions"],
                "engineering.complete: неполные данные",
            )
        return durations

    def totals(self, path, row, size, piece, setup, summary=False):
        batch = piece * size + setup if size else None
        values = {
            "piece_min": piece,
            "setup_min": setup,
            "batch_size": size,
            "batch_min": batch,
            "unit_min": batch / size if size else None,
        }
        if summary:
            values["batch_hours"] = batch / 60 if size else None
        self.compare(path, row, **values)

    def minutes(self, path, groups, categories, base=Decimal(0)):
        total = Decimal(0)
        for category in categories:
            for rule, comp in groups[category]:
                value = number(rule["value"]) * comp["quantity"]
                if rule["unit"] == "percent":
                    value = value * base / 100
                self.compare(path + "." + category, comp, minutes=value)
                total += value
        return total

    def timing(self, plan, durations):
        piece = setup = Decimal(0)
        size = plan.get("batch_size")
        for op in plan["operations"]:
            path = "operation." + op["id"]
            basic = durations.get(op["id"])
            if calc := op.get("calculation"):
                basic = self.motion(path, calc["kind"], calc["inputs"], calc, legacy=True)
            if not (timing := op.get("timing")):
                continue
            self.require(op["id"] not in durations or basic is not None, path + ": неполное Т₀")
            groups = defaultdict(list)
            for item, comp in zip(timing["items"], timing["components"], strict=True):
                rule = item.get("manual") or comp["rule"]
                self.require(
                    rule == comp["rule"]
                    and item["quantity"] == comp["quantity"]
                    and item.get("standard_id") == comp.get("standard_id"),
                    path + ": источник",
                )
                groups[rule["category"]].append((rule, comp))

            self.require((basic is None) == bool(groups["basic"]), path + ": источник Т₀")
            if basic is None:
                basic = self.minutes(path, groups, ["basic"])
            auxiliary = self.minutes(path, groups, ["auxiliary"])
            active = basic + auxiliary
            overhead = self.minutes(path, groups, ["service", "rest", "service_rest"], active)
            fixed = self.minutes(path, groups, ["setup", "finish", "setup_total"])
            self.compare(
                path,
                timing,
                basic_min=basic,
                auxiliary_min=auxiliary,
                operative_min=active,
                allowances_min=overhead,
            )
            self.totals(path, timing, size, active + overhead, fixed)
            piece += active + overhead
            setup += fixed
            self.coverage["timed_operations"] += 1
        count = self.coverage["timed_operations"]
        summary = plan.get("time_summary")
        if count:
            n = len(plan["operations"])
            self.totals("time_summary", summary, size, piece, setup, True)
            self.compare("time_summary", summary, timed_count=count, operation_count=n)
            self.require(summary["complete"] == (n == count), "time_summary.complete")
        elif summary:
            self.require(
                not summary["complete"] and summary["timed_count"] == 0, "time_summary: нет норм"
            )
            self.compare(
                "time_summary",
                summary,
                piece_min=None,
                setup_min=None,
                batch_min=None,
                unit_min=None,
                batch_hours=None,
                operation_count=len(plan["operations"]),
            )


def verify(plan, filename):
    audit = Audit()
    report = {"file": filename, "operations": 0, "transitions": 0, "surfaces": 0}
    with localcontext() as ctx:
        ctx.prec = 96
        try:
            report["operations"] = len(plan["operations"])
            durations = audit.engineering(plan, report)
            audit.timing(plan, durations)
        except (ArithmeticError, LookupError, ValueError, TypeError, AttributeError):
            audit.errors.append("Некорректная структура или значение в исходных данных")
        coverage = audit.coverage
        coverage["unknown_transition_times"] = (
            report["transitions"] - coverage["known_transition_times"]
        )
        coverage["untimed_operations"] = report["operations"] - coverage["timed_operations"]
        coverage["unknown_limits"] = report["surfaces"] - coverage["limits"]
        total = sum(audit.estimates)
        report.update(
            estimates=len(audit.estimates),
            estimate_sum_min=format(total.normalize(), "f") if audit.estimates else None,
            numeric_checks=audit.checks,
            coverage=coverage,
            errors=audit.errors,
        )
    return report


def main():
    parser = argparse.ArgumentParser(
        description="Сверить арифметику сохранённых маршрутов без сети."
    )
    parser.add_argument("files", type=Path, nargs="+")
    reports = []
    for path in parser.parse_args().files:
        try:
            plan = json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)
        except (OSError, ValueError, RecursionError):
            reports.append({"file": path.name, "errors": ["Не удалось прочитать JSON"]})
            continue
        reports.append(verify(plan, path.name))
    print(json.dumps(reports, ensure_ascii=False, indent=2))
    return int(any(report["errors"] for report in reports))


if __name__ == "__main__":
    raise SystemExit(main())
