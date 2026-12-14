import { useEffect, useRef, useState, type ReactNode } from "react";
import { json, projectPath, type Card, type Schema } from "@/lib/api";
import { createEvidence, fieldName, formatValue, type PdfAddress } from "@/lib/review";
import { DrawingViewer } from "./drawing-viewer";
import { DrawingSuggestions, useDrawingSuggestions } from "./engineering-suggestions";
import { message, useCommandKey } from "./requests";
import { groupLabel } from "./thread-groups";
import { Icon } from "./ui";
import "@/styles/engineering.css";
import "@/styles/group-check.css";

type Plan = Schema["ProcessPlan"];
type Step = Schema["ProcessOperation"];
type Request = Schema["EngineeringRequest"];
type Inputs = Request["inputs"];
type Stock = NonNullable<Inputs["blank"]>;
type Surface = Inputs["surfaces"][number];
type Operation = Inputs["operations"][number];
type Transition = Operation["transitions"][number];
type Method = Transition["method"];
type Allowance = NonNullable<Transition["allowance"]>;
type Mode = NonNullable<Transition["mode"]>;
type Estimate = NonNullable<Transition["estimate"]>;
type Study = Schema["EngineeringStudy"];
type Result = Study["operations"][number]["transitions"][number];
type Issue = Study["issues"][number];
type Lines = Schema["MachiningLine"][];
type Change<T> = (patch: Partial<T>) => void;
type Props = {
  plan: Plan; card: Card; start?: string; row?: string; issue?: string;
  save: (body: Request) => Promise<void>; cancel: () => void;
};
type Location = { tab: string; row?: string; issue?: string };

const shapes: Record<Stock["shape"], string> = {
  round: "Круг", tube: "Труба", block: "Брусок", casting: "Отливка", forging: "Поковка",
};
const kinds: Record<Surface["kind"], string> = {
  outer: "Наружная", inner: "Внутренняя", plane: "Плоскость",
};
const axes: Record<Surface["axis"], string> = {
  diameter: "Диаметр", bore: "Отверстие", length: "Длина", width: "Ширина", height: "Высота", local: "Местный размер",
};
const directions: Record<Surface["kind"], Surface["axis"][]> = {
  outer: ["diameter", "local"], inner: ["bore", "local"], plane: ["length", "width", "height", "local"],
};
const dimensions: Record<Stock["shape"], Array<keyof Schema["BlankResult"]["dimensions"]>> = {
  round: ["diameter_mm", "length_mm"], tube: ["diameter_mm", "bore_mm", "length_mm"],
  block: ["length_mm", "width_mm", "height_mm"], casting: [], forging: [],
};
const methods: Record<Method, string> = {
  turning: "Точение", drilling: "Сверление", milling: "Фрезерование", tapping: "Резьба метчиком",
  thread_turning: "Резьба резцом", boring: "Растачивание", reaming: "Развёртывание",
  countersinking: "Зенкерование", grinding: "Шлифование", manual: "Ручной переход",
};
const estimates: Partial<Record<Method, string>> = {
  turning: "Черновое точение, один проход", drilling: "Сверление",
  tapping: "Нарезание метчиком, Ø10–24 мм", thread_turning: "Нарезание резьбы на валу, Ø32–120 мм",
  boring: "Растачивание на токарном станке", reaming: "Чистовое развёртывание",
};
const choices: Partial<Record<Step["kind"], Method[]>> = {
  turning: ["turning", "boring", "drilling", "reaming", "countersinking", "thread_turning"],
  milling: ["milling", "drilling", "boring", "reaming", "countersinking", "tapping"],
  drilling: ["drilling", "reaming", "countersinking", "tapping"],
  threading: ["tapping", "thread_turning", "drilling", "countersinking"], finishing: ["grinding"],
};
const isThread = (method: Method) => method === "tapping" || method === "thread_turning";
const newId = () => crypto.randomUUID();
const mm = (value: string) => formatValue(value, "mm");
const minutes = (value?: string | null) => value ? formatValue(value) + " мин" : "Время не задано";
const transitionTime = (result?: Result) => result?.estimate ? "Оценка ≈ " + minutes(result.estimate.time_min) : minutes(result?.time_min);
const axisName = (key: string) => axes[key.slice(0, -3) as Surface["axis"]];
const scan = (id: string) => projectPath + "/evidence/" + encodeURIComponent(id) + "/image";
const pages = (method: Method) => {
  if (method === "turning") return [111, 112, 235];
  if (method === "drilling") return [111, 112, 237, 238];
  if (method === "milling") return [111, 112, 242];
  return [];
};
const allowancePages = [59, 60, 61, 62, 84, 86, 87, 89, 90];


function Book({ id, numbers }: { id?: string | null; numbers: number[] }) {
  if (!id || !numbers.length) return null;
  return <div className="eng-pages">Горбацевич и Шкред · 2007
    {numbers.map((n) => <a key={n} href={projectPath + "/document-versions/" + encodeURIComponent(id) + "/pages/" + n}
      target="_blank" rel="noopener noreferrer">с. {n}</a>)}
  </div>;
}

function Protocol({ lines, compact, children }: { lines: Lines; compact?: boolean; children?: ReactNode }) {
  if (!lines.length && !children) return null;
  const trace = <div className="eng-protocol">
    {lines.map((l, i) => <p key={i}>{l.label} · {l.formula} · {l.substitution} = <b>{formatValue(l.value)} {l.unit}</b></p>)}
    {children}
  </div>;
  return compact ? trace : <details><summary>Формулы и источники</summary>{trace}</details>;
}

export function needsReview(inputs: Inputs) {
  const example = (value?: string | null) => /^(?:условный )?учебный пример/i.test(value?.trim() ?? "");
  return example(inputs.blank?.source) || inputs.surfaces.some((s) => example(s.source)) ||
    inputs.operations.some((op) => op.transitions.some((t) =>
      example(t.manual_source) || example(t.allowance?.source) || example(t.mode?.source) || example(t.estimate?.source)));
}

function Issues({ study, jump }: { study: Study; jump?: (location: Location) => void }) {
  const { operations, surfaces } = study.inputs;
  function caption(issue: Issue) {
    const op = operations.findIndex((entry) => entry.id === issue.operation_id);
    if (op === -1) return surfaces.find((s) => s.id === issue.surface_id)?.name;
    const i = operations[op].transitions.findIndex((entry) => entry.id === issue.transition_id);
    return "Операция " + String((op + 1) * 5).padStart(3, "0") + (i >= 0 ? ", переход " + (i + 1) : "");
  }
  return <ul className="eng-issues">{study.issues.map((item, index) => {
    const where = caption(item);
    const text = where ? where + " · " + item.message : item.message;
    return <li key={index}>{jump ? <button type="button" onClick={() => jump({
      tab: item.operation_id ?? "geometry", issue: item.message,
      row: (item.operation_id ? item.transition_id : item.surface_id) ?? undefined,
    })}>
      {text}
    </button> : text}</li>;
  })}</ul>;
}

export function EngineeringSummary({ study, handbookId, compact, inEditor }: {
  study: Study; handbookId?: string | null; compact?: boolean; inEditor?: boolean;
}) {
  const { blank, inputs, issues } = study;
  if (needsReview(inputs)) return <p className="eng-warn">
    В сохранённой версии есть условные значения. Замените их данными предприятия и укажите источники.
  </p>;
  const stock = inputs.blank;
  const totals = inputs.operations.reduce((total, op) => total + op.transitions.length, 0);
  const trace = <>
    {stock && <p>{stock.material} · {stock.density_kg_m3 ? formatValue(stock.density_kg_m3) + " кг/м³" : "Плотность не задана"} · {stock.source}</p>}
    {blank && <Protocol compact lines={blank.lines} />}
    {inputs.surfaces.map((s) => {
      const result = study.surfaces.find((row) => row.id === s.id);
      return <div key={s.id} className="eng-surface-result">
        <b>{s.name}</b> · {axes[s.axis]} · {result?.initial_mm != null && limits(s) ? formatValue(result.initial_mm) + " → " : ""}{mm(s.nominal_mm)}
        {limits(s) ? " (" + formatValue(s.lower_mm) + " … " + formatValue(s.upper_mm) + ")" : " · Допуск не задан"}
        {result?.total_per_side_mm != null && limits(s) && " · Z на сторону " + mm(result.total_per_side_mm)}
        <p>{s.source}{s.evidence_id && <> · <a target="_blank" rel="noopener noreferrer" href={scan(s.evidence_id)}>Чертёж</a></>}</p>
        {result && limits(s) && <Protocol compact lines={result.lines} />}
      </div>;
    })}
    {inputs.surfaces.length > 0 && <Book id={handbookId} numbers={allowancePages} />}
    {!inEditor && issues.length > 0 && <Issues study={study} />}
  </>;
  return (
    <div className={"eng-summary" + (compact ? " compact" : "")}>
      <div className="review-between">
        <strong>{stock ? shapes[stock.shape] : "Заготовка не задана"}{blank?.mass_kg && " · " + formatValue(blank.mass_kg) + " кг"}</strong>
      </div>
      {blank && stock && <div className="eng-facts">
        {dimensions[stock.shape].map((key) => <span key={key}>{axisName(key)} · {blank.dimensions[key] ? mm(blank.dimensions[key]) : "—"}</span>)}
        <span>Объём · {blank.volume_cm3 ? formatValue(blank.volume_cm3) + " см³" : "нет данных"}</span>
        {!blank.mass_kg && <span>Масса не рассчитана</span>}
      </div>}
      <small>Поверхностей {inputs.surfaces.length} · Переходов {totals}{!!issues.length && " · Замечания перед фиксацией — " + issues.length}</small>
      {compact ? trace : <details><summary>Размеры, расчёты и проверка</summary>{trace}</details>}
    </div>
  );
}

function TransitionResult({ row, result, surface, compact, handbookId }: {
  row: Transition; result: Result; surface?: Surface; compact?: boolean; handbookId?: string | null;
}) {
  const { machine, tool, allowance, mode, estimate } = result;
  return (
    <div className="eng-transition-result">
      <div className="eng-facts">
        {row.title !== methods[row.method] && <span>{methods[row.method]}</span>}
        {surface && <span>{surface.name}</span>}
        {machine && <a target="_blank" rel="noopener noreferrer" href={scan(machine.evidence_id)}>
          {machine.model || machine.machine} · л. {machine.page}{machine.row_number && ", стр. " + machine.row_number}
        </a>}
        {tool && <span>{tool.raw_name} · стр. {tool.row_number}</span>}
        {allowance && <span>{formatValue(allowance.before_mm)} → {mm(allowance.after_mm)} · Z на сторону {formatValue(allowance.minimum_mm)}…{mm(allowance.maximum_mm)}</span>}
        {mode && <span>{formatValue(mode.rpm)} об/мин · {formatValue(mode.speed_m_min)} м/мин · {formatValue(mode.feed_mm_min)} мм/мин</span>}
      </div>
      {estimate && <div className="eng-estimate">
        <b>Укрупнённая оценка · {estimates[row.method]}</b>
        <p>{estimate.line.formula} · {estimate.line.substitution} ≈ <strong>{minutes(estimate.time_min)}</strong></p>
        <span>{row.estimate?.source} · В нормы Тшт и Тпз не входит.</span>
        {handbookId ? <Book id={handbookId} numbers={[estimate.page]} /> :
          <small>Горбацевич и Шкред · 2007 · с. {estimate.page}</small>}
      </div>}
      {(allowance || mode || row.manual_source) && <Protocol compact={compact} lines={[...(allowance?.lines ?? []), ...(mode?.lines ?? [])]}>
        {row.allowance && <p>Припуск · {row.allowance.source}</p>}
        {row.mode && <p>Режим · {row.mode.source}</p>}
        {row.manual_source && <p>Время · {row.manual_source}</p>}
        <Book id={handbookId} numbers={[...(allowance ? allowancePages : []), ...(mode ? pages(row.method) : [])]} />
      </Protocol>}
    </div>
  );
}

export function TransitionList({ study, operationId, compact, handbookId }: {
  study: Study; operationId: string; compact?: boolean; handbookId?: string | null;
}) {
  if (needsReview(study.inputs)) return null;
  const op = study.inputs.operations.find((s) => s.id === operationId);
  const result = study.operations.find((s) => s.id === operationId);
  if (!op || !result) return null;
  const position = [op.shop && "Цех " + op.shop, op.station && "Участок " + op.station, op.code && "Код " + op.code].filter(Boolean);
  if (!op.transitions.length && !position.length) return null;
  return (
    <div className={"eng-list" + (compact ? " compact" : "")}>
      <div className="review-between"><b>{position.join(" · ") || "Переходы"}</b>
        {result.basic_min && <b>Т₀ · {minutes(result.basic_min)}</b>}</div>
      {op.transitions.map((row, i) => {
        const computed = result.transitions.find((r) => r.id === row.id);
        return <div key={row.id} className="eng-item">
          <div className="review-between">
            <b>{i + 1}. Установ {row.setup} · {row.title}</b><span>{transitionTime(computed)}</span>
          </div>
          {computed && <TransitionResult row={row} result={computed} compact={compact} handbookId={handbookId}
            surface={study.inputs.surfaces.find((s) => s.id === row.surface_id)} />}
        </div>;
      })}
    </div>
  );
}

function rowFor(method: Method): Transition {
  return { id: newId(), title: "", method, setup: "", surface_id: null, machine_evidence_id: null,
    tool_row_id: null, allowance: null, mode: null, estimate: null, manual_min: null, manual_source: null };
}

function surfaceFor(kind: Surface["kind"]): Surface {
  return { id: newId(), name: "", kind, axis: directions[kind][0], nominal_mm: "", lower_mm: null, upper_mm: null,
    source: "", evidence_id: null };
}

function defaultMode(): Mode {
  return { diameter_mm: "", length_mm: "", approach_mm: "", overrun_mm: "", count: 0, speed_m_min: "", source: "" };
}

function Field({ label, value, set, max, placeholder, type = "decimal" }: {
  label: string; value?: string | number | null; set: (value: string) => void; max?: number;
  placeholder?: string; type?: "decimal" | "text" | "numeric";
}) {
  return <label>{label}
    <input aria-label={label} inputMode={type} value={value ?? ""} placeholder={placeholder}
      maxLength={max ?? (type === "text" ? 240 : 14)} onChange={(e) => {
        const v = e.target.value;
        if (type !== "numeric" || /^\d*$/.test(v)) {
          set(type === "decimal" ? v.trim().replace(",", ".").replace("−", "-").replace(/^\+/, "") : v);
        }
      }} />
  </label>;
}

function Source({ label, value, set }: { label: string; value?: string | null; set: (value: string) => void }) {
  return <Field label={label} value={value} set={set} type="text" placeholder="Документ, таблица или обоснование" />;
}

function Region({ card, apply, close }: { card: Card; apply: (id: string) => void; close: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [page, go] = useState(1);
  const [selection, select] = useState<PdfAddress>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const key = useCommandKey();
  useEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => element?.close();
  }, []);

  async function attach() {
    if (busy || !selection) return;
    setBusy(true);
    setError("");
    try {
      const evidence = await createEvidence(card, selection, key({ card: card.id, selection }));
      apply(evidence.id);
      close();
    } catch (reason) {
      setError(message(reason));
    } finally {
      setBusy(false);
    }
  }

  return <dialog className="eng-drawing panel" ref={dialog} aria-label="Область чертежа"
    onCancel={(event) => { event.preventDefault(); event.stopPropagation(); if (!busy) close(); }}>
    <fieldset disabled={busy}>
      <DrawingViewer version={card.drawing_version_id} page={page} verified={false} caption="Размер поверхности"
        goTo={(n) => { select(undefined); go(n); }} selection={selection} onSelect={busy ? undefined : select} />
      {error && <p className="eng-error" role="alert">{error}</p>}
      <div className="review-between"><button type="button" className="link" onClick={close}>Отмена</button>
        <button type="button" className="button" disabled={!selection} onClick={attach}>
          {busy ? "Сохраняем…" : "Привязать фрагмент"}
        </button>
      </div>
    </fieldset>
  </dialog>;
}

function DrawingField({ card, value, set }: { card: Card; value?: string | null; set: (id: string | null) => void }) {
  const [open, show] = useState(false);
  const options = new Map<string, string>();
  for (const field of card.fields) {
    const ids = new Set([...(field.accepted?.evidence_ids ?? []), ...(field.proposed?.evidence_ids ?? []), ...(field.evidence_ids ?? [])]);
    Array.from(ids).forEach((id, i) => options.set(id, fieldName(field.field) + (ids.size > 1 ? " · " + (i + 1) : "")));
    field.thread_groups?.forEach((g, index) => {
      const label = "Группа " + groupLabel(g, index);
      options.set(g.evidence_id, label);
      if (value && value === g.surface_evidence_id) options.set(value, label + " · поверхность");
    });
  }
  if (value && !options.has(value)) options.set(value, "Выделенная область");
  return <div className="eng-source">
    <label>Фрагмент чертежа
      <select value={value ?? ""} onChange={(e) => set(e.target.value || null)}>
        <option value="">Не привязан</option>
        {Array.from(options, ([id, label]) => <option value={id} key={id}>{label}</option>)}
      </select>
    </label>
    {value && <a className="link" href={scan(value)} target="_blank" rel="noopener noreferrer">Открыть</a>}
    <button className="link" type="button" onClick={() => show(true)}>Выделить на чертеже</button>
    {open && <Region card={card} close={() => show(false)} apply={set} />}
  </div>;
}

function StockFields({ value, set }: { value: Stock | null; set: (blank: Stock | null) => void }) {
  function shape(next: Stock["shape"] | "") {
    if (value && !window.confirm("Сменить вид заготовки и очистить её размеры?")) return;
    set(next ? { shape: next, material: value?.material ?? "", source: value?.source ?? "",
      density_kg_m3: value?.density_kg_m3 ?? null } : null);
  }
  return <div className="eng-fields">
    <div className="eng-grid">
      <label>Вид заготовки
        <select data-eng="blank" value={value?.shape ?? ""} onChange={(e) => shape(e.target.value as Stock["shape"] | "")}>
          <option value="">Не задана</option>
          {Object.entries(shapes).map(([id, title]) => <option key={id} value={id}>{title}</option>)}
        </select>
      </label>
      {value && <>
        <Field label="Материал" type="text" max={100} value={value.material} set={(material) => set({ ...value, material })} />
        <Field label="Плотность, кг/м³" value={value.density_kg_m3} placeholder="Не задана"
          set={(v) => set({ ...value, density_kg_m3: v || null })} />
      </>}
    </div>
    {value && <>
      {dimensions[value.shape].length ? <div className="eng-grid">
        {dimensions[value.shape].map((key) => <Field key={key} label={axisName(key) + ", мм"} value={value[key]}
          placeholder="По поверхностям" set={(size) => set({ ...value, [key]: size || null })} />)}
      </div> : <Field label="Объём, см³" value={value.volume_cm3} set={(v) => set({ ...value, volume_cm3: v || null })} />}
      <Source label="Источник данных заготовки" value={value.source} set={(source) => set({ ...value, source })} />
    </>}
  </div>;
}

function SurfaceFields({ row, card, change, used }: {
  row: Surface; card: Card; change: Change<Surface>; used: boolean;
}) {
  return <div className="eng-fields">
    <div className="eng-grid">
      <Field label="Название поверхности" type="text" max={120} value={row.name} set={(name) => change({ name })} />
      <label>Вид поверхности<select value={row.kind} disabled={used} onChange={(e) => {
        const kind = e.target.value as Surface["kind"];
        change({ kind, axis: directions[kind][0] });
      }}>
        {Object.entries(kinds).map(([v, name]) => <option key={v} value={v}>{name}</option>)}
      </select></label>
      <label>Размер заготовки<select value={row.axis} onChange={(e) => change({ axis: e.target.value as Surface["axis"] })}>
        {directions[row.kind].map((v) => <option key={v} value={v}>{axes[v]}</option>)}
      </select></label>
    </div>
    <div className="eng-grid">
      <Field label="Готовый размер, мм" value={row.nominal_mm} set={(nominal_mm) => change({ nominal_mm })} />
      <Field label="Нижнее отклонение, мм" value={row.lower_mm} placeholder="Не задано" set={(v) => change({ lower_mm: v || null })} />
      <Field label="Верхнее отклонение, мм" value={row.upper_mm} placeholder="Не задано" set={(v) => change({ upper_mm: v || null })} />
    </div>
    {!limits(row) && <small className="eng-warn">{row.lower_mm == null && row.upper_mm == null ?
      "Допуск не задан. Для расчёта припуска нужны оба отклонения." :
      "Проверьте оба отклонения или оставьте оба поля пустыми."}</small>}
    {row.axis === "local" && <small>Местный размер не влияет на габариты заготовки.</small>}
    {used && <small>Чтобы сменить вид поверхности или удалить её, сначала снимите привязку в переходах.</small>}
    <Source label="Источник размера" value={row.source} set={(source) => change({ source })} />
    <DrawingField card={card} value={row.evidence_id} set={(evidence_id) => change({ evidence_id })} />
  </div>;
}

function AllowanceFields({ row, surface, change, book }: {
  row: Allowance; surface: Surface; change: Change<Allowance>; book?: string | null;
}) {
  const basis = row.analytic;
  const plane = surface.kind === "plane";
  return <div className="eng-fields">
    <div className="eng-grid">
      <label>Способ расчёта<select value={basis ? "analytic" : "fixed"} onChange={(e) =>
        change(e.target.value === "fixed" ? { per_side_mm: "", analytic: null } : {
          per_side_mm: null, analytic: { rz_um: "", defect_um: "", deviation_um: "", setup_um: "", method: plane ? "plane" : "rotation" },
        })}>
        <option value="fixed">По нормативу</option><option value="analytic">Расчёт по Rz</option>
      </select></label>
      {basis ? <label>Схема установки<select value={basis.method} disabled={plane} onChange={(e) => {
        const method = e.target.value as typeof basis.method;
        change({ analytic: { ...basis, method, setup_um: method === "centres" ? "0" : "" } });
      }}>
        {plane ? <option value="plane">Плоскость</option> : <>
          <option value="rotation">Поверхность вращения</option><option value="centres">В центрах</option>
        </>}
      </select></label> :
        <Field label="Припуск на сторону, мм" value={row.per_side_mm} set={(per_side_mm) => change({ per_side_mm })} />}
    </div>
    {basis && <>
      <div className="eng-grid">
        <Field label="Шероховатость Rz, мкм" value={basis.rz_um} set={(rz_um) => change({ analytic: { ...basis, rz_um } })} />
        <Field label="Дефектный слой, мкм" value={basis.defect_um} set={(defect_um) => change({ analytic: { ...basis, defect_um } })} />
        <Field label="Отклонение, мкм" value={basis.deviation_um} set={(deviation_um) => change({ analytic: { ...basis, deviation_um } })} />
        {basis.method === "centres" ? <small>В центрах погрешность установки равна 0 мкм.</small> :
          <Field label="Погрешность установки, мкм" value={basis.setup_um} set={(setup_um) => change({ analytic: { ...basis, setup_um } })} />}
      </div>
      <small>Составляющие минимального припуска на сторону задайте в микрометрах. 1 000 мкм = 1 мм.</small>
      <Book id={book} numbers={[62, 89]} />
    </>}
    <div className="eng-grid">
      <Field label="До перехода · нижнее отклонение, мм" value={row.lower_mm} set={(lower_mm) => change({ lower_mm })} />
      <Field label="До перехода · верхнее отклонение, мм" value={row.upper_mm} set={(upper_mm) => change({ upper_mm })} />
    </div>
    <Source label="Источник припуска и отклонений" value={row.source} set={(source) => change({ source })} />
  </div>;
}

function ModeFields({ row, method, change, book }: {
  row: Mode; method: Method; change: Change<Mode>; book?: string | null;
}) {
  const grinding = method === "grinding";
  const diameter = method === "turning" ? "Диаметр Dmax" : method === "milling" ? "Диаметр фрезы" :
    method === "drilling" ? "Диаметр сверла" : grinding ? "Диаметр круга" : "Диаметр";
  return <div className="eng-fields">
    <div className="eng-grid">
      <Field label={diameter + ", мм"} value={row.diameter_mm} set={(diameter_mm) => change({ diameter_mm })} />
      <Field label="Рабочая длина, мм" value={row.length_mm} set={(length_mm) => change({ length_mm })} />
      <Field label="Врезание, мм" value={row.approach_mm} set={(approach_mm) => change({ approach_mm })} />
      <Field label="Перебег, мм" value={row.overrun_mm} set={(overrun_mm) => change({ overrun_mm })} />
      <Field label={method === "drilling" || method === "tapping" ? "Число отверстий" : "Число проходов"} type="numeric"
        value={row.count || ""} max={5} set={(v) => change({ count: Number(v) })} />
      <Field label={grinding ? "Скорость круга, м/мин" : "Скорость, м/мин"}
        value={row.speed_m_min} set={(speed_m_min) => change({ speed_m_min })} />
      {method === "milling" ? <>
        <Field label="Подача, мм/зуб" value={row.feed_mm_tooth} set={(feed_mm_tooth) => change({ feed_mm_tooth })} />
        <Field label="Число зубьев" type="numeric" max={3} value={row.teeth || ""} set={(v) => change({ teeth: Number(v) })} />
      </> : isThread(method) ? <>
        <Field label="Шаг резьбы, мм" value={row.pitch_mm} set={(pitch_mm) => change({ pitch_mm })} />
        <Field label="Число заходов" type="numeric" max={2} value={row.starts || ""} set={(v) => change({ starts: Number(v) })} />
        {method === "tapping" && <Field label="Обратный ход, об/мин" value={row.return_rpm} set={(return_rpm) => change({ return_rpm })} />}
      </> : grinding ? <Field label="Подача стола, мм/мин" value={row.table_feed_mm_min} set={(table_feed_mm_min) => change({ table_feed_mm_min })} /> :
        <Field label="Подача, мм/об" value={row.feed_mm_rev} set={(feed_mm_rev) => change({ feed_mm_rev })} />}
      <Field label="Принятые обороты, об/мин" value={row.selected_rpm} placeholder="Расчётные"
        set={(v) => change({ selected_rpm: v || null })} />
    </div>
    {grinding && <small>Скорость круга задайте в м/мин. 30 м/с = 1 800 м/мин.</small>}
    {isThread(method) && <small>Подача определяется по шагу и числу заходов.{method === "tapping" && " Время включает обратный ход."}</small>}
    <Source label="Источник режимов и длины хода" value={row.source} set={(source) => change({ source })} />
    <Book id={book} numbers={pages(method)} />
  </div>;
}

const toolKinds: Partial<Record<Method, Schema["CuttingToolKind"]>> = {
  turning: "turning_tool", boring: "turning_tool", thread_turning: "turning_tool", drilling: "drill", milling: "mill",
  tapping: "tap", reaming: "reamer", countersinking: "countersink", grinding: "wheel",
};

export function transitionTools(step: Step, row: Transition) {
  return step.tools.filter((t) => row.method === "manual" || t.kind === toolKinds[row.method]);
}

export function transitionMachines(step: Step) {
  const assigned = step.machine;
  const ordinary = (row: Schema["MachineMatch"]) =>
    row.status === "candidate" && (!row.eligibility || row.eligibility === "candidate");
  if (!assigned) return step.machines.filter(ordinary);
  const row = step.machines.find((m) => m.evidence_id === assigned.evidence_id);
  if (!row) return [];
  if (ordinary(assigned) && ordinary(row)) return [row];
  // Only the operation's saved assignment carries the decision for a disputed row.
  if (assigned.status === "conflict" && assigned.resolution?.trim() && assigned.model?.trim() &&
      row.status === "conflict" && row.eligibility === assigned.eligibility &&
      (row.eligibility === "candidate" || row.eligibility === "unknown")) return [assigned];
  return [];
}

function acceptsSurface(method: Method, surface: Surface) {
  if (method === "turning") return surface.kind === "outer";
  if (["drilling", "boring", "reaming", "countersinking", "tapping"].includes(method)) return surface.kind === "inner";
  return true;
}

function estimateIssue(method: Method, surface?: Surface) {
  if (!surface) return "Для оценки выберите поверхность с диаметром.";
  if (!estimates[method] || !acceptsSurface(method, surface)) return "Проверьте вид обработки и поверхность.";
  const d = Number(surface.nominal_mm);
  if (method === "thread_turning" && (surface.kind !== "outer" || d < 32 || d > 120)) {
    return "Оценка доступна для наружной резьбы на валу Ø32–120 мм.";
  }
  if (method === "tapping" && (d < 10 || d > 24)) return "Для метчика допустим диаметр резьбы 10–24 мм.";
  return "";
}

function EstimateFields({ value, method, surface, change }: {
  value: Estimate; method: Method; surface: Surface; change: Change<Estimate>;
}) {
  return <div className="eng-fields">
    <small>{estimates[method]} · Ø{mm(surface.nominal_mm)}. Справочное время в нормы не входит.</small>
    <div className="eng-grid">
      <Field label="Длина обработки, мм" value={value.length_mm} set={(length_mm) => change({ length_mm })} />
      <Field label="Одинаковых поверхностей" type="numeric" max={5} value={value.count || ""}
        set={(v) => change({ count: Number(v) })} />
    </div>
    <Source label="Источник длины и количества" value={value.source} set={(source) => change({ source })} />
  </div>;
}

function TransitionFields({ step, row, surfaces, change, book, geometry }: {
  step: Step; row: Transition; surfaces: Surface[]; change: Change<Transition>; book?: string | null; geometry: () => void;
}) {
  const surface = surfaces.find((s) => s.id === row.surface_id);
  const manual = row.method === "manual";
  const tools = transitionTools(step, row);
  const machines = transitionMachines(step);
  const allowedSurfaces = surfaces.filter((s) => acceptsSurface(row.method, s));
  const options = [...(choices[step.kind] ?? []), "manual" as const];
  const allowance = row.allowance;
  const mode = row.mode;
  const estimate = row.estimate;
  const estimateError = row.method === "boring" && step.kind !== "turning" ?
    "Для растачивания справочная оценка применима только к токарному станку." : estimateIssue(row.method, surface);
  return <div className="eng-fields">
    <div className="eng-grid">
      <Field label="Установ" max={60} type="text" placeholder="Например, А" value={row.setup} set={(setup) => change({ setup })} />
      <label>Метод<select value={row.method} onChange={(e) => {
        if ((mode || allowance || estimate || row.manual_min || row.tool_row_id) &&
          !window.confirm("Сменить метод и очистить режим, припуск, оценку, время и выбор инструмента?")) return;
        const method = e.target.value as Method;
        change({ method, mode: null, estimate: null, allowance: null, tool_row_id: null,
          surface_id: surface && acceptsSurface(method, surface) ? surface.id : null,
          manual_min: null, manual_source: null });
      }}>{options.map((m) => <option key={m} value={m}>{methods[m]}</option>)}</select></label>
      <label>Поверхность<select data-eng="surface" value={row.surface_id ?? ""} onChange={(e) => {
        if ((allowance || estimate) && !window.confirm("Сменить поверхность и очистить припуск и оценку?")) return;
        change({ surface_id: e.target.value || null, allowance: null, estimate: null });
      }}>
        <option value="">Не выбрана</option>
        {allowedSurfaces.map((s, i) => <option key={s.id} value={s.id}>{s.name || "Поверхность " + (i + 1)} · {mm(s.nominal_mm)}</option>)}
      </select></label>
    </div>
    {!allowedSurfaces.length && !manual && <button className="link" type="button" onClick={geometry}>
      {surfaces.length ? "Добавьте поверхность подходящего вида" : "Сначала задайте готовую поверхность"}
    </button>}
    <Field label="Содержание перехода" type="text" value={row.title} set={(title) => change({ title })} />
    <div className="eng-grid">
      <label>Оборудование<select data-eng="machine" value={row.machine_evidence_id ?? ""} onChange={(e) => change({ machine_evidence_id: e.target.value || null })}>
        <option value="">Не выбрано</option>
        {machines.map((m) => <option key={m.evidence_id} value={m.evidence_id}>
          {m.resolution ? "Сверено по паспорту · " : step.machine?.evidence_id === m.evidence_id ? "Назначено · " : ""}
          {m.model || m.machine} · л. {m.page}{m.row_number && ", стр. " + m.row_number}
        </option>)}
      </select></label>
      <label>Инструмент операции<select data-eng="tool" value={row.tool_row_id ?? ""} onChange={(e) => change({ tool_row_id: e.target.value || null })}>
        <option value="">Не выбран</option>
        {tools.map((t) => <option key={t.row_id} value={t.row_id}>{t.raw_name} · стр. {t.row_number}</option>)}
      </select></label>
    </div>
    {machines[0]?.resolution && <small>Основание выбора станка · {machines[0].resolution}</small>}
    {!manual && !machines.length && <small>Проверьте ведомость и выберите станок в редакторе маршрута.</small>}
    {!manual && !tools.length && <small>Назначьте подходящий инструмент в редакторе маршрута у этой операции.</small>}
    {row.tool_row_id && <small>Повторный выбор той же позиции не увеличивает расход. Количество задаётся на операцию.</small>}
    {manual ? <div className="eng-grid">
      <Field label="Время на деталь, мин" placeholder="Не задано" value={row.manual_min} set={(v) => change({ manual_min: v || null })} />
      <Source label="Источник времени" value={row.manual_source} set={(v) => change({ manual_source: v || null })} />
    </div> : <>
      {surface && <>
        <label className="eng-toggle"><input data-eng="allowance" type="checkbox" checked={!!allowance} disabled={!allowance && !limits(surface)} onChange={(e) =>
          change({ allowance: e.target.checked ? { per_side_mm: "", lower_mm: "", upper_mm: "", source: "" } : null })} />Припуск до перехода</label>
        {!limits(surface) && <small className="eng-warn">Допуск не задан. Уточните отклонения у поверхности{allowance ? " или снимите припуск" : ""}.</small>}
        {allowance && limits(surface) && <AllowanceFields row={allowance} surface={surface} book={book}
          change={(patch) => change({ allowance: { ...allowance, ...patch } })} />}
        {allowance && isThread(row.method) && <small>Проверьте размер поверхности. Диаметр резьбы и отверстия под резьбу различаются.</small>}
      </>}
      <label className="eng-toggle"><input data-eng="mode" type="checkbox" checked={!!mode} onChange={(e) => {
        if (estimate && !window.confirm("Перейти к расчёту по режимам и очистить укрупнённую оценку?")) return;
        change({ mode: e.target.checked ? defaultMode() : null, estimate: null });
      }} />Режимы и основное время</label>
      {mode && <ModeFields row={mode} method={row.method} book={book}
        change={(patch) => change({ mode: { ...mode, ...patch } })} />}
      {!mode && estimates[row.method] && <>
        <label className="eng-toggle"><input type="checkbox" checked={!!estimate} disabled={!estimate && !!estimateError}
          onChange={(e) => change({ estimate: e.target.checked ? { length_mm: "", count: 0, source: "" } : null })} />
          Укрупнённая оценка
        </label>
        {estimateError && <small>{estimateError}</small>}
        {estimate && surface && !estimateError && <EstimateFields value={estimate} method={row.method} surface={surface}
          change={(patch) => change({ estimate: { ...estimate, ...patch } })} />}
      </>}
    </>}
  </div>;
}

const signed = (v: string) => /^-?(?:0|[1-9]\d{0,5})(?:\.\d{1,6})?$/.test(v);
const measure = (v?: string | null, zero = false) => !!v && !v.startsWith("-") && signed(v) && (zero || Number(v) > 0);
const cited = (source?: string | null) => !!source && source.trim().length >= 3;
const limits = (r: Surface | Allowance) => r.lower_mm != null && r.upper_mm != null &&
  signed(r.lower_mm) && signed(r.upper_mm) && Number(r.lower_mm) <= Number(r.upper_mm);

function invalidTransition(t: Transition, surface?: Surface) {
  if (!t.title.trim() || !t.setup.trim()) return "Заполните установ и содержание перехода.";
  if (t.method === "manual") {
    if ((t.manual_min || t.manual_source) && (!measure(t.manual_min) || !cited(t.manual_source))) {
      return "Укажите время больше нуля и его источник или очистите оба поля.";
    }
    return "";
  }
  const a = t.allowance;
  if (a) {
    if (!surface || !limits(surface)) return "Задайте отклонения поверхности или снимите припуск.";
    if (!limits(a) || !cited(a.source)) return "Проверьте оба отклонения до перехода и источник припуска.";
    const b = a.analytic;
    if (b && ![b.rz_um, b.defect_um, b.deviation_um, b.setup_um].every((v) => measure(v, true))) {
      return "Заполните все составляющие припуска в мкм. При отсутствии укажите 0.";
    }
    if (!b && !measure(a.per_side_mm)) return "Укажите положительный припуск на сторону.";
  }
  if (t.estimate) {
    const invalid = estimateIssue(t.method, surface);
    if (invalid) return invalid;
    if (!measure(t.estimate.length_mm) || t.estimate.count < 1 || t.estimate.count > 10000 || !cited(t.estimate.source)) {
      return "Для оценки укажите положительную длину, количество от 1 до 10 000 и источник.";
    }
  }
  const m = t.mode;
  if (!m) return "";
  if (!measure(m.diameter_mm) || !measure(m.length_mm) || !measure(m.speed_m_min)) return "Укажите диаметр, длину и скорость больше нуля.";
  if (!measure(m.approach_mm, true) || !measure(m.overrun_mm, true)) return "Заполните врезание и перебег. При отсутствии укажите 0.";
  if (m.count < 1 || m.count > 10000) return "Число проходов или отверстий от 1 до 10 000.";
  if (!cited(m.source)) return "Укажите источник режимов и длины хода.";
  if (m.selected_rpm && !measure(m.selected_rpm)) return "Проверьте принятые обороты.";
  if (isThread(t.method)) {
    if (!measure(m.pitch_mm) || !m.starts || m.starts > 20) return "Проверьте шаг и число заходов от 1 до 20.";
    if (t.method === "tapping" && !measure(m.return_rpm)) return "Укажите обороты обратного хода.";
  } else if (t.method === "milling") {
    if (!measure(m.feed_mm_tooth) || !m.teeth || m.teeth > 500) return "Проверьте подачу на зуб и число зубьев от 1 до 500.";
  } else if (!measure(t.method === "grinding" ? m.table_feed_mm_min : m.feed_mm_rev)) return "Укажите подачу больше нуля.";
  return "";
}

function problem(inputs: Inputs, steps: Step[]) {
  const { blank, surfaces, operations } = inputs;
  if (blank) {
    if (!blank.material.trim() || !cited(blank.source)) {
      return { tab: "geometry", text: "Укажите материал и источник заготовки." };
    }
    if (blank.density_kg_m3 != null && !measure(blank.density_kg_m3)) {
      return { tab: "geometry", text: "Укажите плотность больше нуля или оставьте поле пустым." };
    }
    if (dimensions[blank.shape].some((key) => blank[key] != null && !measure(blank[key])) ||
        (blank.volume_cm3 != null && !measure(blank.volume_cm3))) {
      return { tab: "geometry", text: "Проверьте размеры или объём заготовки." };
    }
  }
  for (const [i, s] of surfaces.entries()) {
    if (!s.name.trim() || !cited(s.source) || !measure(s.nominal_mm)) {
      return { tab: "geometry", row: s.id, text: "Поверхность " + (i + 1) + ". Проверьте название, размер и источник." };
    }
    if ((s.lower_mm != null || s.upper_mm != null) && (!limits(s) || Number(s.nominal_mm) + Number(s.lower_mm) <= 0)) {
      return { tab: "geometry", row: s.id, text: "Поверхность " + (i + 1) + ". Проверьте оба отклонения или очистите оба поля." };
    }
  }
  for (const [i, op] of operations.entries()) {
    for (const [j, t] of op.transitions.entries()) {
      const error = invalidTransition(t, surfaces.find((s) => s.id === t.surface_id));
      if (error) return { tab: op.id, row: t.id, text: "Операция " + steps[i].number + " · переход " + (j + 1) + ". " + error };
    }
  }
}

function Geometry({ card, inputs, update, active, jump, result, book }: {
  card: Card; inputs: Inputs; update: Change<Inputs>; active?: string; jump: (to: Location) => void; result?: Study | null;
  book?: string | null;
}) {
  const { surfaces, operations } = inputs;
  function add() {
    const next = surfaceFor("outer");
    update({ surfaces: [...surfaces, next] });
    jump({ tab: "geometry", row: next.id });
  }
  const used = new Set(operations.flatMap((op) => op.transitions.map((t) => t.surface_id)));
  return <>
    <h3>Заготовка</h3>
    <StockFields value={inputs.blank ?? null} set={(blank) => update({ blank })} />
    {result?.blank && <div className="eng-preview">
      <b>Масса · {result.blank.mass_kg ? formatValue(result.blank.mass_kg) + " кг" : "Нет данных"}</b>
      <Protocol lines={result.blank.lines} />
    </div>}
    <div className="review-between eng-section">
      <h3>Поверхности · {surfaces.length}</h3>
      <button data-eng="add-surface" className="link" type="button" disabled={surfaces.length >= 100} onClick={add}>
        <Icon name="review-plus" />Добавить поверхность
      </button>
    </div>
    {!surfaces.length && <small>Сначала задайте готовые размеры. Переходы свяжут их с размерами заготовки.</small>}
    {surfaces.map((s, i) => {
      const open = active === s.id;
      const computed = result?.surfaces.find((row) => row.id === s.id);
      return <div key={s.id} data-row={s.id} className="eng-card">
        <div className="eng-heading">
          <button type="button" className="eng-open" aria-expanded={open}
            onClick={() => jump({ tab: "geometry", row: open ? undefined : s.id })}>
            <b>{i + 1}. {s.name || "Новая поверхность"}</b>
            <span>{computed?.initial_mm != null && limits(s) && formatValue(computed.initial_mm) + " → "}
              {s.nominal_mm ? mm(s.nominal_mm) : kinds[s.kind]}{!limits(s) && " · Допуск не задан"}</span>
            <Icon name="chevron-down1" />
          </button>
          <button type="button" className="eng-icon" disabled={used.has(s.id)} title="Удалить поверхность"
            aria-label={"Удалить поверхность " + (i + 1)} onClick={() => {
              if (!window.confirm("Удалить поверхность " + (i + 1) + "?")) return;
              update({ surfaces: surfaces.filter((v) => v.id !== s.id) });
            }}><Icon name="x" /></button>
        </div>
        {open && <>
          <SurfaceFields card={card} row={s} used={used.has(s.id)}
            change={(patch) => update({ surfaces: surfaces.map((v) => v.id === s.id ? { ...s, ...patch } : v) })} />
          {computed?.total_per_side_mm != null && limits(s) && <div className="eng-preview">
            <b>Суммарный припуск на сторону · {mm(computed.total_per_side_mm)}</b>
            <Protocol lines={computed.lines}><Book id={book} numbers={allowancePages} /></Protocol>
          </div>}
        </>}
      </div>;
    })}
  </>;
}

function OperationFields({ step, op, inputs, set, jump, active, computed, book }: {
  step: Step; op: Operation; inputs: Inputs; set: Change<Operation>; jump: (to: Location) => void; active?: string;
  computed?: Study["operations"][number]; book?: string | null;
}) {
  const rows = op.transitions;
  const count = inputs.operations.reduce((total, entry) => total + entry.transitions.length, 0);
  const full = count >= 240 || rows.length >= 40;
  function add() {
    const t = rowFor(choices[step.kind]?.[0] ?? "manual");
    set({ transitions: [...rows, t] });
    jump({ tab: op.id, row: t.id });
  }
  function move(i: number, offset: number) {
    const next = [...rows];
    const [entry] = next.splice(i, 1);
    next.splice(i + offset, 0, entry);
    set({ transitions: next });
  }
  return <>
    <div className="review-between">
      <h3>{step.number} · {step.title}</h3>
      {computed && <b>Т₀ · {minutes(computed.basic_min)}</b>}
    </div>
    <div className="eng-grid">
      <Field label="Цех" type="text" max={60} value={op.shop} set={(shop) => set({ shop })} />
      <Field label="Участок" type="text" max={60} value={op.station} set={(station) => set({ station })} />
      <Field label="Код операции" type="text" max={60} value={op.code} set={(code) => set({ code })} />
    </div>
    <div className="review-between eng-section">
      <h3>Переходы · {rows.length}</h3>
      <button data-eng="add-transition" type="button" className="link" onClick={add} disabled={full}><Icon name="review-plus" />Добавить переход</button>
    </div>
    {step.calculation && <p className="eng-warn">После сохранения переходов их суммарное время заменит прежний расчёт операции.</p>}
    {full && <small>Предел — 40 переходов в операции и 240 во всём маршруте.</small>}
    {rows.map((t, i) => {
      const open = active === t.id;
      const result = computed?.transitions.find((v) => v.id === t.id);
      const surface = inputs.surfaces.find((s) => s.id === t.surface_id);
      return <div className="eng-card" key={t.id} data-row={t.id}>
        <div className="eng-heading">
          <button type="button" className="eng-open" aria-expanded={open}
            onClick={() => jump({ tab: op.id, row: open ? undefined : t.id })}>
            <b>{i + 1}. {t.setup && t.setup + " · "}{t.title || methods[t.method]}</b>
            <span>{result ? transitionTime(result) : surface?.name || "—"}</span><Icon name="chevron-down1" />
          </button>
          {[-1, 1].map((n) => <button type="button" className={"eng-icon" + (n < 0 ? " up" : "")} key={n}
            disabled={!rows[i + n]} aria-label={"Переместить переход " + (i + 1) + (n < 0 ? " вверх" : " вниз")}
            onClick={() => move(i, n)}><Icon name="chevron-down1" /></button>)}
          <button type="button" className="eng-icon" aria-label={"Удалить переход " + (i + 1)} onClick={() => {
            if (window.confirm("Удалить переход " + (i + 1) + "?")) set({ transitions: rows.filter((entry) => entry.id !== t.id) });
          }}><Icon name="x" /></button>
        </div>
        {open && <>
          {result && <TransitionResult row={t} result={result} surface={surface} handbookId={book} />}
          <TransitionFields step={step} row={t} surfaces={inputs.surfaces} geometry={() => jump({ tab: "geometry" })} book={book}
            change={(patch) => set({ transitions: rows.map((row) => t.id === row.id ? { ...row, ...patch } : row) })} />
        </>}
      </div>;
    })}
    {!!rows.length && !full && <button className="link" type="button" onClick={add}>+ Ещё переход</button>}
  </>;
}

function initialInputs(plan: Plan): Inputs {
  const saved = plan.engineering?.inputs;
  return {
    blank: saved?.blank ?? null, surfaces: saved?.surfaces ?? [],
    operations: plan.operations.map((step) => saved?.operations.find((op) => op.id === step.id) ??
      step.transition_basis ?? { id: step.id, shop: "", station: "", code: "", transitions: [] }),
  };
}

function matching(result: Study, inputs: Inputs) {
  return inputs.operations.length === result.operations.length && inputs.operations.every((op, i) => {
    const saved = result.operations[i];
    return op.id === saved.id && op.transitions.length === saved.transitions.length &&
      op.transitions.every((t, j) => saved.transitions[j].id === t.id);
  }) && inputs.surfaces.length === result.surfaces.length &&
    inputs.surfaces.every((s) => result.surfaces.some((r) => r.id === s.id));
}

function EstimateReview({ result, plan, jump }: {
  result: Study; plan: Plan; jump: (to: Location) => void;
}) {
  const rows = result.operations.flatMap((op, i) => op.transitions.flatMap((t, j) => {
    if (!t.estimate) return [];
    const move = result.inputs.operations[i].transitions[j];
    return [<button type="button" className="link" key={t.id} onClick={() => jump({ tab: op.id, row: t.id })}>
      <span>{plan.operations[i].number} · {move.title}</span><b>≈ {minutes(t.estimate.time_min)}</b>
    </button>];
  }));
  if (!rows.length) return null;
  return <details className="eng-estimate-review" open={rows.length <= 5}>
    <summary>Укрупнённые оценки · {rows.length} из {result.operations.reduce((n, op) => n + op.transitions.length, 0)}</summary>
    <small>Выберите переход, чтобы проверить формулу. Оценки не входят в нормы времени.</small>
    {rows}
  </details>;
}

// A route issue identifies a row but has no control ID. Unknown messages still
// open that exact row. Never insert document text or row IDs in CSS selectors.
const issueControls: [RegExp, string][] = [
  [/фрагмент чертежа/i, ".eng-source select"],
  [/отклонени/i, 'input[aria-label^="Нижнее отклонение"]'],
  [/время ручного/i, 'input[aria-label^="Время на деталь"]'],
  [/фактический установ/i, 'input[aria-label="Установ"]'],
  [/добавьте переходы|нужен переход/i, '[data-eng="add-transition"]'],
  [/добавьте поверхность/i, '[data-eng="add-surface"]'],
  [/выберите обрабатываемую поверхность/i, '[data-eng="surface"]'],
  [/станок перехода/i, '[data-eng="machine"]'],
  [/назначенного инструмента/i, '[data-eng="tool"]'],
  [/припуск/i, '[data-eng="allowance"]'],
  [/режим обработки/i, '[data-eng="mode"]'],
  [/подачу/i, 'input[aria-label^="Подача"]'],
  [/шаг резьбы/i, 'input[aria-label^="Шаг резьбы"]'],
  [/диаметр режима/i, 'input[aria-label^="Диаметр"]'],
  [/цех, участок/i, 'input[aria-label="Цех"]'],
  [/плотность материала/i, 'input[aria-label^="Плотность"]'],
  [/объём отливки/i, 'input[aria-label^="Объём"]'],
  [/материал заготовки/i, 'input[aria-label="Материал"]'],
  [/длин[ау] заготовки/i, 'input[aria-label^="Длина"]'],
  [/диаметр отверстия заготовки/i, 'input[aria-label^="Отверстие"]'],
  [/наружный диаметр заготовки/i, 'input[aria-label^="Диаметр"]'],
  [/ширину заготовки/i, 'input[aria-label^="Ширина"]'],
  [/высоту заготовки/i, 'input[aria-label^="Высота"]'],
  [/форму заготовки|опишите заготовку/i, '[data-eng="blank"]'],
];

export function EngineeringEditor({ plan, card, start, row, issue, save, cancel }: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  const content = useRef<HTMLDivElement>(null);
  const pending = useRef<AbortController | null>(null);
  const [original] = useState(() => initialInputs(plan));
  const [inputs, setInputs] = useState(original);
  const [location, go] = useState<Location>(() => ({
    tab: start === "drawing" ? start : plan.operations.find((s) => s.id === start)?.id ?? "geometry",
    row, issue,
  }));
  const [preview, setPreview] = useState<{ body: Request; result: Study }>();
  const [busy, setBusy] = useState<"calculating" | "saving">();
  const [error, setError] = useState("");
  const dirty = inputs !== original && JSON.stringify(inputs) !== JSON.stringify(original);
  const result = preview?.result ?? (dirty ? null : plan.engineering);
  const step = plan.operations.find((s) => s.id === location.tab);
  const op = inputs.operations.find((entry) => entry.id === location.tab);
  const book = plan.calculation_handbook_id;
  const count = inputs.operations.reduce((total, entry) => total + entry.transitions.length, 0);
  const example = needsReview(inputs);
  const fromDrawing = location.tab === "drawing";
  const suggestions = useDrawingSuggestions(plan, inputs, fromDrawing);
  const menu = [
    { id: "drawing", title: "Из чертежа", info: "Подобрать переходы" },
    { id: "geometry", title: "Заготовка и поверхности", info: "Поверхностей " + inputs.surfaces.length },
    ...plan.operations.map((entry, i) => {
      const time = result?.operations.find((r) => r.id === entry.id)?.basic_min;
      return { id: entry.id, title: entry.number + " · " + entry.title,
        info: "Переходов " + inputs.operations[i].transitions.length + (time ? " · " + minutes(time) : "") };
    }),
    { id: "check", title: "Проверка", info: result ? "Замечаний " + result.issues.length : "После расчёта" },
  ];

  useEffect(() => {
    const node = dialog.current;
    node?.showModal();
    return () => { pending.current?.abort(); node?.close(); };
  }, []);

  useEffect(() => {
    dialog.current?.querySelector(".eng-menu [aria-current]")?.scrollIntoView({ block: "nearest" });
    const pane = content.current;
    if (!pane) return;
    const current = location.row
      ? Array.from(pane.querySelectorAll<HTMLElement>("[data-row]")).find((el) => el.dataset.row === location.row)
      : pane;
    if (!current) return;
    const hint = location.issue;
    const selector = hint && issueControls.find(([pattern]) => pattern.test(hint))?.[1];
    const target = selector ? current.querySelector<HTMLElement>(selector) : null;
    if (target) {
      target.focus({ preventScroll: true });
      (target.closest("label") ?? target).scrollIntoView({ block: "center" });
    } else if (current !== pane) current.scrollIntoView({ block: "start" });
  }, [location]);

  useEffect(() => {
    if (!dirty) return;
    function warn(e: BeforeUnloadEvent) { e.preventDefault(); e.returnValue = true; }
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  function discard() {
    if (busy === "saving") return;
    if (!dirty || window.confirm("Закрыть без сохранения изменений заготовки и переходов?")) cancel();
  }

  function jump(next: Location) {
    go(next);
    if (next.tab !== location.tab) content.current?.scrollTo(0, 0);
  }

  function update(patch: Partial<Inputs>) {
    pending.current?.abort();
    setBusy(undefined);
    setPreview(undefined);
    setError("");
    setInputs({ ...inputs, ...patch });
  }

  function applySuggestions() {
    if (!suggestions.draft || busy) return;
    update(suggestions.draft);
    suggestions.setPicked([]);
    jump({ tab: "check" });
    void calculate(suggestions.draft);
  }

  async function calculate(next: Inputs) {
    if (busy) return;
    const invalid = problem(next, plan.operations);
    if (invalid) {
      setError(invalid.text);
      jump(invalid);
      return;
    }
    const body: Request = { version: plan.version, equipment_version_id: plan.equipment_version_id, inputs: next };
    const request = new AbortController();
    pending.current = request;
    setError("");
    setBusy("calculating");
    try {
      const study = await json<Study>(projectPath + "/cards/" + encodeURIComponent(plan.card_id) +
        "/process-plan/engineering/preview", {
        method: "POST", signal: request.signal, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
      });
      if (request.signal.aborted) return;
      if (!matching(study, next)) {
        setError("Состав маршрута изменился. Обновите паспорт.");
        return;
      }
      setPreview({ body, result: study });
      jump({ tab: "check" });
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

  return (
    <dialog className="eng-editor panel" ref={dialog} aria-label="Заготовка и переходы"
      onCancel={(event) => { event.preventDefault(); discard(); }}>
      <header className="review-between">
        <div className="eng-task">
          <h2>Заготовка и переходы</h2>
          {location.issue && <p role="status">{location.issue}</p>}
        </div>
        <button type="button" className="eng-icon" aria-label="Закрыть редактор переходов" disabled={busy === "saving"}
          onClick={discard}><Icon name="x" /></button>
      </header>
      <div className="eng-body">
        <nav className="eng-menu" aria-label="Разделы разработки маршрута">
          {menu.map((item) => <button key={item.id} type="button" aria-current={location.tab === item.id ? "step" : undefined}
            onClick={() => jump({ tab: item.id })}><b>{item.title}</b><small>{item.info}</small></button>)}
        </nav>
        <div className="eng-content" ref={content}>
          <select className="eng-mobile" aria-label="Раздел разработки" value={location.tab} onChange={(e) => jump({ tab: e.target.value })}>
            {menu.map((item) => <option value={item.id} key={item.id}>{item.title} · {item.info}</option>)}
          </select>
          <fieldset disabled={busy === "saving"}>
            {example && location.tab !== "check" && <p className="eng-warn">В прежнем расчёте есть условные значения. Замените их данными предприятия.</p>}
            {fromDrawing && <DrawingSuggestions plan={plan} data={suggestions} methods={methods}
              manual={() => jump({ tab: "geometry" })} />}
            {location.tab === "geometry" && <Geometry card={card} inputs={inputs} update={update} jump={jump}
              active={location.row} result={result} book={book} />}
            {step && op && <OperationFields step={step} op={op} inputs={inputs} jump={jump} active={location.row}
              computed={result?.operations.find((s) => s.id === op.id)} book={book}
              set={(patch) => update({ operations: inputs.operations.map((s) => s.id === op.id ? { ...s, ...patch } : s) })} />}
            {location.tab === "check" && (result ? <>
              <h3>Результаты расчёта</h3>
              <EngineeringSummary study={result} handbookId={book} inEditor />
              <EstimateReview result={result} plan={plan} jump={jump} />
              {plan.operations.some((s, i) => s.calculation && inputs.operations[i].transitions.length > 0) &&
                <p className="eng-warn">После сохранения время переходов заменит отдельный расчёт соответствующих операций.</p>}
              {result.issues.length ? <details className="eng-check" open={result.issues.length <= 6}>
                <summary>Уточнить перед фиксацией · {result.issues.length}</summary>
                <Issues study={result} jump={jump} />
              </details> : <p>Проверка заготовки и переходов пройдена. Нормы времени проверяются отдельно.</p>}
              {plan.operations.map((entry) => <details className="eng-check" key={entry.id}>
                <summary>{entry.number} · {entry.title} · {minutes(result.operations.find((r) => r.id === entry.id)?.basic_min)}</summary>
                <TransitionList study={result} operationId={entry.id} handbookId={book} />
                <button className="link" type="button" onClick={() => jump({ tab: entry.id })}>Изменить переходы</button>
              </details>)}
            </> : <p>{busy === "calculating" ? "Проверяем размеры и время переходов…" :
              "Нажмите «Рассчитать», чтобы сверить размеры и время переходов."}</p>)}
          </fieldset>
        </div>
      </div>
      <footer>
        {error && <p className="eng-error" role="alert">{error}</p>}
        <small role="status">{fromDrawing ? suggestions.limit || "Выбрано переходов · " + suggestions.count :
          dirty ? (preview ? "Расчёт не сохранён" : "Изменения не рассчитаны") :
          "Операций " + plan.operations.length + " · Переходов " + count}</small>
        <button type="button" className="link" disabled={busy === "saving"} onClick={discard}>{dirty ? "Отмена" : "Закрыть"}</button>
        {fromDrawing ? <button className="button" type="button" disabled={!!busy || !suggestions.draft} onClick={applySuggestions}>
          Добавить и рассчитать
        </button> : preview && dirty ? <button className="button" type="button" disabled={!!busy} onClick={submit}>
          {busy === "saving" ? "Сохраняем…" : "Сохранить"}
        </button> : <button className="button" type="button" disabled={!!busy || !inputs.operations.length}
          onClick={() => calculate(inputs)}>
          {busy === "calculating" ? "Считаем…" : "Рассчитать"}
        </button>}
      </footer>
    </dialog>
  );
}
