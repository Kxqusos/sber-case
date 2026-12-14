import { useState, type ReactNode } from "react";
import type { Schema } from "@/lib/api";
import { formatValue } from "@/lib/review";
import { unitLabel } from "@/lib/tools";
import { toolKinds, toolNames, toolTotals } from "./operation-tools";
import { groupLabel, type ThreadGroups } from "./thread-groups";
import { Icon, plural } from "./ui";
import "@/styles/plan-tools.css";

type Plan = Schema["ProcessPlan"];
type Operation = Schema["ProcessOperation"];
type Show = (id: string) => void;

export function groupedTools(plan: Plan) {
  const sums = toolTotals(plan.operations);
  const groups = new Map<string, { tool: Schema["OperationTool"]; numbers: string[]; total: string }>();
  for (const step of plan.operations) {
    for (const tool of step.tools) {
      const row = groups.get(tool.row_id);
      if (row) row.numbers.push(step.number);
      else groups.set(tool.row_id, {
        tool, numbers: [step.number], total: String(sums.get(tool.row_id) ?? 0),
      });
    }
  }
  return Array.from(groups.values());
}

export function AttachedTools({ step, show }: { step: Operation; show: Show }) {
  return step.tools.map((row) => (
    <div key={row.row_id} className="attached-tool">
      <div className="review-between">
        <small>{toolNames[row.kind]}{row.diameter_mm && " · Ø" + formatValue(row.diameter_mm, "mm")}</small>
        <b>{row.quantity} {unitLabel(row.unit)}</b>
      </div>
      <strong>{row.raw_name}</strong>
      <div className="history-links">
        <button className="link" onClick={() => show(row.evidence_id)}>
          <Icon name="crosshair1" />Склад · Строка {row.row_number}
        </button>
        {row.drawing_evidence_id && <button className="link" onClick={() => show(row.drawing_evidence_id!)}>
          <Icon name="crosshair1" />Выноска резьбы
        </button>}
      </div>
    </div>
  ));
}

export function PlanToolsSummary({ plan, show }: { plan: Plan; show: Show }) {
  const groups = groupedTools(plan);
  return (
    <section className="panel tool-summary">
      <div className="review-between">
        <h2>На весь маршрут</h2>
        <span className="badge">{plural(groups.length, "позиция", "позиции", "позиций")}</span>
      </div>
      {plan.as_of && <p>Склад на {plan.as_of.split("-").reverse().join(".")} · Без резервирования</p>}
      {!groups.length && <p>Здесь появится общая потребность по каждой выбранной строке склада.</p>}
      {groups.map(({ tool, total, numbers }) => (
        <div className="tool-summary-item" key={tool.row_id}>
          <small>{numbers.length === 1 ? "Операция" : "Операции"} {numbers.join(", ")}</small>
          <strong>{tool.raw_name}</strong>
          <div className="review-between">
            <span>Нужно <b>{total} {unitLabel(tool.unit)}</b></span>
            <span>В наличии {formatValue(tool.available)} {unitLabel(tool.unit)}</span>
          </div>
          <button type="button" className="link" onClick={() => show(tool.evidence_id)}>
            <Icon name="crosshair1" />Строка {tool.row_number}
          </button>
        </div>
      ))}
    </section>
  );
}

export function PlanTools({ plan, show, choose, review, tapPanel, autoTools, initialTapRequest, threadGroups }: {
  plan: Plan; show: Show; choose?: (step?: Operation) => void;
  review: (field?: string) => void; tapPanel: ReactNode; autoTools?: ReactNode;
  initialTapRequest?: boolean; threadGroups?: ThreadGroups;
}) {
  const [request, setRequest] = useState(!!initialTapRequest);
  const steps = plan.operations.filter((op) => toolKinds[op.kind].length > 0);
  const pending = threadGroups?.find((g) => !g.confirmed);
  return (
    <>
      <nav className="tool-mode" aria-label="Подбор инструмента">
        <button aria-pressed={!request} onClick={() => setRequest(false)}>По операциям</button>
        <button aria-pressed={request} onClick={() => setRequest(true)}>Заявка на метчики</button>
      </nav>
      {request ? <>
        <p className="tool-request-note">Заявка на метчики используется в листе сверки.{choose && " Для назначения инструмента откройте «По операциям»."}</p>
        {tapPanel}
      </> : (
        <div className="review-grid tool-overview">
          <section className="panel tool-by-operation">
            <div className="review-between">
              <h2>Режущий инструмент</h2>
              <div className="tool-actions">
                {autoTools}
                {choose && <button type="button" className="review-outline" onClick={() => choose()}>
                  <Icon name="pencil" />Редактировать маршрут
                </button>}
              </div>
            </div>
            <p>{choose ? "Выберите операцию и укажите, сколько инструментов нужно для неё." : "Показаны сохранённые назначения. Только просмотр."}</p>
            {!plan.as_of && <p className="tool-blocked">Для подбора необходим паспорт с загруженным снимком склада.</p>}
            {choose && plan.as_of && pending && threadGroups && steps.some((s) => toolKinds[s.kind].includes("tap")) &&
              <div className="thread-choice">
                <small>Для подбора метчика подтвердите обозначение на чертеже.</small>
                <button type="button" className="link" onClick={() => review("thread:" + pending.evidence_id)}>
                  <Icon name="crosshair1" />Сверить группу {groupLabel(pending, threadGroups.indexOf(pending))}
                </button>
              </div>}
            {!steps.length && <p>В маршруте пока нет точения, сверления, фрезерования или обработки резьбы.</p>}
            {steps.map((op) => (
              <article key={op.id} className="tool-operation">
                <div className="review-between">
                  <div className="tool-operation-title">
                    <span className="plan-number">{op.number}</span>
                    <div className="plan-title">
                      <strong>{op.title}</strong>
                      <small>{op.surface}{op.machine && " · " + (op.machine.model || op.machine.machine)}</small>
                    </div>
                  </div>
                  {choose && plan.as_of && <button type="button" className="link" onClick={() => choose(op)}>
                    <Icon name="review-wrench" />{op.tools.length ? "Изменить подбор" : "Подобрать инструмент"}
                  </button>}
                </div>
                {!op.tools.length && <small>{toolKinds[op.kind].map((k) => toolNames[k]).join(" · ")}</small>}
                {choose && op.kind === "threading" && plan.as_of && !threadGroups?.length && !plan.tool_matches.length && !op.tools.some((r) => r.kind === "tap") &&
                  <button type="button" className="link" onClick={() => review("thread")}>Сверить выноску резьбы</button>}
                <AttachedTools step={op} show={show} />
              </article>
            ))}
          </section>
          <aside className="plan-side">
            <PlanToolsSummary plan={plan} show={show} />
            <section className="panel">
              <h3>Перед назначением</h3>
              <p>Сверьте маркировку, диаметр, тип крепления и применимость к станку и материалу. Сервис проверяет вид инструмента, заданные признаки и остаток.</p>
              <p>Количество из одной строки суммируется по всем операциям. Штуки и комплекты проверяются отдельно.</p>
            </section>
          </aside>
        </div>
      )}
    </>
  );
}
