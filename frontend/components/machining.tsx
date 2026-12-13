import { useEffect, useRef, useState } from "react";
import { json, projectPath, type Schema } from "@/lib/api";
import { formatValue } from "@/lib/review";
import { message } from "./requests";
import { Icon } from "./ui";
import "@/styles/machining.css";

type Calculation = Schema["MachiningCalculation"];
type Inputs = Schema["MachiningInput"];
type Factor = Inputs["factors"][number];
type Kind = Calculation["kind"];
type Draft = Omit<Inputs, "count"> & { count: string };
type EditorProps = {
  plan: Schema["ProcessPlan"];
  kind: Kind;
  initial?: Calculation | null;
  previous?: Calculation;
  onChange: (result: Calculation | null, dirty: boolean) => void;
  drillDiameters: string[];
  machine: Schema["MachineMatch"] | null;
  open?: boolean;
};

function draftOf(result?: Calculation | null): Draft {
  return result ? { ...result.inputs, count: String(result.inputs.count) } : {
    diameter_mm: "", length_mm: "", approach_mm: "", overrun_mm: "", count: "",
    feed_mm_rev: "", base_speed_m_min: "", factors: [], geometry_source: "", regime_source: "",
  };
}

function example(kind: Kind): Draft {
  const turning = kind === "turning";
  const source = turning ? "Учебный пример М-01" : "Учебный пример М-02";
  return {
    diameter_mm: turning ? "50" : "10", length_mm: turning ? "96" : "18",
    approach_mm: "2", overrun_mm: turning ? "2" : "0", count: turning ? "2" : "4",
    feed_mm_rev: turning ? "0,25" : "0,1", base_speed_m_min: turning ? "100" : "25",
    factors: [{ target: "speed", name: "Учебная поправка", value: turning ? "0,9" : "0,8", source }],
    selected_rpm: turning ? "550" : "600", selected_feed_mm_rev: null, machine_source: source,
    geometry_source: source, regime_source: source,
  };
}

const decimal = (value: string) => value.trim().replace(",", ".");
const positive = (value: string, zero = false) =>
  /^(?:0|[1-9]\d{0,5})(?:\.\d{1,6})?$/.test(value) && (zero || Number(value) > 0);

function inputsOf(draft: Draft): Inputs {
  const rpm = decimal(draft.selected_rpm ?? "");
  const feed = decimal(draft.selected_feed_mm_rev ?? "");
  return {
    diameter_mm: decimal(draft.diameter_mm), length_mm: decimal(draft.length_mm),
    approach_mm: decimal(draft.approach_mm), overrun_mm: decimal(draft.overrun_mm),
    count: Number(draft.count), feed_mm_rev: decimal(draft.feed_mm_rev),
    base_speed_m_min: decimal(draft.base_speed_m_min),
    geometry_source: draft.geometry_source.trim(), regime_source: draft.regime_source.trim(),
    factors: draft.factors.map((f) => ({
      target: f.target, name: f.name.trim(), value: decimal(f.value), source: f.source.trim(),
    })),
    selected_rpm: rpm || null, selected_feed_mm_rev: feed || null,
    machine_source: rpm || feed ? draft.machine_source?.trim() || null : null,
  };
}

function validate(input: Inputs, count: string, turning: boolean,
  machine: EditorProps["machine"], drillDiameters: string[]) {
  const errors: Record<string, string> = {};
  const numberError = "Введите число больше нуля, до 6 знаков с каждой стороны запятой.";
  const sourceError = "Укажите документ и место в нём, от 3 символов.";
  for (const key of ["diameter_mm", "length_mm", "feed_mm_rev", "base_speed_m_min"] as const) {
    if (!positive(input[key])) errors[key] = numberError;
  }
  for (const key of ["approach_mm", "overrun_mm"] as const) {
    if (!positive(input[key], true)) errors[key] = "Укажите длину в мм. Если добавки нет, введите 0.";
  }
  if (!/^[1-9]\d{0,4}$/.test(count) || input.count > 10000) errors.count = "Целое число от 1 до 10 000.";
  for (const key of ["geometry_source", "regime_source"] as const) {
    if (input[key].length < 3) errors[key] = sourceError;
  }
  for (const key of ["selected_rpm", "selected_feed_mm_rev"] as const) {
    if (input[key] && !positive(input[key])) errors[key] = numberError;
  }
  if ((input.selected_rpm || input.selected_feed_mm_rev) && (input.machine_source?.length ?? 0) < 3) {
    errors.machine_source = sourceError;
  }
  input.factors.forEach((f, index) => {
    if (!f.name) errors["name" + index] = "Укажите, что учитывает поправка.";
    else if (input.factors.slice(0, index).some((other) =>
      other.target === f.target && other.name.toLowerCase() === f.name.toLowerCase())) {
      errors["name" + index] = "Эта поправка уже учтена.";
    }
    if (!positive(f.value)) errors["value" + index] = numberError;
    if (f.source.length < 3) errors["source" + index] = sourceError;
  });
  if (!turning && drillDiameters.length && !errors.diameter_mm &&
      !drillDiameters.some((d) => Number(d) === Number(input.diameter_mm))) {
    errors.diameter_mm = "Диаметр не совпадает с назначенными свёрлами. Проверьте инструмент.";
  }
  if (turning && machine?.diameter_mm && Number(input.diameter_mm) > Number(machine.diameter_mm)) {
    errors.diameter_mm = "Предел станка по ведомости " + formatValue(machine.diameter_mm) + " мм.";
  }
  if (turning && machine?.max_length_mm && Number(input.length_mm) > Number(machine.max_length_mm)) {
    errors.length_mm = "Предел станка по ведомости " + formatValue(machine.max_length_mm) + " мм.";
  }
  return errors;
}

function Pages({ id, pages }: { id?: string | null; pages: number[] }) {
  return (
    <div className="machining-pages">
      <span>Горбацевич и Шкред · 2007</span>
      {pages.map((page) => id ? (
        <a key={page} className="link" target="_blank" rel="noopener noreferrer"
          href={projectPath + "/document-versions/" + encodeURIComponent(id) + "/pages/" + page}>
          С. {page}
        </a>
      ) : <span key={page}>С. {page}</span>)}
    </div>
  );
}

export function MachiningResult({ result, handbookId, compact }: {
  result: Calculation; handbookId?: string | null; compact?: boolean;
}) {
  const input = result.inputs;
  const turning = result.kind === "turning";
  const example = [input.geometry_source, input.regime_source, input.machine_source,
    ...input.factors.map((factor) => factor.source)].some((source) => source?.startsWith("Учебный пример"));
  const trace = <>
    <div className="machining-lines">
      {result.lines.map((line, i) => <div key={i}>
        <span>{line.label}</span>
        <span>{line.formula}</span>
        <span>{line.substitution} = <b>{formatValue(line.value)} {line.unit}</b></span>
      </div>)}
    </div>
    <div className="machining-sources">
      <p><b>Геометрия</b> · {turning ? "Dmax" : "d"} = {formatValue(input.diameter_mm)} мм ·
        {" "}Ход {formatValue(input.length_mm)} + {formatValue(input.approach_mm)} + {formatValue(input.overrun_mm)} мм ·
        {" "}{turning ? "Проходов" : "Отверстий"} {input.count} · {input.geometry_source}</p>
      <p><b>Исходный режим</b> · {formatValue(input.base_speed_m_min)} м/мин · {formatValue(input.feed_mm_rev)} мм/об · {input.regime_source}</p>
      {input.factors.map((f, i) => {
        const index = input.factors.slice(0, i + 1).filter((other) => other.target === f.target).length;
        return <p key={i}><b>{f.target === "speed" ? "Скорость" : "Подача"} · k{index} = {formatValue(f.value)}</b>
          {" · "}{f.name} · {f.source}</p>;
      })}
      {!input.factors.length && <p>Поправки не применялись.</p>}
      {input.machine_source && <p><b>Принятые параметры</b>
        {input.selected_rpm && " · " + formatValue(input.selected_rpm) + " об/мин"}
        {input.selected_feed_mm_rev && " · " + formatValue(input.selected_feed_mm_rev) + " мм/об"} · {input.machine_source}</p>}
      <Pages id={handbookId} pages={result.pages} />
      <small>Профиль {result.profile} · В подстановках показаны округлённые значения.</small>
    </div>
  </>;
  return (
    <div className={"machining-result" + (compact ? " compact" : "")}>
      {example && <strong>Учебный пример · В расчёте есть условные значения</strong>}
      <div className="machining-values">
        <span>Т₀ на деталь<strong>{formatValue(result.time_min)} мин</strong></span>
        <span>Обороты<strong>{formatValue(result.rpm)} об/мин</strong></span>
        <span>Скорость<strong>{formatValue(result.speed_m_min)} м/мин</strong></span>
        <span>Подача<strong>{formatValue(result.feed_mm_min)} мм/мин</strong></span>
      </div>
      {result.warnings.map((w, index) => <p className="machining-caution" key={index}>{w}</p>)}
      {compact ? trace : <details><summary>Формулы и источники</summary>{trace}</details>}
      <details className="machining-estimate" open={compact || undefined}>
        <summary>Оценка на одну поверхность</summary>
        <b>Укрупнённая оценка по приложению 1, с. 146</b>
        <p>{result.estimate.label}</p>
        <span>{result.estimate.formula} · {result.estimate.substitution} = <b>{formatValue(result.estimate.value)} {result.estimate.unit}</b></span>
        <small>Только для указанного вида обработки по длине поверхности, без добавочных ходов. В расчёт по режимам не входит.</small>
      </details>
    </div>
  );
}

function Entry({ name, label, value, change, error, mode, limit, placeholder, optional }: {
  name: string; label: string; value?: string | null; change: (value: string) => void; error?: string;
  mode?: "decimal" | "numeric"; limit?: number; placeholder?: string; optional?: boolean;
}) {
  const errorId = "machining-error-" + name;
  return (
    <label>{label}
      <input inputMode={mode} aria-label={label} aria-invalid={!!error} aria-required={!optional}
        aria-describedby={error ? errorId : undefined}
        value={value ?? ""} placeholder={placeholder} maxLength={limit ?? (mode ? 13 : 240)}
        onChange={(e) => change(e.target.value)} />
      {error && <small id={errorId} className="machining-error">{error}</small>}
    </label>
  );
}

export function MachiningEditor({ plan, kind, initial, previous, drillDiameters, machine, onChange, open }: EditorProps) {
  const turning = kind === "turning";
  const [expanded, toggle] = useState(!!initial || !!open);
  const [draft, setDraft] = useState(() => draftOf(initial));
  // Keep the last accepted preview locally while the parent blocks a stale save.
  const [accepted, accept] = useState(initial ?? null);
  const [dirty, setDirty] = useState(false);
  const [changed, setChanged] = useState(false);
  const [attempted, setAttempted] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const pending = useRef<AbortController | null>(null);
  const root = useRef<HTMLElement>(null);
  useEffect(() => () => pending.current?.abort(), []);

  const inputs = inputsOf(draft);
  const validation = validate(inputs, draft.count, turning, machine, drillDiameters);
  const issues: Record<string, string> = attempted ? validation : {};
  const speedCount = draft.factors.filter((f) => f.target === "speed").length;
  const passport = !!(inputs.selected_rpm || inputs.selected_feed_mm_rev);

  function resetRequest() {
    pending.current?.abort();
    setBusy(false);
    setError("");
  }

  function update(patch: Partial<Draft>) {
    resetRequest();
    setDraft({ ...draft, ...patch });
    setDirty(true);
    if (!dirty) onChange(null, true);
  }

  function apply(result: Calculation | null, modified: boolean) {
    resetRequest();
    accept(result);
    setDraft(draftOf(result));
    setDirty(false);
    setChanged(modified);
    setAttempted(false);
    onChange(result, false);
  }

  function addFactor(target: Factor["target"]) {
    update({ factors: [...draft.factors, { target, name: "", value: "", source: "" }] });
  }

  async function preview() {
    if (busy) return;
    setAttempted(true);
    if (Object.keys(validation).length) {
      requestAnimationFrame(() => root.current?.querySelector<HTMLInputElement>('[aria-invalid="true"]')?.focus());
      return;
    }
    resetRequest();
    const request = new AbortController();
    pending.current = request;
    setBusy(true);
    try {
      const body: Schema["MachiningPreviewRequest"] = { version: plan.version, kind, inputs };
      const { version, calculation } = await json<Schema["MachiningPreview"]>(
        projectPath + "/cards/" + encodeURIComponent(plan.card_id) + "/process-plan/calculation",
        { method: "POST", signal: request.signal, headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body) },
      );
      if (request.signal.aborted) return;
      if (version !== plan.version || calculation.kind !== kind) {
        setError("Версия паспорта или вид операции изменились. Обновите маршрут.");
        return;
      }
      apply(calculation, true);
      requestAnimationFrame(() => root.current?.querySelector(".machining-status")?.scrollIntoView({ block: "start" }));
    } catch (reason) {
      if (!request.signal.aborted) setError(message(reason));
    } finally {
      if (!request.signal.aborted) setBusy(false);
    }
  }

  function field(key: Exclude<keyof Draft, "factors">, label: string, placeholder?: string) {
    const optional = key === "selected_rpm" || key === "selected_feed_mm_rev";
    return <Entry name={key} label={label} value={draft[key]} change={(value) => update({ [key]: value })}
      mode={key.endsWith("source") ? undefined : key === "count" ? "numeric" : "decimal"}
      limit={key === "count" ? 5 : undefined} optional={optional} error={issues[key]} placeholder={placeholder} />;
  }

  return (
    <section className="machining-editor" aria-label="Расчёт режимов" ref={root}>
      <div className="review-between">
        <h3>Режимы и основное время</h3>
        <button type="button" className="link" aria-expanded={expanded} onClick={() => toggle(!expanded)}>
          {expanded ? "Свернуть расчёт" : accepted || dirty ? "Открыть расчёт" : "Рассчитать режимы"}
        </button>
      </div>
      {dirty && <p className="machining-caution" role="status">Данные изменились. Выполните расчёт или отмените ввод, затем сохраните маршрут.</p>}
      {!dirty && changed && !accepted && <p className="machining-status" role="status">
        Расчёт снят. Чтобы записать изменения, нажмите «Сохранить маршрут».
      </p>}
      {expanded && <div className="machining-form">
        <div className="review-between">
          <strong>{turning ? "Продольное точение" : "Непрерывное сверление"}</strong>
          <button type="button" className="link" onClick={() => {
            if ((dirty || accepted) && !window.confirm("Заменить введённые параметры учебным примером?")) return;
            setAttempted(false);
            update(example(kind));
          }}>Заполнить учебный пример</button>
        </div>
        <p>{turning ? "Одинаковые проходы с постоянными оборотами. Для расчёта укажите максимальный диаметр обработки." :
          "Одинаковые отверстия без промежуточного вывода сверла. Врезание и перебег вместе составляют l₁. Учтите длину вершины один раз."}
          {" "}После сохранения Т₀ учитывается при нормировании.</p>
        <Pages id={plan.calculation_handbook_id} pages={turning ? [235, 146] : [237, 238, 146]} />
        {!initial && !accepted && previous?.kind === kind && <button type="button" className="link" onClick={() => {
          if (dirty && !window.confirm("Заменить введённые параметры данными прежнего расчёта?")) return;
          setAttempted(false);
          update(draftOf(previous));
        }}>Взять прежние данные для сверки</button>}
        {draft.geometry_source.startsWith("Учебный пример") && <p className="machining-caution">
          Условные значения для проверки формул. Для работы по чертежу замените их и укажите свои источники.
        </p>}
        <div className="machining-grid machining-geometry">
          {field("diameter_mm", turning ? "Диаметр Dmax, мм" : "Диаметр сверла d, мм")}
          {field("length_mm", turning ? "Длина точения l, мм" : "Глубина l, мм")}
          {field("approach_mm", "Врезание, мм")}
          {field("overrun_mm", "Перебег, мм")}
          {field("count", turning ? "Число проходов" : "Число отверстий")}
        </div>
        {!turning && drillDiameters.map((d) => <button key={d} className="link" type="button"
          onClick={() => update({ diameter_mm: d })}>Взять Ø {formatValue(d)} мм у назначенного сверла</button>)}
        {field("geometry_source", "Источник размеров и количества", "Чертёж, лист, номер перехода")}
        <div className="machining-grid">
          {field("base_speed_m_min", "Базовая скорость, м/мин")}
          {field("feed_mm_rev", "Исходная подача, мм/об")}
        </div>
        {field("regime_source", "Источник скорости и подачи", "Каталог инструмента, редакция, таблица и строка")}
        <div className="review-between">
          <strong>Поправки</strong>
          <div className="machining-actions">
            {speedCount < (turning ? 2 : 3) && <button type="button" className="link" onClick={() => addFactor("speed")}>
              <Icon name="review-plus" />К скорости
            </button>}
            {!turning && speedCount === draft.factors.length && <button type="button" className="link" onClick={() => addFactor("feed")}>
              <Icon name="review-plus" />К подаче
            </button>}
          </div>
        </div>
        {!draft.factors.length && <small>Без поправок используются исходные значения. Для каждого коэффициента укажите основание.</small>}
        {draft.factors.map((f, i) => {
          function patch(fields: Partial<Factor>) {
            update({ factors: draft.factors.map((v, j) => i === j ? { ...v, ...fields } : v) });
          }
          return <div key={i} className="machining-factor" role="group"
            aria-label={"Поправка " + (i + 1) + (f.target === "speed" ? " к скорости" : " к подаче")}>
            <div className="review-between">
              <b>{f.target === "speed" ? "К скорости" : "К подаче"} · {i + 1}</b>
              <button type="button" className="editor-danger" onClick={() =>
                update({ factors: draft.factors.filter((_, j) => j !== i) })}>Удалить поправку</button>
            </div>
            <div className="machining-grid">
              <Entry name={"name" + i} label="Название поправки" limit={60} value={f.name}
                error={issues["name" + i]} change={(name) => patch({ name })} />
              <Entry name={"value" + i} label="Коэффициент" mode="decimal" value={f.value}
                error={issues["value" + i]} change={(value) => patch({ value })} />
            </div>
            <Entry name={"source" + i} label="Источник коэффициента" value={f.source} error={issues["source" + i]}
              change={(source) => patch({ source })} placeholder="Справочник, таблица, строка и условия применения" />
          </div>;
        })}
        <strong>Проверка по паспорту станка</strong>
        <small>Если паспорт недоступен, оставьте поля пустыми. Обороты и подача останутся расчётными.</small>
        <div className="machining-grid">
          {field("selected_rpm", "Принятые обороты, об/мин", "Необязательно")}
          {field("selected_feed_mm_rev", "Принятая подача, мм/об", "Необязательно")}
        </div>
        {passport && field("machine_source", "Источник параметров станка", "Паспорт станка, номер и страница")}
        {!!Object.keys(issues).length && <p role="alert" className="machining-error">Проверьте выделенные поля.</p>}
        {error && <p role="alert" className="machining-error">{error}</p>}
        <div className="review-between">
          <div className="machining-actions">
            <button type="button" className="button" disabled={busy || (!dirty && !!accepted)} onClick={preview}>
              {busy ? "Считаем…" : "Рассчитать"}
            </button>
            {dirty && <button type="button" className="link" onClick={() => apply(accepted, changed)}>Отменить ввод</button>}
          </div>
          {accepted && <button type="button" className="editor-danger" onClick={() => apply(null, true)}>Снять расчёт</button>}
        </div>
        {accepted && !dirty && <>
          {changed && <p role="status" className="machining-status">
            Расчёт добавлен в операцию. Чтобы записать изменения, нажмите «Сохранить маршрут».
          </p>}
          <MachiningResult result={accepted} handbookId={plan.calculation_handbook_id} />
        </>}
      </div>}
    </section>
  );
}
