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
  const machines = new Set(plan.operations.flatMap((step) =>
    step.machines.filter((m) => m.status === "candidate").map((m) => m.evidence_id)));
  const provisional = fields.some((f) => !f.confirmed);
  const toolCount = new Set(plan.operations.flatMap((step) => step.tools.map((tool) => tool.row_id))).size;
  return (
    <section className="panel part-passport">
      <div className="review-between">
        <h2>Паспорт детали</h2>
        <a className="link" href={contentUrl(card.drawing_version_id)}>
          <Icon name="file-text1" />Скачать чертёж
        </a>
      </div>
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
      <div className="passport-totals">
        <span>Операции <b>{plan.operations.length}</b></span>
        <span>Кандидаты из ведомости <b>{machines.size}</b></span>
        <span>Инструмент на маршрут <b>{toolCount} поз.</b></span>
        <span>Партия <b>{plan.batch_size ? plan.batch_size.toLocaleString("ru-RU") + " шт." : "не задана"}</b></span>
      </div>
      {!!pending.length && <div className="passport-issues">
        {pending.map((f) => <button key={f.id} onClick={() => review(f.field ?? undefined)}>
          <Icon name="triangle-alert" /><span>{f.message}</span><b>К сверке</b>
        </button>)}
      </div>}
    </section>
  );
}
