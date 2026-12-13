import { contentUrl, type Card, type Schema } from "@/lib/api";
import { fieldName, formatValue, type CardField } from "@/lib/review";
import { Icon } from "./ui";

type Props = {
  card: Card;
  plan: Schema["ProcessPlan"];
  review: (field?: string) => void;
};

function parameter(field: CardField) {
  const reading = field.confirmed ? field.accepted : field.proposed;
  if (!reading?.value) return "Не распознано";
  const deviations = [reading.upper, reading.lower].map((s, i) =>
    s == null ? "" : (i ? "ниж. " : "верх. ") + (Number(s) > 0 ? "+" : "") + formatValue(s, reading.unit)).filter(Boolean);
  return [formatValue(reading.value, reading.unit), ...deviations, reading.scope].filter(Boolean).join(" · ");
}

export function PartPassport({ card, plan, review }: Props) {
  const features = ["material", "length", "mass", "diameter", "coating", "shaft_end", "thread", "contact_patch"];
  const fields = card.fields.filter((f) => features.includes(f.field) && (f.confirmed || f.proposed || f.raw_value))
    .sort((a,b) => features.indexOf(a.field) - features.indexOf(b.field));
  const pending = card.findings.filter((f) => f.state === "open");
  const provisional = fields.some((f) => !f.confirmed);
  return (
    <section className="panel part-passport">
      <details>
        <summary>
          <strong>Паспорт детали</strong>
          {fields.slice(0, 3).map((field) => <span className="passport-inline" title={parameter(field)}
            key={JSON.stringify([field.field, field.scope])}>{fieldName(field.field)} <b>{parameter(field)}</b></span>)}
          {pending.length > 0 ? <span className="route-alert">Замечания · {pending.length}</span> :
            provisional && <span className="route-muted">Не проверено</span>}
          <Icon name="chevron-down1" />
        </summary>
      {fields.length > 0 && <div className="passport-values">
        {fields.map((f) => {
          const flagged = pending.some((issue) => issue.field === f.field);
          return <button key={JSON.stringify([f.field, f.scope])} className={flagged ? "attention" : ""}
            onClick={() => review(f.field)} title="Сверить с чертежом">
            <small>{fieldName(f.field)}{f.confirmed ? " · Принято" : flagged ? " · Проверить" : ""}</small>
            <strong>{parameter(f)}</strong>
          </button>;
        })}
      </div>}
      {provisional && <p className="passport-tip">Поля без отметки «Принято» распознаны автоматически.
        Нажмите на параметр, чтобы открыть его на чертеже.</p>}
      {!fields.length && <button className="link" onClick={() => review()}>Уточнить данные по чертежу</button>}
      {!!pending.length && <div className="passport-issues">
        {pending.map((f) => <button key={f.id} onClick={() => review(f.field ?? undefined)}>
          <Icon name="triangle-alert" /><span>{f.message}</span><b>К сверке</b>
        </button>)}
      </div>}
      </details>
      <a className="link" href={contentUrl(plan.drawing_version_id)}>
        <Icon name="file-text1" />Чертёж
      </a>
    </section>
  );
}
