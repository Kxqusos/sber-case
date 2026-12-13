import { useCallback, useState } from "react";
import { dateTime, Failure, Pager, Status } from "./ui";
import { useRequest } from "./requests";
import { useWorkspace } from "./workspace";
import { EvidenceDialog } from "./evidence-dialog";
import { MachiningResult } from "./machining";
import { TimingResult, TimingSummary } from "./timing";
import { EngineeringSummary, TransitionList } from "./engineering";
import type { Card } from "@/lib/api";
import { fieldName, formatValue, getHistory, getVersion, readingSource, type Decision } from "@/lib/review";
import { unitLabel } from "@/lib/tools";

const titles: Record<string, string> = {
  created: "Создан черновик", updated: "Изменены данные паспорта",
  plan_saved: "Сохранён маршрут", plan_reset: "Восстановлен автоматический маршрут",
  route_finalized: "Зафиксирован маршрут", route_reopened: "Маршрут возвращён в работу",
  extraction_started: "Запущено распознавание", extraction_completed: "Подготовлены предложения",
  extraction_failed: "Распознавание не удалось", manual_review: "Открыта ручная проверка",
  decisions: "Сохранено решение", check_started: "Запущена сверка", check_completed: "Сверка выполнена",
  check_failed: "Сверка не завершена", tool_selected: "Выбран инструмент",
  report_started: "Начата подготовка листа", report_completed: "Подготовлен черновик листа",
  report_failed: "Лист не сформирован",
};

function decisionText(item: Decision) {
  if (item.action === "request_clarification") return item.question;
  if (item.action === "dismiss" || item.action === "reopen") return item.reason;
  const label = item.action === "correct" ? "Исправлено" : "Подтверждено";
  return `${label} · ${fieldName(item.field)} · ${formatValue(item.value, item.unit)}${item.reason ? " · " + item.reason : ""}`;
}

function Snapshot({ id, version, show }: { id: string; version: number; show: (id: string) => void }) {
  const load = useCallback(() => getVersion(id, version), [id, version]);
  const { value, error, retry } = useRequest(load);
  if (error) return <Failure error={error} retry={retry} />;
  if (!value) return <small role="status">Загружаем версию…</small>;
  return (
    <div className="review-snapshot">
      <Status stage={value.stage} />
      <strong>{value.name} · Исполнение {value.execution} · Рис. {value.figure}</strong>
      {value.plan_edit && <>
        <strong>Сохранённый маршрут · {value.plan_edit.operations.length} оп.</strong>
        {value.plan_edit.finalization && <small>Карта {value.plan_edit.finalization.designation} · {value.plan_edit.finalization.author}</small>}
        {value.plan_edit.engineering && <EngineeringSummary study={value.plan_edit.engineering} />}
        {value.plan_edit.time_summary && <TimingSummary summary={value.plan_edit.time_summary} compact />}
        {value.plan_edit.operations.map(({ id, number, title, surface, description, machine, tools, calculation, timing }) => (
          <div key={id}>
            <strong>{number} · {title}</strong>
            <small>{surface}</small>
            <p>{description}</p>
            {value.plan_edit?.engineering && <TransitionList study={value.plan_edit.engineering} operationId={id} />}
            {calculation && <details><summary>Режимы и основное время</summary><MachiningResult result={calculation} compact /></details>}
            {timing && <TimingResult result={timing} />}
            {machine ? <div className="history-links">
              <button type="button" className="link" onClick={() => show(machine.evidence_id)}>
                {machine.model || machine.machine} · Лист {machine.page}
                {machine.table && " · Таблица " + machine.table}
                {machine.row_number && " · Строка " + machine.row_number}
              </button>
            </div> : <small>Оборудование не назначено</small>}
            {tools?.map((row) => <div key={row.row_id}>
              <p>{row.raw_name} · Назначено {row.quantity} {unitLabel(row.unit)} · Остаток {row.available} {unitLabel(row.unit)}</p>
              <div className="history-links">
                <button className="link" onClick={() => show(row.evidence_id)}>
                  Склад на {row.as_of.split("-").reverse().join(".")} · Строка {row.row_number}
                </button>
                {row.drawing_evidence_id && <button className="link" onClick={() => show(row.drawing_evidence_id!)}>Выноска</button>}
              </div>
            </div>)}
          </div>
        ))}
        <strong>Поля паспорта</strong>
      </>}
      {value.fields.map((field) => (
        <div key={field.field + (field.scope ?? "")}>
          <strong>{fieldName(field.field)}</strong> · {formatValue(field.raw_value, field.unit)}
          {field.proposed && <small>{readingSource(field.proposed)} · {formatValue(field.proposed.value, field.proposed.unit)}</small>}
          {field.accepted && <small>Принято · {formatValue(field.accepted.value, field.accepted.unit)}</small>}
        </div>
      ))}
    </div>
  );
}

/** Browse immutable versions without replacing the live editing context. */
export function ReviewHistory({ card }: { card: Card }) {
  const { user } = useWorkspace();
  const [cursors, setCursors] = useState<string[]>([]);
  const [open, setOpen] = useState<number>();
  const [source, setSource] = useState<string>();
  const load = useCallback(() => getHistory(card.id, cursors.at(-1)), [card, cursors]);
  const { value, error, retry } = useRequest(load);
  return (
    <section className="panel review-history">
      <h2>История проверки</h2>
      {error ? <Failure error={error} retry={retry} /> : !value ? <p className="notice" role="status">Загружаем историю…</p> : (
        <>
          {!value.items.length && <p className="notice">Пока нет записей.</p>}
          {value.items.map((entry) => (
            <article key={entry.id}>
              <time dateTime={entry.occurred_at}>{dateTime(entry.occurred_at)} МСК</time>
              <div>
                <h3>{titles[entry.event_type] ?? "Изменение проверки"}</h3>
                <small>{entry.actor_id === null ? "Система" : entry.actor_id === user.id ? user.display_name : entry.actor_id}</small>
                {entry.reason && <p>{entry.reason}</p>}
                {entry.decisions?.map((decision, i) => <p key={i}>{decisionText(decision)}</p>)}
                {!!entry.evidence_ids?.length && <div className="history-links">
                  {entry.evidence_ids.map((id, i) => (
                    <button className="link" key={id} onClick={() => setSource(id)}>Источник {i + 1}</button>
                  ))}
                </div>}
                {open === entry.version && <Snapshot id={card.id} version={entry.version} show={setSource} />}
              </div>
              <button className="link" aria-expanded={open === entry.version} onClick={() => setOpen(open === entry.version ? undefined : entry.version)}>
                {open === entry.version ? "Скрыть" : "Версия " + entry.version}
              </button>
            </article>
          ))}
          <Pager cursors={cursors} change={setCursors} next={value.next_cursor}>Сначала новые</Pager>
        </>
      )}
      {source && <EvidenceDialog id={source} close={() => setSource(undefined)} />}
    </section>
  );
}
