import { useEffect, useRef, useState } from "react";
import { json, projectPath, type Schema } from "@/lib/api";
import { formatValue } from "@/lib/review";
import { message, useRequest } from "./requests";
import { Icon } from "./ui";
import { empty, fromStandard, issue, names, present, service, setup, type Row } from "./timing-inputs";
import { TimingSuggestions, type ConditionForm } from "./timing-suggestions";
import "@/styles/timing.css";

type Plan = Schema["ProcessPlan"];
type Step = Schema["ProcessOperation"];
type Rule = Schema["TimeRule"];
type Standard = Schema["TimeStandard"];
type Timing = Schema["OperationTiming"];
type Summary = Schema["TimeSummary"];
type Body = Schema["TimingRequest"];
type Preview = Schema["TimingPreview"];
type Props = {
  plan: Plan; start?: string; save: (body: Body) => Promise<void>; cancel: () => void;
  engineering?: (id?: string, row?: string, issue?: string) => void;
  editOperation?: (id?: string) => void;
};

const formulaPages = [101, 102, 103, 104];
const minutes = (value: string | null) => value === null ? "—" : formatValue(value) + " мин";
const decimal = (n: string) => n.trim().replace(",", ".");
const single = (r: Row) => ["basic", "service_rest", "setup_total"].includes(r.category);
const bookSetup = (page?: number | null) => page === 215 || page === 216;
const repeatable = (r: Row) => r.unit === "min" && !single(r) && !bookSetup(r.page);

function standards(signal: AbortSignal) {
  return json<Schema["TimeStandardList"]>(projectPath + "/time-standards", { signal })
    .then((list) => ({ ...list, items: list.items.filter((s) => !s.example && !s.id.startsWith("demo-")) }));
}

function PageLink({ page, id }: { page: number; id?: string | null }) {
  return id ? <a href={projectPath + "/document-versions/" + encodeURIComponent(id) + "/pages/" + page}
    target="_blank" rel="noopener noreferrer">с. {page}</a> : <span>с. {page}</span>;
}

function Totals({ values }: { values: Summary | Timing }) {
  return (
    <div className="timing-totals">
      <span>Тшт · на деталь<b>{minutes(values.piece_min)}</b></span>
      <span>Тпз · на партию<b>{minutes(values.setup_min)}</b></span>
      {values.batch_size !== null && <>
        <span>Тш-к · с подготовкой<b>{minutes(values.unit_min)}</b></span>
        <span>Партия · {values.batch_size} шт.<b>{minutes(values.batch_min)}</b></span>
      </>}
    </div>
  );
}

export function TimingSummary({ summary, compact }: { summary: Summary; compact?: boolean }) {
  return (
    <div className={"timing-summary" + (compact ? " compact" : "")}>
      <div className="review-between">
        <strong>{summary.complete ? "Весь маршрут" : "По учтённым операциям"} · {summary.timed_count} из {summary.operation_count}</strong>
        {summary.batch_hours && <b>{formatValue(summary.batch_hours)} ч</b>}
        {summary.example && <span className="timing-warning">Условные нормы исключены. Замените их данными предприятия.</span>}
      </div>
      {summary.timed_count > 0 && <Totals values={summary} />}
      {summary.batch_size === null && <small>{compact ? "Размер партии не задан." :
        "Чтобы получить итог по партии, укажите её размер в «Изменить параметры»."}</small>}
    </div>
  );
}

export function TimingResult({ result, handbookId, compact }: {
  result: Timing; handbookId?: string | null; compact?: boolean;
}) {
  if (result.example) return <p className="timing-warning">
    Сохранённая норма содержит условные данные. Укажите проверенное время и источник.
  </p>;
  const trace = <div className="timing-trace">
    {result.from_calculation && <p>Основное · {minutes(result.basic_min)} · Из расчёта режимов</p>}
    {result.components.map((item, index) => <p key={index}>
      {names[item.rule.category] !== item.rule.label && names[item.rule.category] + " · "}
      {item.rule.label} · {formatValue(item.rule.value)} {item.rule.unit === "percent" ? "%" : "мин"}
      {item.quantity > 1 && " × " + item.quantity}
      {(item.rule.unit === "percent" || item.quantity > 1) && " = " + minutes(item.minutes)}
      {" · "}{item.rule.source}{item.version !== null && " · ред. " + item.version}
      {item.page && <> · <PageLink page={item.page} id={handbookId} /></>}
    </p>)}
    {result.lines.map((l, i) => <p className="timing-formula" key={i}>
      {result.components.some((c) => c.rule.unit === "percent" && c.rule.label === l.label) && l.label + " · "}
      {l.formula} · {l.substitution} = <b>{formatValue(l.value)} {l.unit}</b>
    </p>)}
    <div className="timing-pages">Горбацевич и Шкред · 2007
      {formulaPages.map((p) => <PageLink page={p} id={handbookId} key={p} />)}
    </div>
  </div>;
  return (
    <div className={"timing-result" + (compact ? " compact" : "")}>
      <Totals values={result} />
      {compact ? trace : <details><summary>Формулы и источники времени</summary>{trace}</details>}
    </div>
  );
}

function initialRows(step: Step, clear = false) {
  const timing = clear ? null : step.timing;
  const rows: Row[] = (timing?.components ?? []).map((c) => {
    // Removed defaults cannot be resubmitted or turned into a manual norm.
    if (c.example || c.standard_id?.startsWith("demo-") || /^(?:условный )?учебный пример/i.test(c.rule.source.trim())) {
      return { ...empty(c.rule.category), example: true };
    }
    return { ...c.rule, standard: c.standard_id ?? undefined, version: c.version ?? undefined,
      quantity: String(c.quantity), page: c.page };
  });
  if (rows.length) return rows;
  return [...(step.calculation || step.transition_basis ? [] : [empty("basic")]), empty("auxiliary"), empty("service_rest"), empty("setup_total")];
}

function item(row: Row): Schema["TimingItem"] {
  const quantity = Number(row.quantity);
  return row.standard ? { standard_id: row.standard, quantity } : {
    manual: {
      label: row.label.trim(), category: row.category, value: decimal(row.value),
      unit: row.unit, source: row.source.trim(),
    }, quantity,
  };
}

// Keep a pinned older edition visible but never offer it as the default for a new selection.
function available(list: Standard[], kind: Step["kind"], rows: Row[], row: Row) {
  const latest = new Map<string, Standard>();
  const taken = new Set(rows.filter((r) => r !== row && r.standard).map((r) => r.standard));
  const usedSeries = new Set<string>();
  for (const s of list) {
    if (taken.has(s.id)) usedSeries.add(s.series_id);
    if ((latest.get(s.series_id)?.version ?? 0) < s.version) latest.set(s.series_id, s);
  }
  const hasSetup = rows.some((r) => r !== row && bookSetup(r.page));
  const capacity = rows.find((r) => r !== row && r.page)?.standard?.split("-").at(-1);
  return list.filter((s) => !usedSeries.has(s.series_id) && !(hasSetup && bookSetup(s.page)) &&
    (!capacity || !s.page || s.id.endsWith("-" + capacity)) &&
    (!s.kind || s.kind === kind) && s.rule.category === row.category &&
    (s.id === row.standard || latest.get(s.series_id)?.id === s.id));
}

function TimeRow({ row, index, step, rows, catalogue, tried, change }: {
  row: Row; index: number; step: Step; rows: Row[]; catalogue?: Schema["TimeStandardList"];
  tried: boolean; change: (rows: Row[]) => void;
}) {
  const [panel, show] = useState<"standards" | "options">();
  const { category } = row;
  const name = names[category];
  const locked = !!row.standard;
  const problem = tried ? issue(row) : "";
  const same = rows.filter((other) => other.category === category).length;
  const family = service.includes(category) ? service : setup.includes(category) ? setup : [];
  const firstInGroup = family.length && rows.findIndex((other) => family.includes(other.category)) === index;
  const split = family[0] !== category;

  function replace(next: Row) {
    change(rows.map((other, i) => index === i ? { ...next, example: undefined, suggested: undefined } : other));
  }

  function switchGroup() {
    if (rows.some((r) => family.includes(r.category) && present(r)) &&
        !window.confirm("При смене способа ввода строки этой группы будут очищены. Продолжить?")) return;
    const next = split ? [empty(family[0])] : family.slice(1).map(empty);
    change([...rows.slice(0, index), ...next, ...rows.slice(index).filter((r) => !family.includes(r.category))]);
  }

  return (
    <div className={"timing-row" + (problem ? " invalid" : "")}>
      <div className="timing-caption">
        <span>{name}{row.quantity !== "1" && " × " + row.quantity}</span>
        {!!firstInGroup && <button className="link" type="button" onClick={switchGroup}
          disabled={!split && rows.length === 24}>{split ? "Объединить" : "Раздельно"}</button>}
      </div>
      <div className="timing-amount">
        {locked ? <b>{formatValue(row.value)}</b> :
          <input aria-label={name + ", значение"} inputMode="decimal" maxLength={13} placeholder="—"
            aria-invalid={!!problem && !row.value.trim()} value={row.value}
            onChange={(e) => replace({ ...row, value: e.target.value })} />}
        {service.includes(category) && !locked ? (
          <select aria-label={name + ", единица"} value={row.unit} onChange={(e) => {
            if (row.quantity !== "1" && !window.confirm("Процент применяется один раз. Сбросить количество до одного?")) return;
            replace({ ...row, unit: e.target.value as Rule["unit"], quantity: "1" });
          }}>
            <option value="min">мин</option><option value="percent">%</option>
          </select>
        ) : <span>{row.unit === "percent" ? "%" : "мин"}</span>}
      </div>
      {locked ? <button className="timing-rule" type="button" title={row.source} onClick={() =>
        show(panel === "options" ? undefined : "options")}>
        {row.label} · {row.page ? "с. " + row.page : "ред. " + row.version}
      </button> : <input className="timing-source" aria-label={name + ", источник"} maxLength={240}
        placeholder="Источник" aria-invalid={!!problem && row.source.trim().length < 3}
        value={row.source} onChange={(e) => replace({ ...row, source: e.target.value })} />}
      <div className="timing-controls">
        <button type="button" title="Выбрать из справочника" aria-label={name + ", справочник"}
          aria-expanded={panel === "standards"} onClick={() => show(panel === "standards" ? undefined : "standards")}>
          <Icon name="book-open" />
        </button>
        <button type="button" title="Параметры строки" aria-label={name + ", параметры строки"}
          aria-expanded={panel === "options"} onClick={() => show(panel === "options" ? undefined : "options")}>•••</button>
      </div>
      {problem && <small className="timing-error">{problem}</small>}
      {panel === "standards" && <div className="timing-options">
        <div className="review-between"><b>{name} · Справочник</b>
          <button type="button" className="link" onClick={() => show(undefined)}>Закрыть</button></div>
        {catalogue && <Choices items={available(catalogue.items, step.kind, rows, row)} selected={row.standard}
          select={(choice) => {
            const next = fromStandard(choice);
            if (repeatable(next)) next.quantity = row.quantity;
            else if (row.quantity !== "1" && !window.confirm("Норматив применяется один раз. Сбросить количество до одного?")) return;
            replace(next);
            show(undefined);
          }} id={catalogue.handbook_id} />}
        {category === "setup_total" && rows.length < 24 && <button className="link" type="button" onClick={switchGroup}>
          Выбрать наладку и завершение раздельно
        </button>}
      </div>}
      {panel === "options" && <div className="timing-options">
        {locked ? <p>{row.label} · {row.source}
          {row.page && <> · <PageLink page={row.page} id={catalogue?.handbook_id} /></>}
        </p> : <label>Действие
          <input maxLength={100} value={row.label} onChange={(e) => replace({ ...row, label: e.target.value })} />
        </label>}
        {repeatable(row) && <label>Количество на {setup.includes(category) ? "партию" : "деталь"}
          <input inputMode="numeric" maxLength={5} value={row.quantity}
            onChange={(e) => replace({ ...row, quantity: e.target.value })}/>
        </label>}
        <div className="review-between">
          {!single(row) && rows.length < 24 && <button className="link" type="button" onClick={() => {
            change([...rows.slice(0, index + 1), empty(category), ...rows.slice(index + 1)]);
            show(undefined);
          }}>+ Ещё строка</button>}
          {locked && <button className="link" type="button" onClick={() => {
            replace(empty(category));
            show(undefined);
          }}>Ввести вручную</button>}
          {same > 1 && <button className="editor-danger" type="button" onClick={() => {
            change(rows.filter((_, i) => i !== index));
            show(undefined);
          }}>Удалить строку</button>}
          <button className="link" type="button" onClick={() => show(undefined)}>Готово</button>
        </div>
      </div>}
    </div>
  );
}

function Choices({ items, selected, select, id }: {
  items: Standard[]; selected?: string; select: (s: Standard) => void; id: string | null;
}) {
  const [query, search] = useState("");
  const matches = items.filter(({ rule }) =>
    (rule.label + " " + rule.source).toLowerCase().includes(query.trim().toLowerCase()));
  return <>
    {items.length > 4 && <input type="search" aria-label="Поиск норматива" placeholder="Действие или источник"
      value={query} onChange={(e) => search(e.target.value)} />}
    {!matches.length && <small>{query ? "Совпадений нет." : "Для этой строки нет норматива. Введите значение вручную."}</small>}
    <div className="timing-choices">
      {matches.map((s) => <div key={s.id}>
        <button type="button" title={s.rule.source} disabled={selected === s.id}
          onClick={() => select(s)}>
          <span>{s.rule.label} · ред. {s.version}</span>
          <b>{formatValue(s.rule.value)} {s.rule.unit === "percent" ? "%" : "мин"}</b>
        </button>
        {s.page && <PageLink id={id} page={s.page} />}
      </div>)}
    </div>
  </>;
}

export function TimingEditor({ plan, start, save, cancel, engineering, editOperation }: Props) {
  const steps = plan.operations;
  const dialog = useRef<HTMLDialogElement>(null);
  const content = useRef<HTMLDivElement>(null);
  const pending = useRef<AbortController | null>(null);
  const catalogue = useRequest(standards);
  const [selected, select] = useState(Math.max(0, steps.findIndex((op) => op.id === start)));
  const [original] = useState(() => steps.map((step) => initialRows(step)));
  const [drafts, setDrafts] = useState(original);
  const [conditions, setConditions] = useState(new Map<string, ConditionForm>());
  const [preview, setPreview] = useState<{ body: Body; result: Preview }>();
  const [tried, setTried] = useState(false);
  const [busy, setBusy] = useState<"calculating" | "saving">();
  const [error, setError] = useState("");
  const changed = drafts.map((draft, i) => draft !== original[i] && JSON.stringify(draft) !== JSON.stringify(original[i]));
  const dirty = changed.some(Boolean);
  const entered = drafts.map((rows) => rows.some(present));
  const incomplete = drafts.map((rows, i) => entered[i] && (rows.some((row) => issue(row)) ||
    !!(steps[i].transition_basis && !steps[i].transition_time_min)));
  const summary = preview?.result.time_summary ?? (dirty ? null : plan.time_summary);
  const step = steps[selected];
  const rows = drafts[selected];
  const book = catalogue.value?.handbook_id ?? plan.calculation_handbook_id;

  function resultAt(index: number) {
    if (preview) return preview.result.operations[index].timing;
    return changed[index] || steps[index]?.timing?.example ? null : steps[index]?.timing;
  }

  useEffect(() => {
    const node = dialog.current;
    node?.showModal();
    node?.querySelector(".timing-index [aria-current]")?.scrollIntoView({ block: "nearest" });
    return () => { pending.current?.abort(); node?.close(); };
  }, []);

  useEffect(() => {
    if (!dirty) return;
    function warn(e: BeforeUnloadEvent) { e.preventDefault(); e.returnValue = true; }
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  function leave(next?: () => void) {
    if (busy === "saving" || (dirty && !window.confirm("Закрыть без сохранения изменений времени?"))) return;
    pending.current?.abort();
    cancel();
    next?.();
  }

  function discard() { leave(); }

  function focusRow(index: number) {
    const row = content.current?.querySelectorAll<HTMLElement>(".timing-row")[index];
    if (!row) return;
    const field = rows[index];
    const control = field.standard ? ".timing-rule" :
      !field.value.trim() ? ".timing-amount input" : field.source.trim().length < 3 ? ".timing-source" : ".timing-amount input";
    row.querySelector<HTMLElement>(control)?.focus({ preventScroll: true });
    row.scrollIntoView({ block: "center" });
  }

  function openRegimes() {
    if (!step.transition_basis && editOperation) return leave(() => editOperation(step.id));
    const problem = plan.route_check.issues.find((item) => item.operation_id === step.id && item.transition_id &&
      /время ручного|режим обработки|подачу|шаг резьбы/i.test(item.message));
    if (engineering) leave(() => engineering(step.id, problem?.transition_id ?? undefined, problem?.message));
  }

  function update(next: Row[][]) {
    pending.current?.abort();
    setBusy(undefined);
    setError("");
    setPreview(undefined);
    setDrafts(next);
  }

  function change(next: Row[]) {
    update(drafts.map((draft, i) => i === selected ? next : draft));
  }

  function activate(i: number) {
    select(i);
    content.current?.scrollTo(0, 0);
  }

  async function calculate() {
    setTried(true);
    const first = incomplete.indexOf(true);
    if (first >= 0) {
      activate(first);
      const missing = drafts[first].findIndex((r) => issue(r));
      if (missing >= 0) {
        const row = drafts[first][missing];
        setError("Операция " + steps[first].number + " · " + names[row.category] + ". " + issue(row));
        if (first === selected) focusRow(missing);
      } else {
        setError("Операция " + steps[first].number + ". Укажите время переходов, затем рассчитайте норму.");
      }
      return;
    }
    const body: Body = {
      version: plan.version, equipment_version_id: plan.equipment_version_id,
      operations: steps.map((op, i) => ({ id: op.id, items: entered[i] ? drafts[i].map(item) : [] })),
    };
    const request = new AbortController();
    pending.current = request;
    setError("");
    setBusy("calculating");
    try {
      const result = await json<Preview>(projectPath + "/cards/" + encodeURIComponent(plan.card_id) +
        "/process-plan/timing/preview", {
        method: "POST", signal: request.signal, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
      });
      if (request.signal.aborted) return;
      if (result.version !== plan.version || result.operations.length !== steps.length ||
          result.operations.some((op, i) => op.id !== steps[i].id || !!op.timing !== entered[i]) ||
          result.time_summary.batch_size !== plan.batch_size) {
        setError("Маршрут изменился. Обновите паспорт.");
        return;
      }
      setPreview({ body, result });
      content.current?.scrollTo(0, 0);
    } catch (reason) {
      if (!request.signal.aborted) setError(message(reason));
    } finally {
      if (!request.signal.aborted) setBusy(undefined);
    }
  }

  async function submit() {
    if (!preview || !dirty || busy) return;
    setBusy("saving");
    setError("");
    try {
      await save(preview.body);
    } catch (reason) {
      setError(message(reason));
    } finally {
      setBusy(undefined);
    }
  }

  const result = resultAt(selected);
  return (
    <dialog className="timing-editor panel" ref={dialog} aria-label="Нормирование"
      onCancel={(event) => { event.preventDefault(); discard(); }}>
      <header className="review-between">
        <h2>Нормирование</h2>
        <button type="button" className="timing-close" aria-label="Закрыть нормирование" disabled={busy === "saving"}
          onClick={discard}><Icon name="x" /></button>
      </header>
      {summary ? <TimingSummary summary={summary} /> :
        <div className="review-between timing-progress">
          <span>Заполнено · {entered.filter((yes, i) => yes && !incomplete[i]).length} из {steps.length}</span>
          <span>{plan.batch_size ? "Партия · " + plan.batch_size + " шт." : "Размер партии не задан · «Изменить параметры»"}</span>
        </div>}
      <div className="timing-body">
        <nav className="timing-index" aria-label="Операции маршрута">
          {steps.map((op, i) => {
            const value = resultAt(i);
            return (
              <button type="button" key={op.id} aria-current={i === selected ? "step" : undefined} onClick={() => activate(i)}>
                <span>{op.number}</span><b>{op.title}</b>
                <small className={incomplete[i] ? "timing-warning" : ""}>{value ? "Тшт " + minutes(value.piece_min) :
                  incomplete[i] ? "Заполнено частично" : entered[i] ? "К расчёту" : "Без нормы"}</small>
              </button>
            );
          })}
        </nav>
        <div className="timing-content" ref={content}>
          <label className="timing-select">Операция
            <select value={selected} onChange={(e) => activate(Number(e.target.value))}>
              {steps.map((op, i) => <option key={op.id} value={i}>
                {op.number} · {op.title} · {resultAt(i) ? minutes(resultAt(i)!.piece_min) :
                  incomplete[i] ? "Неполная" : entered[i] ? "К расчёту" : "Без нормы"}
              </option>)}
            </select>
          </label>
          {catalogue.error && <p className="timing-warning">Справочник недоступен.
            {" "}<button className="link" type="button" onClick={catalogue.retry}>Повторить</button>
          </p>}
          {step && <fieldset key={step.id} disabled={busy === "saving"}>
            <div className="review-between">
              <h3>{step.number} · {step.title}</h3>
              {entered[selected] && <button className="editor-danger" type="button"
                onClick={() => change(initialRows(step, true))}>Снять норму</button>}
            </div>
            <TimingSuggestions plan={plan} step={step} rows={rows} change={change}
              fields={conditions.get(step.id) ?? {}} updateFields={(v) => setConditions((prev) => new Map(prev).set(step.id, v))}
              book={book} busy={!!busy} focusRow={focusRow}
              regimes={(step.transition_basis ? engineering : (step.kind === "turning" || step.kind === "drilling") && editOperation)
                ? openRegimes : undefined} />
            {rows.some((r) => r.example) && <p className="timing-warning">
              Заполните пустые строки по данным предприятия или снимите прежнюю норму. Предыдущая версия останется в истории.
            </p>}
            {result && <TimingResult result={result} handbookId={book} />}
            <div className="timing-group">На деталь</div>
            {rows.map((row, i) => (
              <div key={row.category + i}>
                {setup.includes(row.category) && !setup.includes(rows[i - 1]?.category) &&
                  <div className="timing-group">На партию</div>}
                <TimeRow row={row} index={i} rows={rows} step={step} catalogue={catalogue.value}
                  tried={tried && entered[selected]} change={change} />
              </div>
            ))}
            <small>Введите минуты и источник или выберите строку из справочника. Проценты считаются от оперативного времени.</small>
          </fieldset>}
        </div>
      </div>
      <footer>
        {error && <p className="timing-error" role="alert">{error}</p>}
        <small role="status">{!plan.edited && "Сохранение создаст черновик маршрута. "}
          {dirty && (preview ? "Результат не сохранён." : "Изменения не рассчитаны.")}</small>
        <button type="button" className="link" disabled={busy === "saving"} onClick={discard}>{dirty ? "Отмена" : "Закрыть"}</button>
        {preview ? <button className="button" type="button" disabled={!dirty || !!busy} onClick={submit}>
          {busy === "saving" ? "Сохраняем…" : "Сохранить"}
        </button> : <button className="button" type="button" disabled={!dirty || !!busy} onClick={calculate}>
          {busy === "calculating" ? "Считаем…" : "Рассчитать"}
        </button>}
      </footer>
    </dialog>
  );
}
