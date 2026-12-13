import Link from "next/link";
import { useCallback, useState } from "react";
import { ApiError, contentUrl, json, projectPath, type Card, type Schema } from "@/lib/api";
import { fieldName, formatValue } from "@/lib/review";
import { unitLabel } from "@/lib/tools";
import { EvidenceDialog } from "./evidence-dialog";
import { PartPassport } from "./part-passport";
import { useRequest } from "./requests";
import { Failure, Icon, numberOf, plural } from "./ui";
import "@/styles/process-plan.css";

type Plan = Schema["ProcessPlan"];
type Proposal = Schema["PlanProposal"];
type Operation = Schema["ProcessOperation"];
type Machine = Schema["MachineMatch"];
type Show = (id: string) => void;
type Props = { card: Card; reload: () => void; review: (field?: string) => void; tools: () => void };

const states = {
  candidate: ["Кандидат", "processing"], conflict: ["Расхождение", "review"],
  exceeds: ["Превышение", "failed"], unknown: ["Уточнить", ""],
};

function position(row: Machine) {
  return ["Лист " + row.page, row.table && "табл. " + row.table, row.row_number && "строка " + row.row_number]
    .filter(Boolean).join(" · ");
}

function limits(row: Machine) {
  return [row.max_length_mm && "Длина до " + formatValue(row.max_length_mm, "mm"),
    row.diameter_mm && "Ø до " + formatValue(row.diameter_mm, "mm")].filter(Boolean).join(" · ");
}

function MachineRow({ row, show }: { row: Machine; show: Show }) {
  const [label, tone] = states[row.status];
  return (
    <div className={"plan-machine " + row.status}>
      <div className="review-between">
        <strong>{row.machine}{row.model && !row.machine.includes(row.model) && " · " + row.model}</strong>
        <span className={"badge " + tone}>{label}</span>
      </div>
      {limits(row) && <b>{limits(row)}</b>}
      <p>{row.reason}</p>
      <button className="link" onClick={() => show(row.evidence_id)}><Icon name="crosshair1" />{position(row)}</button>
    </div>
  );
}

function Equipment({ machines, show }: { machines: Machine[]; show: Show }) {
  const conflicts = machines.filter((row) => row.status === "conflict");
  const others = machines.filter((row) => row.status !== "conflict");
  const [filter, setFilter] = useState("");
  const [limit, setLimit] = useState(2);
  const matches = filter ? others.filter((row) => row.status === filter) : others;
  const machine = (row: Machine) => <MachineRow key={row.evidence_id} row={row} show={show} />;
  return (
    <div className="plan-equipment">
      <h3>По ведомости оборудования</h3>
      {!!conflicts.length && <div className="plan-conflicts">{conflicts.map(machine)}</div>}
      {others.length > 2 && <div className="review-between plan-machine-filter">
        <small>{conflicts.length ? "Записи без расхождений" : "Результаты отбора"}</small>
        <select aria-label="Статус оборудования" value={filter}
          onChange={(e) => { setFilter(e.target.value); setLimit(2); }}>
          <option value="">Все записи · {others.length}</option>
          {(["candidate", "unknown", "exceeds"] as const).map((id) => {
            const count = others.filter((m) => m.status === id).length;
            return count > 0 && <option key={id} value={id}>{states[id][0]} · {count}</option>;
          })}
        </select>
      </div>}
      {matches.slice(0, limit).map(machine)}
      {matches.length > 2 && <div className="review-between plan-show">
        {limit < matches.length && <button className="link" onClick={() => setLimit(limit + 8)}>
          Показать ещё · {Math.min(8, matches.length - limit)}
        </button>}
        {limit > 2 && <button className="link" onClick={() => setLimit(2)}>Свернуть список</button>}
        <small>Показано {Math.min(matches.length, limit)} из {matches.length}</small>
      </div>}
    </div>
  );
}

function sourceName(card: Card, id: string, index: number) {
  const field = card.fields.find((item) => {
    const value = item.confirmed ? item.accepted : item.proposed;
    return value?.evidence_ids.includes(id);
  });
  if (!field) return "Фрагмент " + (index + 1);
  const refs = (field.confirmed ? field.accepted : field.proposed)?.evidence_ids ?? [];
  return fieldName(field.field) + (refs.length > 1 ? " · " + (refs.indexOf(id) + 1) : "");
}

function Step({ item, card, show, suggestion }: {
  item: Operation; card: Card; show: Show; suggestion?: Proposal["steps"][number];
}) {
  const conflict = item.machines.some((m) => m.status === "conflict");
  return (
    <details className="plan-step">
      <summary>
        <span className="plan-number">{item.number}</span>
        <span className="plan-title"><strong>{item.title}</strong>
          <small>{item.surface}{suggestion && " · " + suggestion.method}</small>
        </span>
        {conflict ? <span className="badge review">Расхождение</span> :
          !!item.machines.length && <span className="badge">{plural(item.machines.length, "запись", "записи", "записей")}</span>}
        <Icon name="chevron-down1" />
      </summary>
      <div className="plan-detail">
        <div>
          <p>{item.description}</p>
          <p>{item.reason}</p>
          {!!item.evidence_ids.length && <div className="history-links">
            {item.evidence_ids.map((id, i) => <button key={id} className="link" onClick={() => show(id)}>
              <Icon name="crosshair1" />{sourceName(card, id, i)}
            </button>)}
          </div>}
        </div>
        {suggestion && <div className="plan-suggestion">
          <small>Предложение Qwen</small><strong>{suggestion.method}</strong>
          <p>{suggestion.rationale}</p>
        </div>}
        {!!item.needs.length && <div className="plan-check">
          <strong>Перед выбором технологии</strong>
          <ul>{item.needs.map((text) => <li key={text}>{text}</li>)}</ul>
        </div>}
        {!!item.machines.length && <Equipment machines={item.machines} show={show} />}
      </div>
    </details>
  );
}

function Stock({ plan, show, tools }: { plan: Plan; show: Show; tools: () => void }) {
  const selected = plan.selected_tool;
  return (
    <section className="panel plan-stock">
      <div className="review-between">
        <h2>Инструмент</h2>
        {plan.as_of && <small>Склад на {plan.as_of.split("-").reverse().join(".")}</small>}
      </div>
      {selected && <div>
        <strong>Выбор в паспорте</strong>
        <p>{selected.raw_name} · {selected.selection.quantity} {unitLabel(selected.selection.unit)}</p>
      </div>}
      {!!plan.tool_previews.length && <p>Совпадения по распознанной резьбе. Для выбора позиции подтвердите выноску на чертеже.</p>}
      {[...plan.tool_matches, ...plan.tool_previews].map((row) => (
        <div key={row.row_id} className="plan-stock-row">
          <strong>{row.raw_name}</strong>
          <p>Остаток {row.available} {unitLabel(row.unit)} · {row.quantity_check === "not_checked" ?
            "количество не проверено" : row.quantity_check === "sufficient" ?
              "хватает по заявке" : "не хватает " + row.shortage + " " + unitLabel(row.unit)}</p>
          {row.notes?.length ? <p>{row.notes.join(" ")}</p> : null}
          <button className="link" onClick={() => show(row.evidence_id)}>
            <Icon name="crosshair1" />Строка {row.row_number}
          </button>
        </div>
      ))}
      <button className="review-outline" onClick={tools}><Icon name="review-wrench" />К подбору инструмента</button>
    </section>
  );
}

/** Print the entire sequence regardless of which steps the engineer expanded. */
function PrintPlan({ plan, card, proposal }: { plan: Plan; card: Card; proposal?: Proposal }) {
  const source = plan.equipment_sources.find((s) => s.id === plan.equipment_version_id);
  const selected = plan.selected_tool;
  const withEquipment = plan.operations.filter((step) => step.machines.length);
  const context = [numberOf(card.series_id), card.name, "Исп. " + card.execution, "Рис. " + card.figure,
    plan.batch_size ? "Партия " + plan.batch_size + " шт." : "Партия не задана"].join(" · ");
  const tools = [...plan.tool_matches, ...plan.tool_previews];
  return (
    <article className="plan-print">
      <h2>ТехКонтроль · Предварительный маршрут · Черновик</h2>
      <strong>{context}</strong>
      <p>Редакция {card.revision} · Версия паспорта {plan.version} · Версия исходных данных {plan.input_version} · {plan.profile}</p>
      <p><a href={contentUrl(plan.drawing_version_id)}>Чертёж {plan.drawing_version_id}</a></p>
      <strong>Только для сверки. Допуск в производство отсутствует. Режимы и нормы времени не рассчитаны.</strong>
      <p>{proposal?.status === "generated" ? "Предложения локальной модели · " + proposal.model + " · " + proposal.prompt_version :
        "Предварительный маршрут по правилам без предложений модели."}</p>
      {proposal?.blank && <p><b>{proposal.blank.title}.</b> {proposal.blank.reason}</p>}
      {plan.length_basis === "proposed" && <p>Оборудование сопоставлено с неподтверждённой длиной из чертежа.</p>}
      {card.fields.some((f) => !f.confirmed) && <p>Часть полей паспорта требует проверки инженером.</p>}
      {plan.warnings.map((text) => <p key={text}>{text}</p>)}
      {plan.operations.map((step) => (
        <section key={step.number}>
          <h3>{step.number} · {step.title} · {step.surface}</h3>
          <p>{step.description} {step.reason}</p>
          {proposal?.steps.filter((s) => s.number === step.number).map((s) =>
            <p key={s.number}><b>Qwen · {s.method}.</b> {s.rationale}</p>)}
          {!!step.evidence_ids.length && <p>Чертёж　{step.evidence_ids.map((id, i) => (
            <a key={id} href={projectPath + "/evidence/" + encodeURIComponent(id) + "/image"}>{sourceName(card, id, i)}</a>
          ))}</p>}
          {!!step.needs.length && <p>{step.needs.join(" ")}</p>}
        </section>
      ))}
      {(!!withEquipment.length || !!tools.length || selected) && <div className="plan-appendix">
        <h2>ТехКонтроль · Оборудование и инструмент · Черновик</h2>
        <strong>{context} · Версия паспорта {plan.version}</strong>
        {source && <p><a href={contentUrl(source.id)}>Ведомость {source.filename} · Ред. {source.revision} · {source.id}</a></p>}
        <p>Оборудование не назначено. Проверьте паспорта, оснастку и загрузку участка.</p>
        {withEquipment.map((step) => (
          <section key={step.number}>
            <h3>{step.number} · {step.title}</h3>
            <PrintEquipment machines={step.machines} />
          </section>
        ))}
      </div>}
      {(!!tools.length || selected) && <section>
        <h3>Склад · {plan.as_of?.split("-").reverse().join(".")} · Снимок {plan.catalog_snapshot_id} · Без резервирования</h3>
        {!!plan.tool_previews.length && <p>Предварительные совпадения. Выноска резьбы не подтверждена.</p>}
        {selected ? <p>Выбор в паспорте · {selected.raw_name} · Заявка {selected.selection.quantity} {unitLabel(selected.selection.unit)}</p> :
          <p>Позиция не выбрана. Проверьте применимость и количество.</p>}
        {tools.map((row) => <p key={row.row_id}>
          <b>Строка {row.row_number} · {row.raw_name} · Остаток {row.available} {unitLabel(row.unit)}</b>
          {row.quantity_check === "shortage" && " · Не хватает " + row.shortage + " " + unitLabel(row.unit)}
          {row.row_id === selected?.selection.row_id && " · Выбрано"}
          <br />{row.notes?.join(" ")}
        </p>)}
      </section>}
    </article>
  );
}

function PrintEquipment({ machines }: { machines: Machine[] }) {
  const conflicts = machines.filter((m) => m.status === "conflict");
  const regular = machines.filter((m) => m.status !== "conflict");
  return <>
    <p>Всего записей — {machines.length}. С расхождениями — {conflicts.length}.
      {regular.length > 5 && " Показаны первые 5 из " + regular.length + " записей без расхождений."}</p>
    {[...conflicts, ...regular.slice(0, 5)].map((row) => <p key={row.evidence_id}>
      <a href={projectPath + "/evidence/" + encodeURIComponent(row.evidence_id) + "/image"}>{position(row)}</a>
      <b>{row.model || row.machine} · {states[row.status][0]}{limits(row) && " · " + limits(row)}</b>
      <br />{row.reason}
    </p>)}
  </>;
}

export function ProcessPlan({ card, reload, review, tools }: Props) {
  const [version, select] = useState("");
  const load = useCallback((signal: AbortSignal) => json<Plan>(projectPath + "/cards/" + encodeURIComponent(card.id) +
    "/process-plan" + (version ? "?equipment_version_id=" + encodeURIComponent(version) : ""), { signal }), [card.id, version]);
  const { value: plan, error, retry } = useRequest(load);
  if (error) return <section className="panel notice"><Failure error={error} retry={retry} />
    {version && <button className="link" onClick={() => select("")}>К списку ведомостей</button>}</section>;
  if (!plan) return <p className="panel notice" role="status">Собираем предварительный маршрут…</p>;
  if (card.id !== plan.card_id || card.version !== plan.version || card.input_version !== plan.input_version ||
      card.drawing_version_id !== plan.drawing_version_id || card.figure !== plan.figure || card.execution !== plan.execution) {
    return <section className="panel notice" role="alert">Данные изменились. Обновите маршрут.
      <button className="link" onClick={reload}>Обновить паспорт</button>
    </section>;
  }
  return <ReadyPlan card={card} plan={plan} select={select} retry={retry} reload={reload} review={review} tools={tools} />;
}

function ReadyPlan({ card, plan, select, retry, reload, review, tools }: Props & {
  plan: Plan; select: (value: string) => void; retry: () => void;
}) {
  const [source, show] = useState<string>();
  const equipment = plan.equipment_sources.find((s) => s.id === plan.equipment_version_id);
  const advise = useCallback(async (signal: AbortSignal) => {
    if (!plan.operations.length || equipment?.ready === false) return null;
    const body: Schema["PlanProposalRequest"] = { version: plan.version, equipment_version_id: plan.equipment_version_id };
    try {
      const suggestion = await json<Proposal>(projectPath + "/cards/" + encodeURIComponent(card.id) +
        "/process-plan/proposal", {
        method: "POST", headers: { "Content-Type": "application/json" }, signal, body: JSON.stringify(body),
      });
      if (suggestion.card_id !== card.id || suggestion.version !== plan.version ||
          suggestion.input_version !== plan.input_version || suggestion.equipment_version_id !== plan.equipment_version_id) {
        return "stale";
      }
      return suggestion;
    } catch (reason) {
      if (reason instanceof ApiError && [401, 403, 404, 409].includes(reason.status)) return "stale";
      throw reason;
    }
  }, [card.id, plan, equipment]);
  const advice = useRequest(advise);
  if (advice.value === "stale") return (
    <section className="panel notice" role="alert">Данные или права доступа изменились. Обновите паспорт.
      <button className="link" onClick={() => { retry(); reload(); }}>Обновить паспорт</button>
    </section>
  );
  const proposal = advice.value ?? undefined;
  const generating = advice.value === undefined && !advice.error;
  return (
    <div className="review-grid process-plan">
      <PartPassport card={card} plan={plan} review={review} />
      <section className="panel plan-sequence">
        <div className="review-between">
          <h2>Предварительный маршрут</h2>
          <span className="badge review">Черновик</span>
        </div>
        <p>Откройте операцию, чтобы увидеть основания, ограничения и оборудование.</p>
        {plan.length_basis === "proposed" && <p className="plan-basis">
          Для предварительного отбора использована длина из PDF. <button className="link" onClick={() => review("length")}>Сверить размер</button>
        </p>}
        {plan.operations.map((item) => <Step key={item.number} item={item} card={card} show={show}
          suggestion={proposal?.steps.find((s) => s.number === item.number)} />)}
        {!plan.operations.length && <div className="notice">
          <strong>Пока недостаточно данных для маршрута</strong>
          <button className="link" onClick={() => review()}>Открыть чертёж и сверку</button>
        </div>}
      </section>
      <aside className="plan-side">
        <section className="panel">
          <div className="review-between">
            <h2>Заготовка и ресурсы</h2>
            <button type="button" className="link" onClick={retry}><Icon name="refresh-cw" />Обновить</button>
          </div>
          {!!plan.operations.length && <div className="plan-status" role="status">
            {advice.error ? <Failure error={advice.error} retry={advice.retry} /> :
              equipment?.ready === false ? <p>После индексации ведомости обновите маршрут для выбора вариантов.</p> :
              !proposal ? <p>Локальная Qwen сравнивает варианты заготовки и операций…</p> :
                proposal.status === "generated" ? <p>Локальная Qwen предложила варианты для проверки технологом.</p> :
                  proposal.status === "fallback" ? <>
                    <p>Ответ модели недоступен. Маршрут составлен по правилам.</p>
                    <button className="link" onClick={advice.retry}>Повторить запрос</button>
                  </> : <p>Для предложения заготовки не хватает исходных данных.</p>}
          </div>}
          {proposal?.blank && <div className="plan-suggestion">
            <small>{proposal.status === "generated" ? "Предложение Qwen" : "По правилам"}</small>
            <strong>{proposal.blank.title}</strong><p>{proposal.blank.reason}</p>
            <div className="history-links">
              {proposal.blank.evidence_ids.map((id, i) => <button key={id} className="link" onClick={() => show(id)}>
                <Icon name="crosshair1" />{sourceName(card, id, i)}
              </button>)}
            </div>
          </div>}
          {plan.equipment_sources.length > 1 ? <label>Ведомость оборудования
            <select value={plan.equipment_version_id ?? ""} onChange={(e) => select(e.target.value)}>
              <option value="">Выберите ведомость</option>
              {plan.equipment_sources.map((s) => <option value={s.id} key={s.id}>
                {s.filename} · Ред. {s.revision}{!s.ready && " · Индексация не завершена"}
              </option>)}
            </select>
          </label> : equipment && <a className="link" href={contentUrl(equipment.id)}>
            <Icon name="file-text1" />{equipment.filename} · Ред. {equipment.revision}
          </a>}
          {equipment && plan.operations.some((step) => step.machines.some((m) => m.status === "conflict")) &&
            <Link className="link" target="_blank" rel="noopener noreferrer"
              href={"/sources/equipment/" + encodeURIComponent(equipment.id)}>
              <Icon name="triangle-alert" />Сверить строки ведомости
            </Link>}
          {!!plan.warnings.length && <div className="plan-check">
            <strong>Требует внимания</strong>
            <ul>{plan.warnings.map((text) => <li key={text}>{text}</li>)}</ul>
          </div>}
          <small>Технолог проверяет порядок операций и пригодность ресурсов. Режимы и нормы времени не рассчитаны.</small>
          <details className="plan-metadata">
            <summary>Версии и источники</summary>
            <small>Паспорт {plan.version} · Данные {plan.input_version} · {plan.profile}</small>
            {proposal?.model && <small>{proposal.model} · {proposal.prompt_version}</small>}
          </details>
          <div className="review-between">
            <button className="link" onClick={() => review()}>Проверить данные</button>
            <button className="button" disabled={!plan.operations.length || generating} onClick={() => window.print()}>Печать черновика</button>
          </div>
        </section>
        {card.stage === "review" && (plan.operations.some((step) => step.kind === "threading") ||
          !!plan.tool_matches.length || plan.selected_tool) && <Stock plan={plan} show={show} tools={tools} />}
      </aside>
      <PrintPlan plan={plan} card={card} proposal={proposal} />
      {source && <EvidenceDialog id={source} close={() => show(undefined)} />}
    </div>
  );
}
