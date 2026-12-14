import { contentUrl, type Card, type Schema } from "@/lib/api";
import { fieldName, formatValue, unitOf, type CardField } from "@/lib/review";
import { groupLabel } from "./thread-groups";
import { Icon } from "./ui";
import "@/styles/next-step.css";

type Props = {
  card: Card;
  plan: Schema["ProcessPlan"];
  review: (field?: string) => void;
  check: () => void;
  edit?: () => void;
  parameters?: () => void;
  geometry?: () => void;
  needsSave: boolean;
};

const places: Record<string, string> = {
  material: "основная надпись или таблица исполнений",
  mass: "графа «Масса» в основной надписи",
  length: "габаритная размерная линия выбранного рисунка",
  diameter: "столбец ØД в таблице исполнений",
  coating: "столбец покрытия в строке исполнения",
  thread: "выноска у группы отверстий",
  shaft_end: "изображение конца вала",
  contact_patch: "пункт о прилегании в технических требованиях",
  nitriding: "пункт об азотировании в технических требованиях",
  casting_accuracy: "требования к отливке",
  substitutes: "разрешённые замены материала",
  prohibited_defects: "запреты в технических требованиях",
  allowed_defects: "допуски дефектов в технических требованиях",
};

function parameter(f: CardField) {
  const reading = f.confirmed ? f.accepted : f.proposed;
  if (!reading?.value) return f.raw_value ? formatValue(f.raw_value, unitOf(f)) : "Ввести по чертежу";
  const deviations = [reading.upper, reading.lower].map((s, i) =>
    s == null ? "" : (i ? "ниж. " : "верх. ") + (Number(s) > 0 ? "+" : "") + formatValue(s, reading.unit)).filter(Boolean);
  return [formatValue(reading.value, reading.unit), ...deviations, reading.scope].filter(Boolean).join(" · ");
}

export function PartPassport({ card, plan, review, check, edit, parameters, geometry, needsSave }: Props) {
  const rows = card.fields.flatMap((f) => {
    const issue = card.findings.find((item) => item.field === f.field && item.state === "open");
    if (f.thread_groups?.length) return f.thread_groups.map((group, i) => ({
      id: "thread:" + group.evidence_id, title: "Резьба " + groupLabel(group, i),
      action: "Открыть выноску", reason: "Сверьте маркировку и число отверстий у выделенной стрелки.",
      value: group.raw_text, done: group.confirmed, priority: 1,
    }));
    const absent = !f.proposed?.value;
    const label = fieldName(f.field);
    const value = parameter(f);
    const where = places[f.field] ?? "указанный фрагмент чертежа";
    return [{
      id: f.field, title: label + (!absent && value.length < 36 ? " · " + value : ""),
      action: absent ? "Найти на чертеже" : "Сверить с чертежом",
      reason: issue?.message ?? (absent ?
        "Нет прочитанного значения. Где искать — " + where + "." :
        "Проверьте значение и подтвердите его. Источник — " + where + "."),
      value, done: f.confirmed && !issue, priority: issue ? 0 : absent ? 2 : 3,
    }];
  });
  const pending = rows.filter((f) => !f.done).sort((a, b) => a.priority - b.priority);
  const next = pending[0];
  const final = !!card.plan_edit?.finalization;
  function action() {
    if (final) return;
    if (needsSave && edit) return { title: "Изменились условия выбора оборудования", reason: "Перепроверьте назначения и сохраните маршрут.", label: "Проверить назначения", go: edit };
    if (next) return { title: next.title, reason: next.reason, label: parameters ? next.action : "Открыть источник", go: () => review(next.id) };
    if (!rows.length) return { title: "Нет данных для сверки", reason: "Откройте чертёж и выделите область с нужной записью.", label: "Открыть чертёж", go: () => review() };
    if (!plan.operations.length && edit) return { title: "Добавьте первую операцию", reason: "Укажите вид обработки и выберите станок из ведомости.", label: "Составить маршрут", go: edit };
    if (!plan.engineering && geometry) return { title: "Определите переходы для операций", reason: "Сверьте выноски и выберите, какие поверхности добавить в маршрут.", label: "Посмотреть переходы", go: geometry };
    if (!card.batch_size && parameters) return { title: "Размер партии не указан", reason: "Введите число деталей для расчёта времени на всю партию.", label: "Указать партию", go: parameters };
    return { title: plan.route_check.complete ? "Маршрут заполнен" : "Проверьте маршрут по операциям",
      reason: plan.route_check.complete ? "Сверьте итоговую карту перед фиксацией." : "Откройте список недостающих данных и перейдите к нужной операции.",
      label: "Проверить маршрут", go: check };
  }
  const task = action();
  return <section className="panel drawing-tasks">
    {task && <div className="drawing-next">
      <div>
        <span className="next-kicker">{parameters ? "Следующий шаг" : "Для просмотра"}</span>
        <strong>{task.title}</strong>
        <p>{task.reason}</p>
      </div>
      <button type="button" className="button" onClick={task.go}>{task.label}<Icon name="arrow-right" /></button>
    </div>}
    <div className="drawing-nav">
      <details>
        <summary>
          <Icon name="chevron-down1" />
          <strong>Данные чертежа</strong>
          <span>{rows.length ? "Проверено " + (rows.length - pending.length) + " из " + rows.length : "Нет значений"}</span>
        </summary>
        <div className="drawing-task-list">
          {[...pending, ...rows.filter((f) => f.done)].map((f, index) =>
            <button type="button" key={f.id + index} onClick={() => review(f.id)}>
              <span><strong>{f.title}</strong>
                <small>{f.done ? f.value : f.reason}</small></span>
              <b>{f.done ? "Открыть" : f.action}</b>
            </button>)}
        </div>
      </details>
      <a className="link" href={contentUrl(plan.drawing_version_id)} target="_blank" rel="noreferrer">
        <Icon name="file-text1" />Чертёж
      </a>
    </div>
  </section>;
}
