import Link from "next/link";
import { useCallback, useState, type ReactNode } from "react";
import { ApiError, contentUrl, json, projectPath, type Card, type Schema } from "@/lib/api";
import { fieldName, formatValue } from "@/lib/review";
import { MachiningResult } from "./machining";
import { unitLabel } from "@/lib/tools";
import { EvidenceDialog } from "./evidence-dialog";
import { PartPassport } from "./part-passport";
import { PlanEditor } from "./plan-editor";
import { AttachedTools, groupedTools, PlanTools, PlanToolsSummary } from "./plan-tools";
import { toolKinds, toolNames } from "./operation-tools";
import { message, useRequest } from "./requests";
import { Failure, Icon, numberOf, plural } from "./ui";
import "@/styles/process-plan.css";

type Plan = Schema["ProcessPlan"];
type Proposal = Schema["PlanProposal"];
type Operation = Schema["ProcessOperation"];
type Machine = Schema["MachineMatch"];
type Show = (id: string) => void;
type Edit = (id: string, machine?: Machine, tools?: boolean, calculate?: boolean) => void;
type Props = {
  card: Card; reload: () => void; review: (field?: string) => void; tools: () => void;
  handbook: (question: string, reference?: Schema["MethodReference"]) => void;
  save: (data: Schema["ProcessPlanEdit"]) => Promise<void>;
  tapPanel?: ReactNode;
};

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

function MachineRow({ row, show, choose }: { row: Machine; show: Show; choose?: () => void }) {
  const [label, tone] = states[row.status];
  return (
    <div className={"plan-machine " + row.status}>
      <div className="review-between">
        <strong>{row.machine}{row.model && !row.machine.includes(row.model) && " · " + row.model}</strong>
        <span className={"badge " + tone}>{label}</span>
      </div>
      {limits(row) && <b>{limits(row)}</b>}
      <p>{row.reason}</p>
      <div className="review-between">
        <button className="link" onClick={() => show(row.evidence_id)}><Icon name="crosshair1" />{position(row)}</button>
        {choose && row.status === "candidate" &&
          <button type="button" className="link" onClick={choose}>Назначить на операцию</button>}
      </div>
    </div>
  );
}

function Equipment({ item, show, edit }: { item: Operation; show: Show; edit?: Edit }) {
  const { machines } = item;
  const conflicts = machines.filter((row) => row.status === "conflict");
  const others = machines.filter((row) => row.status !== "conflict");
  const [filter, setFilter] = useState("");
  const [limit, setLimit] = useState(2);
  const matches = filter ? others.filter((row) => row.status === filter) : others;
  const machine = (row: Machine) => <MachineRow key={row.evidence_id} row={row} show={show}
    choose={edit && row.evidence_id !== item.machine?.evidence_id ? () => edit(item.id, row) : undefined} />;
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

const questions: Record<string, string> = {
  blank: "От чего зависит выбор заготовки?",
  route: "Как сравнивают варианты технологического маршрута?",
  machines: "Что нужно определить перед выбором станка?",
  allowance: "Какие данные нужны для расчёта припусков?",
  cutting: "Как определяют режимы резания?",
  timing: "Из чего складывается техническая норма времени?",
  records: "Как оформляют технологическую документацию?",
  tooling: "Какие исходные данные нужны для проектирования инструментальной наладки?",
};

function Step({ item, card, show, suggestion, edit, handbook, handbookId }: {
  handbookId?: string | null;
  handbook: Props["handbook"];
  item: Operation; card: Card; show: Show; suggestion?: Proposal["steps"][number]; edit?: Edit;
}) {
  const conflict = item.machines.some((m) => m.status === "conflict");
  const assigned = item.machine;
  return (
    <details className="plan-step">
      <summary>
        <span className="plan-number">{item.number}</span>
        <span className="plan-title"><strong>{item.title}</strong>
          <small>{item.surface}{suggestion && " · " + suggestion.method}
            {item.origin === "manual" ? " · Добавлено вручную" : item.origin === "edited" ? " · Изменено вручную" : ""}
            {item.calculation && " · Т₀ " + formatValue(item.calculation.time_min) + " мин"}
            {!!item.tools.length && " · Инструмент · " + plural(item.tools.length, "позиция", "позиции", "позиций")}
          </small>
        </span>
        {assigned ? <span className="badge succeeded plan-selected">{assigned.model || assigned.machine}</span> :
          conflict ? <span className="badge review">Расхождение</span> :
          !!item.machines.length && <span className="badge">{plural(item.machines.length, "запись", "записи", "записей")}</span>}
        <Icon name="chevron-down1" />
      </summary>
      <div className="plan-detail">
        {assigned && <div className="plan-assigned">
          <small>Назначено на операцию · Без бронирования</small>
          <strong>{assigned.machine} · {assigned.model}</strong>
          <p>{assigned.reason}</p>
          <button className="link" onClick={() => show(assigned.evidence_id)}>
            <Icon name="crosshair1" />{position(assigned)}
          </button>
        </div>}
        {edit && <div className="review-between">
          <button className="link" onClick={() => edit(item.id)}>
            <Icon name="pencil" />{assigned ? "Изменить операцию или станок" : "Изменить операцию"}
          </button>
          {!!toolKinds[item.kind].length && card.catalog_snapshot_id &&
            <button type="button" className="link" onClick={() => edit(item.id, undefined, true)}>
              <Icon name="review-wrench" />{item.tools.length ? "Изменить инструмент" : "Подобрать инструмент"}
            </button>}
        </div>}
        <AttachedTools step={item} show={show} />
        {(item.kind === "turning" || item.kind === "drilling") && (item.calculation || edit) &&
          <div className="plan-calculation">
            <div className="review-between">
              <strong>Режимы и основное время</strong>
              {edit && <button className="link" type="button" onClick={() => edit(item.id, undefined, false, true)}>
                {item.calculation ? "Изменить расчёт" : "Рассчитать режимы"}
              </button>}
            </div>
            {item.calculation ? <MachiningResult result={item.calculation} handbookId={handbookId} /> :
              <small>{item.kind === "turning" ? "Продольное точение" : "Непрерывное сверление"} ·
                {" "}Укажите размеры, подачу, скорость и их источники.</small>}
          </div>}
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
        {!!item.references.length && <section className="method-links">
          <h3><Icon name="book-open" />Методика операции</h3>
          <small>Учебное пособие · Перед применением сверьте рекомендации с условиями предприятия.</small>
          {item.references.map((ref) => (
            <div className="method-topic" key={ref.evidence_id}>
              <strong>{ref.title}</strong>
              <p>{ref.reason}</p>
              <div className="history-links">
                <button className="link" type="button" onClick={() => show(ref.evidence_id)}>
                  <Icon name="crosshair1" />Скан · Страница {ref.page}
                </button>
                <button className="link" type="button" onClick={() => handbook(questions[ref.topic] ?? ref.title, ref)}>
                  <Icon name="search" />Спросить по разделу
                </button>
              </div>
            </div>
          ))}
        </section>}
        {!!item.machines.length && <Equipment item={item} show={show} edit={edit} />}
      </div>
    </details>
  );
}

function Stock({ plan, show, tools }: { plan: Plan; show: Show; tools: () => void }) {
  const selected = plan.selected_tool;
  return (
    <section className="panel plan-stock">
      <div className="review-between">
        <h2>Метчики по выноске</h2>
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
      <button className="review-outline" onClick={tools}><Icon name="review-wrench" />Инструмент по операциям</button>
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
  const grouped = groupedTools(plan);
  return (
    <article className="plan-print">
      <h2>ТехКонтроль · Предварительный маршрут · Черновик</h2>
      <strong>{context}</strong>
      <p>Редакция {card.revision} · Версия паспорта {plan.version} · Версия исходных данных {plan.input_version} · {plan.profile}</p>
      <p><a href={contentUrl(plan.drawing_version_id)}>Чертёж {plan.drawing_version_id}</a></p>
      <strong>Только для сверки. Допуск в производство отсутствует. Т₀ относится к рабочим ходам одной операции. Тшт и Тпз не рассчитаны.</strong>
      <p>{plan.edited ? "Маршрут технолога." : "Предварительный маршрут по правилам."}{" "}
        {proposal?.status === "generated" ? "Подсказки локальной модели · " + proposal.model + " · " + proposal.prompt_version :
          "Без подсказок модели."}</p>
      {proposal?.blank && <p><b>{proposal.blank.title}.</b> {proposal.blank.reason}</p>}
      {plan.length_basis === "proposed" && <p>Оборудование сопоставлено с неподтверждённой длиной из чертежа.</p>}
      {card.fields.some((f) => !f.confirmed) && <p>Часть полей паспорта требует проверки инженером.</p>}
      {plan.warnings.map((text) => <p key={text}>{text}</p>)}
      {plan.operations.map((step) => (
        <section key={step.number}>
          <h3>{step.number} · {step.title} · {step.surface}{step.origin === "edited" && " · Правка технолога"}</h3>
          {step.machine && <p><b>Назначено · {step.machine.machine} · {step.machine.model}</b></p>}
          {step.tools.map((tool) => <p key={tool.row_id}>
            <b>{toolNames[tool.kind]} · Строка {tool.row_number} · {tool.quantity} {unitLabel(tool.unit)}</b> · {tool.raw_name}
            {tool.drawing_evidence_id && <> · <a href={projectPath + "/evidence/" + encodeURIComponent(tool.drawing_evidence_id) + "/image"}>Выноска</a></>}
          </p>)}
          <p>{step.description} {step.reason}</p>
          {proposal?.steps.filter((s) => s.number === step.number).map((s) =>
            <p key={s.number}><b>Qwen · {s.method}.</b> {s.rationale}</p>)}
          {!!step.evidence_ids.length && <p>Чертёж　{step.evidence_ids.map((id, i) => (
            <a key={id} href={projectPath + "/evidence/" + encodeURIComponent(id) + "/image"}>{sourceName(card, id, i)}</a>
          ))}</p>}
          {!!step.needs.length && <p>{step.needs.join(" ")}</p>}
          {step.calculation && <MachiningResult result={step.calculation} handbookId={plan.calculation_handbook_id} compact />}
          {!!step.references.length && <p>Пособие · {step.references.map((ref) => (
            <a key={ref.evidence_id} href={projectPath + "/evidence/" + encodeURIComponent(ref.evidence_id) + "/image"}>
              {ref.section ? "§ " + ref.section : ref.title} · с. {ref.page}
            </a>
          ))}</p>}
        </section>
      ))}
      {(!!withEquipment.length || !!tools.length || !!grouped.length || selected) && <div className="plan-appendix">
        <h2>ТехКонтроль · Оборудование и инструмент · Черновик</h2>
        <strong>{context} · Версия паспорта {plan.version}</strong>
        {source && <p><a href={contentUrl(source.id)}>Ведомость {source.filename} · Ред. {source.revision} · {source.id}</a></p>}
        <p>Назначений — {plan.operations.filter((s) => s.machine).length}. Без бронирования. Проверьте паспорта, оснастку и загрузку участка.</p>
        {!!grouped.length && <section>
          <h3>Инструмент на весь маршрут · Склад на {plan.as_of?.split("-").reverse().join(".")} · {plan.catalog_snapshot_id}</h3>
          {grouped.map(({ tool, total, numbers }) => <p key={tool.row_id}>
            <b>Строка {tool.row_number} · {tool.raw_name}</b><br />
            Оп. {numbers.join(", ")} · Нужно {total} {unitLabel(tool.unit)} · В наличии {tool.available} {unitLabel(tool.unit)}
          </p>)}
        </section>}
        {withEquipment.map((step) => (
          <section key={step.number}>
            <h3>{step.number} · {step.title}</h3>
            <PrintEquipment item={step} />
          </section>
        ))}
      </div>}
      {(!!tools.length || selected) && <section>
        <h3>Сверка метчиков по выноске · Отдельно от назначений на маршрут</h3>
        {!!plan.tool_previews.length && <p>Предварительные совпадения. Выноска резьбы не подтверждена.</p>}
        {selected ? <p>Выбор в паспорте · {selected.raw_name} · Заявка {selected.selection.quantity} {unitLabel(selected.selection.unit)}</p> :
          <p>Отдельная заявка на метчики не подтверждена. Ниже показаны варианты для сверки.</p>}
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

function PrintEquipment({ item }: { item: Operation }) {
  const { machines, machine } = item;
  const conflicts = machines.filter((m) => m.status === "conflict");
  const regular = machines.filter((m) => m.status !== "conflict" && m.evidence_id !== machine?.evidence_id);
  return <>
    {machine && <p>
      <a href={projectPath + "/evidence/" + encodeURIComponent(machine.evidence_id) + "/image"}>{position(machine)}</a>
      <b>Назначено · {machine.machine} · {machine.model}{limits(machine) && " · " + limits(machine)}</b>
      <br />{machine.reason}
    </p>}
    <p>Всего записей — {machines.length}. С расхождениями — {conflicts.length}.
      {regular.length > 5 && " Ниже первые 5 из " + regular.length + " остальных записей без расхождений."}</p>
    {[...conflicts, ...regular.slice(0, 5)].map((row) => <p key={row.evidence_id}>
      <a href={projectPath + "/evidence/" + encodeURIComponent(row.evidence_id) + "/image"}>{position(row)}</a>
      <b>{row.model || row.machine} · {states[row.status][0]}{limits(row) && " · " + limits(row)}</b>
      <br />{row.reason}
    </p>)}
  </>;
}

export function ProcessPlan({ card, reload, review, tools, save, tapPanel, handbook }: Props) {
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
  return <ReadyPlan card={card} plan={plan} select={select} retry={retry} reload={reload} review={review} tools={tools} save={save} tapPanel={tapPanel} handbook={handbook} />;
}

function ReadyPlan({ card, plan, select, retry, reload, review, tools, save, tapPanel, handbook }: Props & {
  plan: Plan; select: (value: string) => void; retry: () => void;
}) {
  const [source, show] = useState<string>();
  const [editor, setEditor] = useState<{ start?: { id: string; machine?: Machine; tools?: boolean; calculate?: boolean } }>();
  const [resetting, setResetting] = useState(false);
  const [resetError, setResetError] = useState("");
  const editable = card.stage === "review" && card.available_actions.includes("edit");
  const modelSteps = !tapPanel && plan.operations.some((step) => step.origin === "automatic");
  const edit: Edit | undefined = editable && !resetting ?
    (id, machine, tools, calculate) => setEditor({ start: { id, machine, tools, calculate } }) : undefined;
  const calculable = plan.operations.filter((op) => op.kind === "turning" || op.kind === "drilling");

  async function reset() {
    if (resetting || !window.confirm("Восстановить автоматические операции, снять назначения и расчёты? Сохранённая версия останется в истории.")) return;
    setResetting(true);
    setResetError("");
    try {
      await save({ equipment_version_id: null, operations: null });
    } catch (reason) {
      setResetError(message(reason));
    } finally {
      setResetting(false);
    }
  }
  const equipment = plan.equipment_sources.find((s) => s.id === plan.equipment_version_id);
  const advise = useCallback(async (signal: AbortSignal) => {
    if (!modelSteps || equipment?.ready === false) return null;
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
  }, [card.id, plan, equipment, modelSteps]);
  const advice = useRequest(advise);
  if (advice.value === "stale" && !editor) return (
    <section className="panel notice" role="alert">Данные или права доступа изменились. Обновите паспорт.
      <button className="link" onClick={() => { retry(); reload(); }}>Обновить паспорт</button>
    </section>
  );
  const proposal = advice.value === "stale" ? undefined : advice.value ?? undefined;
  const generating = advice.value === undefined && !advice.error;
  const dialogs = <>
    {editor && <PlanEditor plan={plan} start={editor.start} save={save} cancel={() => setEditor(undefined)} show={show}
      changedRegister={!!card.plan_edit && card.plan_edit.equipment_version_id !== plan.equipment_version_id} />}
    {source && <EvidenceDialog id={source} close={() => show(undefined)} />}
  </>;
  if (tapPanel) return <>
    <PlanTools plan={plan} show={show} review={review} tapPanel={tapPanel}
      choose={edit && ((step) => step ? edit(step.id, undefined, true) : setEditor({}))} />
    {dialogs}
  </>;
  return (
    <div className="review-grid process-plan">
      <PartPassport card={card} plan={plan} review={review} />
      <section className="panel plan-sequence">
        <div className="review-between">
          <h2>Предварительный маршрут</h2>
          {editable && <button className="button" type="button" disabled={resetting} onClick={() => setEditor({})}>
            <Icon name="review-wrench" />Редактировать маршрут
          </button>}
        </div>
        <div className="review-between plan-revision">
          <small role="status">{plan.edited ? "Маршрут технолога" : "Автоматический маршрут"} · Версия {plan.version} ·
            {" Назначений " + plan.operations.filter((op) => op.machine).length}</small>
          {editable && plan.edited && <button className="link" disabled={resetting} type="button" onClick={reset}>
            Восстановить автоматический
          </button>}
        </div>
        {resetError && <p role="alert">{resetError} <button type="button" className="link" onClick={reload}>Обновить паспорт</button></p>}
        {plan.length_basis === "proposed" && <p className="plan-basis">
          Для предварительного отбора использована длина из PDF. <button className="link" onClick={() => review("length")}>Сверить размер</button>
        </p>}
        {plan.operations.map((item) => <Step key={item.id} item={item} card={card} show={show} edit={edit} handbook={handbook}
          handbookId={plan.calculation_handbook_id}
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
          {plan.edited && <p className="plan-status">Ручные правки сохранены. Назначение станка не резервирует его в графике участка.</p>}
          {modelSteps && <div className="plan-status" role="status">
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
          <small>Технолог проверяет порядок операций, режимы и пригодность ресурсов. Тшт и Тпз не рассчитаны.</small>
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
        {(calculable.length > 0 || plan.operations.some((step) => step.references.length > 0)) &&
          <section className="panel plan-method">
            <h2>Расчёты по операциям</h2>
            {!!calculable.length && <div className="operation-times">{calculable.map((op) =>
              <div key={op.id}>
                <span>{op.number} · {op.title}</span>
                {edit ? <button className="link" type="button" onClick={() => edit(op.id, undefined, false, true)}>
                  {op.calculation ? "Т₀ " + formatValue(op.calculation.time_min) + " мин" : "Рассчитать"}
                </button> : <strong>{op.calculation ? formatValue(op.calculation.time_min) + " мин" : "Нет расчёта"}</strong>}
              </div>)}</div>}
            {plan.operations.some((step) => step.references.length > 0) && <>
            <p>Задать вопрос по методике</p>
            <div className="history-links">
              <button className="link" onClick={() => handbook(questions.allowance)}>Припуски</button>
              <button className="link" onClick={() => handbook(questions.cutting)}>Режимы резания</button>
              <button className="link" onClick={() => handbook(questions.timing)}>Норма времени</button>
            </div>
            </>}
            <small>Основное время учитывает только рабочие ходы. Для нормирования нужны проверенные условия операции и нормы предприятия.</small>
          </section>}
        {plan.operations.some((step) => step.tools.length > 0) && <PlanToolsSummary plan={plan} show={show} />}
        {card.stage === "review" && (plan.operations.some((step) => step.kind === "threading") ||
          !!plan.tool_matches.length || plan.selected_tool) && <Stock plan={plan} show={show} tools={tools} />}
      </aside>
      <PrintPlan plan={plan} card={card} proposal={proposal} />
      {dialogs}
    </div>
  );
}
