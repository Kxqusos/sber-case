import { useCallback, useState } from "react";
import { json, projectPath, type Schema } from "@/lib/api";
import { formatValue } from "@/lib/review";
import { useRequest } from "./requests";
import { empty, issue, names, occupied, proposeRows, type Row } from "./timing-inputs";
import { plural } from "./ui";
import "@/styles/timing-suggestions.css";

type Key = Schema["TimingConditionKey"];
type Inputs = Schema["TimingConditionInputs"];
type Result = Schema["TimingSuggestions"];
type Mount = NonNullable<Inputs["mounting"]>;
export type ConditionForm = Partial<Record<Key, string>>;
type Props = {
  plan: Schema["ProcessPlan"]; step: Schema["ProcessOperation"]; rows: Row[];
  book?: string | null; busy: boolean; fields: ConditionForm;
  updateFields: (form: ConditionForm) => void; change: (rows: Row[]) => void;
  focusRow: (index: number) => void; regimes?: () => void;
};

const labels: Record<Key, string> = {
  center_height_mm: "Высота центров, мм", max_drilling_mm: "Макс. Ø сверления станка, мм",
  mounting: "Установка детали", tool_count: "Число инструментов",
  mechanical_feed: "Механическая подача", vertical_or_radial: "Вертикальный или радиальный станок",
};
const mounts: Record<Mount, string> = {
  centres: "В центрах", chuck: "Самоцентрирующий патрон",
  table_unclamped: "На столе без крепления", other: "Другой способ",
};
const keys = Object.keys(labels) as Key[];
const source = { calculation: "из расчёта режимов", transitions: "по переходам", saved: "из сохранённой нормы" };

function parse(form: ConditionForm) {
  const values: Inputs = {};
  const errors: ConditionForm = {};
  for (const key of keys) {
    const value = form[key]?.trim();
    if (!value) continue;
    if (key === "tool_count") {
      if (/^[1-9]\d{0,4}$/.test(value) && Number(value) <= 10000) values.tool_count = Number(value);
      else errors[key] = "Целое число от 1 до 10 000.";
    } else if (key === "center_height_mm" || key === "max_drilling_mm") {
      const decimal = value.replace(",", ".");
      if (/^(?:0|[1-9]\d{0,5})(?:\.\d{1,6})?$/.test(decimal) && Number(decimal) > 0) values[key] = decimal;
      else errors[key] = "Укажите положительный размер в мм.";
    } else if (key === "mounting") {
      if (Object.hasOwn(mounts, value)) values.mounting = value as Mount;
    } else if (value === "yes" || value === "no") {
      values[key] = value === "yes";
    }
  }
  return { values, errors };
}

function Condition({ field, value, error, turning, set }: {
  field: Key; value: string; error?: string; turning: boolean; set: (value: string) => void;
}) {
  const numeric = field === "tool_count";
  return <label>
    <span>{labels[field]}</span>
    {numeric || field.endsWith("_mm") ? (
      <input inputMode={numeric ? "numeric" : "decimal"} value={value} aria-invalid={!!error}
        placeholder={numeric ? "Количество" : "По паспорту станка"} maxLength={numeric ? 5 : 13}
        onChange={(e) => set(e.target.value)} />
    ) : <select value={value} onChange={(e) => set(e.target.value)}>
      <option value="">Не указано</option>
      {field === "mounting" ? (turning ? ["centres", "chuck", "other"] : ["table_unclamped", "other"])
        .map((key) => <option value={key} key={key}>{mounts[key as Mount]}</option>) :
        <><option value="yes">Да</option><option value="no">Нет</option></>}
    </select>}
    {error && <small className="timing-error">{error}</small>}
  </label>;
}

export function TimingSuggestions({ plan, step, rows, book, busy, fields, updateFields, change, focusRow, regimes }: Props) {
  const { values, errors } = parse(fields);
  const valid = !Object.keys(errors).length;
  const query: Schema["TimingSuggestionRequest"] = {
    version: plan.version, operation_id: step.id, equipment_version_id: plan.equipment_version_id,
    occupied: occupied(rows), conditions: values,
  };
  const body = JSON.stringify(query);
  // Preserve the controls (and keyboard focus) while recalculating. Only the
  // response for the current inputs is eligible for application.
  const [last, remember] = useState<Result>();
  const load = useCallback(async (signal: AbortSignal) => {
    if (!valid) return null;
    const result = await json<Result>(projectPath + "/cards/" + encodeURIComponent(plan.card_id) +
      "/process-plan/timing/suggestions", {
      method: "POST", headers: { "Content-Type": "application/json" }, signal, body,
    });
    if (result.version !== plan.version || result.operation_id !== step.id || result.kind !== step.kind ||
        result.equipment_version_id !== plan.equipment_version_id) return "stale";
    if (!signal.aborted) remember(result);
    return result;
  }, [body, valid, plan.card_id, plan.version, plan.equipment_version_id, step.id, step.kind]);
  const { value, error, retry } = useRequest(load, 180);
  const data = value && value !== "stale" ? value : undefined;
  const layout = data ?? last;
  const { draft, offers, warning } = proposeRows(rows, data?.suggestions ?? [], step.kind);
  const derived = layout?.derived ?? [];
  const ask = keys.filter((key) => !derived.some((entry) => entry.field === key) &&
    (layout?.missing.some((m) => m.field === key) || fields[key] !== undefined));
  const applied = rows.filter((r) => r.suggested);
  const needsTime = step.transition_basis && !step.transition_time_min;
  const pending = draft.flatMap((r) => issue(r) ? [{ row: r, index: rows.indexOf(r) }] : []);
  const basic = rows.find((row) => row.category === "basic");
  const unavailable = !basic && !needsTime && data?.missing.find((m) => m.field === "basic");
  const needsBasic = needsTime || unavailable || (basic && issue(basic));
  const details = data?.missing.filter((m) => Object.hasOwn(labels, m.field)
    ? data.conditions[m.field as Key] !== null
    : !(m.field === "basic" && (needsTime || unavailable))) ?? [];

  function set(key: Key, next: string) {
    if (applied.length) {
      if (!window.confirm("При смене условий заново подберём нормы. Заполненные вручную строки останутся. Продолжить?")) return;
      change(rows.map((r) => r.suggested ? empty(r.category) : r));
    }
    updateFields({ ...fields, [key]: next });
  }

  return <section className="norm-suggest" aria-label="Автоподбор норм">
    <div className="review-between">
      <strong>Автоподбор норм</strong>
      {data?.basic_min && data.basic_source && <span className="norm-basic">
        Т₀ · {formatValue(data.basic_min)} мин · {source[data.basic_source]}
      </span>}
      {needsBasic && regimes && <button type="button" className="link" disabled={busy} onClick={regimes}>
        {needsTime ? "Уточнить время переходов" : "Рассчитать режимы"}
      </button>}
    </div>
    {needsTime && <p className="timing-warning">Для расчёта Т₀ заполните время каждого перехода. Оценки по размерам в норму не входят.</p>}
    {unavailable && <p className="timing-warning">{unavailable.reason}</p>}
    {derived.length > 0 && <div className="norm-evidence">
      {derived.map(({ field, reason }) => <span key={field}>{reason}
        {(field === "tool_count" || field === "mounting") && <button type="button" className="link"
          disabled={busy} onClick={() => set(field, String(layout?.conditions[field] ?? ""))}>
          Изменить {field === "tool_count" ? "количество" : "установку"}
        </button>}
      </span>)}
    </div>}
    {ask.length > 0 && <div className="norm-conditions" role="group" aria-label="Условия для подбора по пособию">
      {ask.map((key) => <Condition key={key} field={key} value={fields[key] ?? ""} error={errors[key]}
        turning={step.kind === "turning"} set={(next) => set(key, next)} />)}
    </div>}
    {error ? <p role="alert">{error} <button type="button" className="link" onClick={retry}>Повторить подбор</button></p> :
      value === "stale" ? <p role="alert">Маршрут изменился. Откройте актуальную версию.</p> :
        valid && !data && <small role="status">Ищем подходящие нормативы…</small>}
    {data?.warnings.map((line, i) => <p key={i} className="timing-warning">{line}</p>)}
    {warning && <p className="timing-warning">{warning}</p>}
    {details.length > 0 && <details className="norm-explain">
      <summary>Почему нужны дополнительные данные?</summary>
      {details.map(({ field, reason }) => <p key={field}>{reason}</p>)}
    </details>}
    {offers.map(({ standard: s, reason }) => <div key={s.id} className="norm-offer">
      <details>
        <summary>{names[s.rule.category]} · <b>{formatValue(s.rule.value)} {s.rule.unit === "percent" ? "%" : "мин"}</b></summary>
        <p>{s.rule.label}. {reason}</p>
      </details>
      {book && s.page ? <a href={projectPath + "/document-versions/" + encodeURIComponent(book) + "/pages/" + s.page}
        target="_blank" rel="noopener noreferrer">Пособие · с. {s.page}</a> : <small>{s.rule.source}</small>}
    </div>)}
    {offers.length > 0 && <div className="norm-apply">
      <button type="button" className="button" disabled={busy}
        onClick={() => change(draft)}>Применить {plural(offers.length, "норму", "нормы", "норм")}</button>
      <small>Заполним только пустые строки. Проверьте их перед сохранением.</small>
    </div>}
    {!!applied.length && <span className="norm-basic" role="status">В форме {plural(applied.length, "подобранная норма", "подобранные нормы", "подобранных норм")}. Для правки нажмите на источник в строке.</span>}
    {!!pending.length && <div className="norm-missing">Осталось указать
      {pending.map(({ row, index }, i) => index < 0 ?
        <span key={i}>{names[row.category]} после применения</span> :
        <button key={i} className="link" type="button"
          title={data?.missing.find((m) => m.field === row.category)?.reason ?? issue(row)}
          onClick={() => focusRow(index)}>{names[row.category]}{row.value && !row.source.trim() ? " · источник" : ""}</button>)}
    </div>}
  </section>;
}
