import { useState } from "react";
import { Icon } from "./ui";
import { markingParts } from "@/lib/tools";
import { fieldName, isRequirement, unitName, unitOf, type CardField, type Decision, type PdfAddress } from "@/lib/review";

export type Decide = (item: Decision, region?: PdfAddress) => Promise<boolean>;
type Props = {
  field: CardField;
  issue?: string;
  busy: boolean;
  source?: string;
  callout?: string;
  selection?: PdfAddress;
  submit: Decide;
  cancel: () => void;
};

const decimal = (n: string) => n.trim().replace(",", ".").replace("−", "-").replace(/^\+/, "");
const valid = (n: string) => /^-?(0|[1-9]\d*)(\.\d+)?$/.test(n);

/** Manual changes need a real source and an explanation, even on model failure. */
export function CorrectionForm({ field, issue, source, callout, selection, submit, cancel, busy }: Props) {
  const initial = field.accepted ?? field.proposed;
  const [value, setValue] = useState(() => {
    if (callout) {
      const [size, tolerance] = markingParts(callout);
      if (tolerance !== "—") return size + "-" + tolerance;
    }
    return initial?.value ?? field.raw_value ?? "";
  });
  const [lower, setLower] = useState(initial?.lower ?? "");
  const [upper, setUpper] = useState(initial?.upper ?? "");
  const [scope, setScope] = useState(initial?.scope ?? field.scope ?? "");
  const [reason, setReason] = useState("");
  const key = field.field;
  const unit = unitOf(field);
  const number = ["length", "mass", "contact_patch"].includes(key);
  const normalized = number ? decimal(value) : value.trim();
  const low = decimal(lower);
  const high = decimal(upper);
  const invalid = number && !!normalized && (!valid(normalized) || Number(normalized) < 0 ||
    (key === "length" && Number(normalized) <= 0) || (key === "contact_patch" && Number(normalized) > 100));
  const toleranceError = (low && !valid(low)) || (high && !valid(high)) || (low && high && Number(low) > Number(high));
  const ready = !!normalized && !invalid && !toleranceError && reason.trim() && (selection || source) && !busy;

  function save(event: React.FormEvent) {
    event.preventDefault();
    if (!ready) return;
    void submit({
      action: "correct", field: key, finding_id: issue, value: normalized, unit, reason: reason.trim(),
      evidence_ids: source ? [source] : [],
      ...(key === "length" && { lower: low || null, upper: high || null }),
      ...(scope.trim() && { scope: scope.trim() }),
    }, selection);
  }

  return (
    <form className="review-correction" onSubmit={save}>
      <fieldset className="card-form" disabled={busy}>
        <label>{fieldName(key)}{unit && ", " + unitName(unit)}
          {isRequirement(key) ? (
            <textarea required value={value} rows={5} maxLength={4000} onChange={(e) => setValue(e.target.value)} />
          ) : (
            <input required inputMode={number ? "decimal" : "text"} value={value} maxLength={number ? 100 : 4000}
              onChange={(e) => setValue(e.target.value)} />
          )}
        </label>
        {invalid && <small role="alert">Проверьте значение. {key === "contact_patch" ? "Допустимо от 0 до 100 %." : "Введите число в указанных единицах."}</small>}
        {key === "length" && (
          <div className="fields">
            <label>Нижнее отклонение, мм<input value={lower} inputMode="decimal" maxLength={100} onChange={(e) => setLower(e.target.value)} /></label>
            <label>Верхнее отклонение, мм<input value={upper} inputMode="decimal" maxLength={100} onChange={(e) => setUpper(e.target.value)} /></label>
          </div>
        )}
        {toleranceError && <small role="alert">Проверьте формат и порядок отклонений.</small>}
        {key === "contact_patch" && <label>К каким поверхностям относится требование
          <input value={scope} maxLength={300} onChange={(e) => setScope(e.target.value)} />
        </label>}
        <label>Основание исправления
          <textarea required value={reason} maxLength={4000} onChange={(e) => setReason(e.target.value)} />
        </label>
        <small>{selection ? `Источник — выделенная область, лист ${selection.page}` : source
          ? "Источник — отмеченный фрагмент на чертеже. Можно выделить другой."
          : "Нажмите «Выделить» над чертежом и укажите область с нужной записью."}</small>
        <div className="actions">
          <button type="button" className="cancel" onClick={cancel}>Отмена</button>
          <button type="submit" className="button" disabled={!ready}>
            <Icon name="review-check" />{key === "length" ? "Сохранить размер" : "Сохранить значение"}
          </button>
        </div>
      </fieldset>
    </form>
  );
}

export function QuestionForm({ submit, busy, cancel, assignee, recipient, finding }: {
  submit: Decide; busy: boolean; cancel: () => void; assignee: string; recipient: string; finding: string;
}) {
  const [question, setQuestion] = useState("");
  return (
    <form className="review-correction" onSubmit={(event) => {
      event.preventDefault();
      if (question.trim()) void submit({ action: "request_clarification", finding_id: finding, assignee_id: assignee, question: question.trim() });
    }}>
      <fieldset className="card-form" disabled={busy}>
        <label>Вопрос для уточнения
          <textarea required maxLength={4000} value={question} onChange={(e) => setQuestion(e.target.value)} />
        </label>
        <small>Ответственный — {recipient}. Замечание останется открытым.</small>
        <div className="actions">
          <button className="cancel" type="button" onClick={cancel}>Отмена</button>
          <button className="button" type="submit" disabled={!question.trim()}>Сохранить вопрос</button>
        </div>
      </fieldset>
    </form>
  );
}
