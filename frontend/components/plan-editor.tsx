import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, json, projectPath, type Schema } from "@/lib/api";
import { formatValue } from "@/lib/review";
import { MachiningEditor } from "./machining";
import { OperationTools, toolIssue, toolTotals } from "./operation-tools";
import type { ThreadGroups } from "./thread-groups";
import { message, useRequest } from "./requests";
import { Failure, Icon, plural } from "./ui";
import "@/styles/plan-editor.css";

type Plan = Schema["ProcessPlan"];
type Machine = Schema["MachineMatch"];
type Kind = Schema["OperationKind"];
type Draft = Omit<Schema["OperationEdit"], "machine_evidence_id" | "machine_resolution" | "tools" | "calculation"> & {
  machine: Machine | null;
  suggestedMachine?: boolean;
  tools: Schema["OperationTool"][];
  result?: Schema["MachiningCalculation"] | null;
  previous?: Schema["MachiningCalculation"];
  setupRevision?: number;
  pending?: boolean;
};
type Props = {
  plan: Plan;
  threadGroups?: ThreadGroups;
  start?: { id: string; machine?: Machine; tools?: boolean; calculate?: boolean };
  changedRegister: boolean;
  save: (data: Schema["ProcessPlanEdit"]) => Promise<void>;
  cancel: () => void;
  show: (id: string) => void;
};

const kinds: Record<Kind, string> = {
  preparation: "Подготовка заготовки", casting: "Литьё", turning: "Точение", milling: "Фрезерование", drilling: "Сверление",
  threading: "Обработка резьбы", finishing: "Отделка и упрочнение", inspection: "Контроль",
};
const statuses = {
  candidate: "Кандидаты", conflict: "Расхождения", exceeds: "Превышение предела", unknown: "Проверить по паспорту станка",
};
const numberOfStep = (index: number) => String((index + 1) * 5).padStart(3, "0");

/** Only the server can qualify a disputed equipment row for operator review. */
export function canReviewMachine(row: Machine) {
  return row.status === "conflict" && !!row.model?.trim() &&
    (row.eligibility === "candidate" || row.eligibility === "unknown");
}

function ordinaryCandidate(row: Machine) {
  return row.status === "candidate" && (!row.eligibility || row.eligibility === "candidate");
}

function needsResolution(machine: Machine | null) {
  return machine && !ordinaryCandidate(machine) &&
    (!canReviewMachine(machine) || !machine.resolution?.trim() || machine.resolution.trim().length > 500);
}

function recommendedMachine(plan: Plan, step: Draft) {
  if (step.machine || step.pending || step.result || step.previous || plan.finalization) return;
  const base = plan.operations.find((op) => op.id === step.id);
  if (!base || base.kind !== step.kind || base.machine || base.calculation || base.timing ||
    base.transition_time_min != null || step.title !== base.title || step.surface !== base.surface ||
    step.description !== base.description) return;
  const transitions = base.transition_basis?.transitions ??
    plan.engineering?.inputs.operations.find((op) => op.id === step.id)?.transitions;
  if (transitions?.some((t) => t.machine_evidence_id || t.mode || t.estimate || t.allowance || t.manual_min)) return;
  const picks = base.machines.filter((m) => ordinaryCandidate(m) && m.recommended && m.model);
  return picks.length === 1 ? picks[0] : undefined;
}

function original(plan: Plan): Draft[] {
  return plan.operations.map(({ id, kind, title, surface, description, machine, tools, calculation }) =>
    ({ id, kind, title, surface, description, machine, tools: tools ?? [], result: calculation }));
}

function revise(step: Draft, change: Partial<Draft>): Draft {
  const updated = { ...step, ...change };
  if ("machine" in change || change.result) updated.suggestedMachine = false;
  if ("result" in change || "pending" in change) return updated;
  if (step.kind !== updated.kind) return { ...updated, result: null, previous: undefined };
  if (step.result && (step.machine?.evidence_id !== updated.machine?.evidence_id || step.tools !== updated.tools ||
      step.title !== updated.title || step.description !== updated.description || step.surface !== updated.surface)) {
    return { ...updated, previous: step.result, result: null, setupRevision: (step.setupRevision ?? 0) + 1 };
  }
  return updated;
}

function payload(steps: Draft[]): Schema["OperationEdit"][] {
  return steps.map(({ id, kind, title, surface, description, machine, tools, result }) => ({
    id, kind, title: title.trim(), surface: surface.trim(), description: description.trim(),
    machine_evidence_id: machine?.evidence_id ?? null,
    ...(machine?.status === "conflict" ? { machine_resolution: machine.resolution?.trim() || null } : {}),
    calculation: result?.inputs ?? null,
    tools: tools.map(({ catalog_snapshot_id, row_id, kind, unit, quantity, diameter_mm, drawing_evidence_id }) => ({
      catalog_snapshot_id, row_id, kind, unit, quantity, diameter_mm,
      ...(kind === "tap" && drawing_evidence_id ? { drawing_evidence_id } : {}),
    })),
  }));
}

function source(row: Machine) {
  return ["Лист " + row.page, row.table && "табл. " + row.table, row.row_number && "строка " + row.row_number]
    .filter(Boolean).join(" · ");
}

function machineName(row: Machine) {
  return row.model && !row.machine.includes(row.model) ? row.machine + " · " + row.model : row.machine;
}

function machineLimits(row: Machine) {
  return [row.max_length_mm && "Длина до " + formatValue(row.max_length_mm, "mm"),
    row.diameter_mm && "Ø до " + formatValue(row.diameter_mm, "mm")].filter(Boolean).join(" · ");
}

function machineStatus(row: Machine) {
  if (row.eligibility === "incompatible") return "Другой вид обработки";
  if (row.eligibility === "exceeds" || row.status === "exceeds") return "Превышен предел";
  if (!row.model) return "Нет модели";
  return statuses[row.status];
}

// Model labels in the register mix visually identical Cyrillic and Latin
// characters. Preserve the actual source record when selecting a match.
function searchKey(value: string) {
  const cyrillic = "АВЕКМНОРСТУХ";
  return value.toUpperCase().replace(/[АВЕКМНОРСТУХ]/g, (c) => "ABEKMHOPCTYX"[cyrillic.indexOf(c)]);
}

function MachineList({ plan, step, assign, show }: {
  plan: Plan; step: Draft; assign: (row: Machine) => void; show: Props["show"];
}) {
  const [query, search] = useState("");
  const [filter, setFilter] = useState("");
  const [limit, setLimit] = useState(4);
  const load = useCallback(async (signal: AbortSignal) => {
    const existing = plan.operations.find((op) => op.id === step.id && op.kind === step.kind);
    // Keep operation-specific screening, including restrictions for special surfaces.
    if (existing) return existing.machines;
    if (!plan.equipment_version_id) return [];
    const params = new URLSearchParams({ kind: step.kind, equipment_version_id: plan.equipment_version_id });
    const data = await json<Schema["ProcessMachineList"]>(
      projectPath + "/cards/" + encodeURIComponent(plan.card_id) + "/process-plan/machines?" + params, { signal },
    );
    if (data.version !== plan.version || data.equipment_version_id !== plan.equipment_version_id) {
      throw new ApiError(412, "Изменились паспорт или ведомость. Перед назначением обновите данные.");
    }
    return data.items;
  }, [plan, step.id, step.kind]);
  const { value: rows, error, retry } = useRequest(load);
  if (error) return <Failure error={error} retry={retry} />;
  if (!rows) return <small role="status">Ищем оборудование в ведомости…</small>;
  if (!rows.length) return <p>По этому виду работ нет подходящих записей в ведомости. Операцию можно сохранить без назначения.</p>;
  const words = searchKey(query).trim().split(/\s+/);
  const matches = rows.filter((row) => {
    if (filter && row.status !== filter) return false;
    const label = searchKey([row.machine, row.model, source(row), row.spec].join(" "));
    return words.every((word) => label.includes(word));
  });
  const rank = (row: Machine) => ordinaryCandidate(row) ? row.recommended ? 0 : 1 : canReviewMachine(row) ? 2 : 3;
  const ordered = matches.sort((a, b) => rank(a) - rank(b));
  return (
    <div className="editor-equipment">
      <div className="editor-filters">
        <input aria-label="Поиск оборудования" type="search" placeholder="Модель, название или строка" value={query}
          onChange={(e) => { search(e.target.value); setLimit(4); }} />
        <select aria-label="Статус оборудования" value={filter}
          onChange={(e) => { setFilter(e.target.value); setLimit(4); }}>
          <option value="">Все записи · {rows.length}</option>
          {Object.entries(statuses).map(([id, label]) => {
            const count = rows.filter((m) => m.status === id).length;
            return count > 0 && <option key={id} value={id}>{label} · {count}</option>;
          })}
        </select>
      </div>
      <small role="status">Найдено {ordered.length}. Сверьте ограничения по паспорту станка и проверьте оснастку.</small>
      {ordered.slice(0, limit).map((row) => {
        const selected = row.evidence_id === step.machine?.evidence_id;
        const conflict = canReviewMachine(row);
        const eligible = ordinaryCandidate(row) || conflict;
        const limits = machineLimits(row);
        return (
          <div className="editor-machine" key={row.evidence_id}>
            <div className="review-between">
              <strong>{machineName(row)}</strong>
              {ordinaryCandidate(row) && row.recommended && <span className="badge succeeded">Рекомендован</span>}
              {conflict && <span className="badge review">{row.recommended ? "Рекомендован со сверкой" : "Расхождение в ведомости"}</span>}
            </div>
            {limits && <span>{limits}</span>}
            <p>{row.reason}</p>
            <div className="review-between">
              <button type="button" className="link" onClick={() => show(row.evidence_id)}><Icon name="crosshair1" />{source(row)}</button>
              {eligible ? <button type="button" className="review-outline" disabled={selected} onClick={() => assign(row)}>
                {selected ? "Выбрано" : conflict ? "Сверить и назначить" : "Назначить"}
              </button> : <span className="badge review">{machineStatus(row)}</span>}
            </div>
          </div>
        );
      })}
      {!ordered.length && <button type="button" className="link" onClick={() => { search(""); setFilter(""); }}>Сбросить фильтры</button>}
      {ordered.length > limit && <button type="button" className="link" onClick={() => setLimit(limit + 8)}>
        Показать ещё · {Math.min(8, ordered.length - limit)}
      </button>}
    </div>
  );
}

function Assignment({ row, change, show }: {
  row: Machine; change: (data: Partial<Draft>) => void; show: Props["show"];
}) {
  const disputed = canReviewMachine(row);
  const input = useRef<HTMLInputElement>(null);
  const focusOnOpen = useRef(disputed && !row.resolution);
  useEffect(() => {
    if (focusOnOpen.current) input.current?.focus();
  }, []);
  return (
    <div className={"editor-assignment" + (disputed ? " disputed" : "")}>
      <div className="review-between">
        <strong>{machineName(row)}</strong>
        {disputed ? <span className="badge review">Проверить по паспорту станка</span> :
          row.recommended && <span className="badge succeeded">Рекомендован</span>}
      </div>
      {machineLimits(row) && <b>{machineLimits(row)}</b>}
      <p>{row.reason}</p>
      <div className="review-between">
        <button type="button" className="link" onClick={() => show(row.evidence_id)}>
          <Icon name="crosshair1" />{source(row)}
        </button>
        <button type="button" className="editor-danger" onClick={() => change({ machine: null })}>Снять назначение</button>
      </div>
      {disputed && <label>Основание выбора этой строки
        <input ref={input} required maxLength={500} value={row.resolution ?? ""} className="machine-resolution"
          placeholder="Документ и подтверждённый предел"
          aria-invalid={!!needsResolution(row)}
          onChange={(e) => change({ machine: { ...row, resolution: e.target.value } })} />
        <small>Укажите, где вы проверили ограничения конкретного станка и почему он подходит. Если оснований нет, снимите назначение.</small>
      </label>}
    </div>
  );
}

function OperationFields({ plan, step, change, show, totals, openTools, calculate, threadGroups }: {
  plan: Plan; step: Draft; change: (data: Partial<Draft>) => void; show: Props["show"]; threadGroups?: ThreadGroups;
  totals: Map<string, bigint>; openTools: boolean; calculate: boolean;
}) {
  const [choosing, choose] = useState(false);
  const manual = step.id.startsWith("manual-");
  const assigned = step.machine;
  const sourceFile = plan.equipment_sources.find((s) => s.id === plan.equipment_version_id);
  const base = plan.operations.find((op) => op.id === step.id);
  const drills = new Set(step.tools.flatMap((tool) =>
    tool.kind === "drill" && tool.diameter_mm ? [tool.diameter_mm] : []));
  return (
    <div className="editor-fields" id={"edit-" + step.id}>
      <fieldset className="editor-setup" disabled={step.pending}>
      <div className="editor-columns">
        <label>Название операции
          <input required value={step.title} maxLength={160} onChange={(e) => change({ title: e.target.value })} />
        </label>
        <label>Вид работ
          <select aria-label="Вид работ" value={step.kind} disabled={!manual} onChange={(e) => {
            const kind = e.target.value as Kind;
            choose(false);
            change({ kind, machine: null, tools: [] });
          }}>
            {Object.entries(kinds).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
          </select>
        </label>
      </div>
      <label>Поверхность или участок
        <input required value={step.surface} maxLength={240} onChange={(e) => change({ surface: e.target.value })} />
      </label>
      <label>Описание операции
        <textarea required value={step.description} rows={3} maxLength={2000}
          onChange={(e) => change({ description: e.target.value })} />
      </label>
      {!!base?.evidence_ids.length && <div className="history-links">
        {base.evidence_ids.map((id, i) => <button key={id} type="button" className="link" onClick={() => show(id)}>
          <Icon name="crosshair1" />Фрагмент {i + 1}
        </button>)}
      </div>}
      <div className="review-between">
        <h3>Оборудование</h3>
        {sourceFile?.ready && <button type="button" className="link" aria-expanded={choosing} onClick={() => choose(!choosing)}>
          <Icon name="review-wrench" />{choosing ? "Скрыть список" : step.machine ? "Заменить оборудование" : "Выбрать оборудование"}
        </button>}
      </div>
      {(assigned || choosing) && <small>
        {plan.length_basis === "proposed" && step.kind === "turning" &&
          "Для отбора использована неподтверждённая длина с чертежа. "}
        Назначение предварительное. Станок не резервируется.
      </small>}
      {assigned && <Assignment key={assigned.evidence_id} row={assigned} change={change} show={show} />}
      {base?.machine && base.machine.evidence_id !== assigned?.evidence_id &&
        base.transition_basis?.transitions.some((t) => t.machine_evidence_id === base.machine?.evidence_id) &&
        <p className="plan-check">
          {assigned ? "При сохранении связанные переходы перейдут на новый станок после проверки размеров и режимов."
            : "При сохранении станок снимется и со связанных переходов."} Нормы нужно пересчитать.
        </p>}
      {!sourceFile?.ready ? <small>Для назначения нужна проиндексированная ведомость. Выберите её в паспорте перед редактированием.</small> :
        choosing && <MachineList key={"machines-" + step.kind} plan={plan} step={step} show={show}
          assign={(machine) => { change({ machine }); choose(false); }} />}
      <OperationTools key={"tools-" + step.kind} initial={openTools} plan={plan} operation={step.kind} threadGroups={threadGroups}
        selected={step.tools} totals={totals} show={show} change={(tools) => change({ tools })} />
      </fieldset>
      {step.previous && !step.pending && !step.result &&
        <p className="plan-check">Условия операции изменились. Прежний расчёт снят. Проверьте параметры и пересчитайте время.</p>}
      {base?.transition_basis && <small>Режимы и основное время заданы в разделе «Заготовка и переходы».</small>}
      {!base?.transition_basis && (step.kind === "turning" || step.kind === "drilling") &&
        <MachiningEditor key={step.kind + (step.setupRevision ?? 0)}
          plan={plan} kind={step.kind} initial={step.result} previous={step.previous}
          open={calculate || !!step.previous} drillDiameters={[...drills]} machine={step.machine}
          onChange={(result, pending) => change(pending ? { pending } : { pending, result })} />}
    </div>
  );
}

/** All draft changes stay in this component until the engineer saves the full sequence. */
export function PlanEditor({ plan, save, cancel, show, start, changedRegister, threadGroups }: Props) {
  const [steps, setSteps] = useState(() => original(plan).map((step) =>
    start?.machine && start.id === step.id ? revise(step, { machine: start.machine }) : step));
  const [expanded, expand] = useState<string | undefined>(start?.id);
  const [removed, remember] = useState<{ step: Draft; index: number }>();
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const root = useRef<HTMLDialogElement>(null);
  const values = payload(steps);
  const pending = steps.some((op) => op.pending);
  const dirty = pending || changedRegister || JSON.stringify(values) !== JSON.stringify(payload(original(plan)));
  const affected = plan.operations.filter((op) => {
    if (!op.timing) return false;
    const next = steps.find((step) => step.id === op.id);
    return !next || changedRegister || next.kind !== op.kind || next.surface !== op.surface ||
      next.description !== op.description || next.title !== op.title || next.tools !== op.tools ||
      next.machine !== op.machine || next.result !== op.calculation;
  });
  const invalid = values.findIndex((op) => !op.title || !op.surface || !op.description);
  const missingReason = steps.findIndex((step) => needsResolution(step.machine));
  const suggestions = steps.map((step) => !changedRegister && plan.equipment_version_id &&
    plan.equipment_sources.some((s) => s.id === plan.equipment_version_id && s.ready)
    ? recommendedMachine(plan, step) : undefined);
  const suggested = steps.flatMap((step, index) => step.suggestedMachine && step.machine
    ? [{ id: step.id, number: numberOfStep(index), machine: step.machine }] : []);
  const totals = toolTotals(steps);
  const problem = steps.flatMap((step) => step.tools).find((row) => toolIssue(row, totals.get(row.row_id) ?? 0n));

  useEffect(() => {
    const dialog = root.current;
    dialog?.showModal();
    if (start) {
      const step = dialog?.querySelector("#edit-" + start.id);
      const target = start.machine ? step?.querySelector(".editor-assignment") :
        start.calculate ? step?.querySelector(".machining-editor") : start.tools ? step?.querySelector(".operation-tools") : null;
      (target ?? step)?.scrollIntoView({ block: target ? "start" : "nearest" });
      if (start.machine) target?.querySelector<HTMLInputElement>(".machine-resolution")?.focus({ preventScroll: true });
    }
    return () => dialog?.close();
  }, [start]);

  function discard() {
    if (!saving && (!dirty || window.confirm("Отменить все несохранённые изменения маршрута?"))) cancel();
  }

  useEffect(() => {
    if (!dirty) return;
    function warn(event: BeforeUnloadEvent) {
      event.preventDefault();
      event.returnValue = true;
    }
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  function update(next: Draft[]) {
    setSteps(next);
    setError("");
  }

  function edit(id: string) {
    expand(id);
    requestAnimationFrame(() => root.current?.querySelector<HTMLInputElement>("#edit-" + id + " input")?.focus());
  }

  function showMachine(id: string) {
    expand(id);
    requestAnimationFrame(() => {
      const box = root.current?.querySelector("#edit-" + id + " .editor-assignment");
      box?.scrollIntoView({ block: "start" });
      box?.querySelector<HTMLInputElement>(".machine-resolution")?.focus({ preventScroll: true });
    });
  }

  function suggestMachines() {
    update(steps.map((step, index) => suggestions[index] ?
      { ...step, machine: suggestions[index], suggestedMachine: true } : step));
  }

  function undoSuggestions() {
    update(steps.map((step) => step.suggestedMachine ?
      { ...step, machine: null, suggestedMachine: false } : step));
    if (removed?.step.suggestedMachine) remember({ ...removed, step: { ...removed.step, machine: null, suggestedMachine: false } });
  }

  function add() {
    const id = "manual-" + crypto.randomUUID().replaceAll("-", "");
    update([...steps, { id, kind: "inspection", title: "", surface: "", description: "", machine: null, tools: [] }]);
    edit(id);
  }

  function move(index: number, direction: number) {
    const next = [...steps];
    const [item] = next.splice(index, 1);
    next.splice(index + direction, 0, item);
    update(next);
  }

  function remove(step: Draft, index: number) {
    if (!window.confirm("Удалить операцию " + numberOfStep(index) + " вместе с переходами, назначениями и расчётами?")) return;
    remember({ step, index });
    update(steps.filter((op) => op.id !== step.id));
    if (expanded === step.id) expand(undefined);
  }

  async function submit() {
    if (saving || !dirty || !steps.length || problem || pending || missingReason >= 0) return;
    if (invalid >= 0) {
      edit(steps[invalid].id);
      setError("Заполните название, поверхность и описание операции " + numberOfStep(invalid) + ".");
      return;
    }
    setSaving(true);
    setError("");
    try {
      await save({ equipment_version_id: plan.equipment_version_id, operations: values });
    } catch (reason) {
      setError(reason instanceof ApiError && reason.status === 412 ?
        "Паспорт изменился. Ваши правки остались в редакторе. Скопируйте нужные изменения, обновите паспорт и повторите их в новой версии." :
        message(reason));
    } finally {
      setSaving(false);
    }
  }

  return (
    <dialog className="panel plan-sequence plan-editor" ref={root} aria-label="Редактор маршрута"
      onCancel={(event) => { event.preventDefault(); discard(); }}>
      <fieldset disabled={saving}>
        <div className="review-between">
          <h2>Редактор маршрута</h2>
          <div className="editor-actions">
            {suggestions.some(Boolean) && <button type="button" className="review-outline" disabled={pending} onClick={suggestMachines}>
              <Icon name="review-wrench" />Предложить станки
            </button>}
            <button type="button" disabled={pending || steps.length >= 60} className="review-outline" onClick={add}>
              <Icon name="review-plus" />Добавить операцию
            </button>
          </div>
        </div>
        <small>Исп. {plan.execution} · Рис. {plan.figure} · {plural(steps.length, "операция", "операции", "операций")} · Номера обновляются автоматически</small>
        {changedRegister && <p className="plan-check">
          Выбрана другая ведомость. После сохранения прежние назначения останутся в истории.
        </p>}
        {!!suggested.length && <section className="editor-suggestions" aria-label="Предложенные станки">
          <div className="review-between">
            <strong role="status">Предварительный выбор для {plural(suggested.length, "операции", "операций", "операций")}</strong>
            <button className="link" type="button" disabled={pending} onClick={undoSuggestions}>Отменить предложения</button>
          </div>
          <small>Откройте строку для сверки. Назначения вступят в силу после нажатия «Сохранить маршрут».</small>
          <div>
            {suggested.map(({ id, number, machine }) => (
              <button type="button" key={id} className="link" disabled={pending} onClick={() => showMachine(id)}>
                {number} · {machine.model || machine.machine}
              </button>
            ))}
          </div>
        </section>}
        {steps.map((step, index) => {
          const number = numberOfStep(index);
          const active = step.id === expanded;
          return (
            <article key={step.id} className="editor-step">
              <div className="editor-heading">
                <button className="editor-open" type="button" aria-expanded={active} disabled={pending}
                  onClick={() => expand(active ? undefined : step.id)}>
                  <span className="plan-number">{number}</span>
                  <span className="plan-title">
                    <strong>{step.title.trim() || "Новая операция"}</strong>
                    <small>{kinds[step.kind]}{step.machine && " · " + (step.machine.model || step.machine.machine)}
                      {step.suggestedMachine && " · Предложение"}
                      {needsResolution(step.machine) && " · Нужно основание"}
                      {!!step.tools.length && " · Инструмент " + step.tools.length + " поз."}
                      {!step.pending && step.result && " · Т₀ " + formatValue(step.result.time_min) + " мин"}</small>
                  </span>
                  <Icon name="chevron-down1" />
                </button>
                <div className="editor-controls">
                  <button type="button" aria-label={"Переместить " + number + " вверх"} title="Вверх"
                    disabled={pending || !index} onClick={() => move(index, -1)}><Icon name="chevron-down1" /></button>
                  <button type="button" aria-label={"Переместить " + number + " вниз"} title="Вниз"
                    disabled={pending || index === steps.length - 1} onClick={() => move(index, 1)}><Icon name="chevron-down1" /></button>
                  <button type="button" aria-label={"Удалить операцию " + number} title="Удалить операцию"
                    disabled={pending || steps.length === 1} onClick={() => remove(step, index)}><Icon name="x" /></button>
                </div>
              </div>
              {active && <OperationFields plan={plan} step={step} show={show} totals={totals} threadGroups={threadGroups}
                openTools={start?.id === step.id && !!start.tools}
                calculate={start?.id === step.id && !!start.calculate}
                change={(change) => update(steps.map((op) => op.id === step.id ? revise(op, change) : op))} />}
            </article>
          );
        })}
        {!steps.length && <p>Добавьте первую операцию и укажите поверхность и содержание работ.</p>}
        {steps.length === 60 && <small>В маршруте уже 60 операций. Чтобы добавить новую, удалите одну из существующих.</small>}
      </fieldset>
      <footer>
        {removed && !pending && steps.length < 60 && <div className="review-between editor-undo">
          <span>Удалена операция «{removed.step.title || "Без названия"}»</span>
          <button type="button" className="link" disabled={saving} onClick={() => {
            const next = [...steps];
            next.splice(removed.index, 0, removed.step);
            update(next);
            remember(undefined);
          }}>Восстановить</button>
        </div>}
        {error && <p role="alert">{error}</p>}
        {missingReason >= 0 && <button type="button" className="link machine-incomplete" disabled={pending || saving}
          onClick={() => showMachine(steps[missingReason].id)}>
          Операция {numberOfStep(missingReason)} · Укажите основание выбора станка или снимите назначение
        </button>}
        {dirty && affected.length > 0 && <p className="route-alert">Проверьте нормы после правки операций {affected.map((s) => s.number).join(", ")}.
          При изменении условий прежние нормы останутся только в истории.</p>}
        {problem && <p role="alert">
          Строка {problem.row_number}. {toolIssue(problem, totals.get(problem.row_id) ?? 0n)}
          {" Операции " + steps.flatMap((s, i) => s.tools.some((r) => r.row_id === problem.row_id) ? [numberOfStep(i)] : []).join(", ")}.
        </p>}
        <div className="review-between">
          <small role="status">{pending ? "Выполните расчёт или отмените ввод параметров" :
            (dirty ? "Изменения не сохранены" : "Без изменений") + " · Станков " + steps.filter((s) => s.machine).length +
            " · Позиций инструмента " + totals.size}</small>
          <div className="editor-actions">
            <button type="button" className="link" disabled={saving} onClick={discard}>Отменить</button>
            <button type="button" className="button" disabled={saving || pending || !dirty || !steps.length || !!problem || missingReason >= 0} onClick={submit}>
              {saving ? "Сохраняем…" : "Сохранить маршрут"}
            </button>
          </div>
        </div>
      </footer>
    </dialog>
  );
}
