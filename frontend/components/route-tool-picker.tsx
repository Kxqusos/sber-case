import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, json, projectPath, type Schema } from "@/lib/api";
import { formatValue } from "@/lib/review";
import { unitLabel } from "@/lib/tools";
import { toolIssue, toolNames, toolTotals } from "./operation-tools";
import type { ThreadGroups } from "./thread-groups";
import { message, useRequest } from "./requests";
import { Failure, Icon } from "./ui";
import "@/styles/route-tool-picker.css";

type Plan = Schema["ProcessPlan"];
type Preview = Schema["RouteToolPreview"];
type Suggestion = Schema["RouteToolSuggestion"];
type Tool = Schema["OperationTool"];
type Diameter = Schema["RouteToolDiameter"];
type Props = {
  review: (field: string) => void; editStep: (id: string) => void; threadGroups?: ThreadGroups;
  plan: Plan; show: (id: string) => void; close: () => void; reload: () => void;
  save: (body: Schema["RouteToolApply"]) => Promise<void>;
};

const statusLabel = {
  matched: ["Подобран", "succeeded"], choice: ["Требует выбора", "review"],
  clarify: ["Проверить условия", "review"], unavailable: ["Нет в наличии", "failed"],
  assigned: ["Уже назначен", ""], skip: ["Не требуется", ""],
};
const keyOf = (item: Pick<Suggestion, "operation_id" | "transition_id">) =>
  item.operation_id + "/" + (item.transition_id ?? "");
const fixed = (item: Suggestion) => item.status === "assigned" || item.status === "skip";

function selectedTool(item: Suggestion, choices: Map<string, string>) {
  if (fixed(item)) return;
  const id = choices.get(keyOf(item)) ?? (item.status === "matched" ? item.selected_row_id : null);
  return item.candidates.find((tool) => tool.row_id === id && tool.status === "candidate");
}

/** An assigned row supplies every transition of that operation, even across a manual and a new pick. */
function summarize(plan: Plan, items: Suggestion[], choices: Map<string, string>) {
  const totals = toolTotals(plan.operations);
  const taken = new Map(plan.operations.map((step) => [step.id, new Set(step.tools.map((row) => row.row_id))]));
  const selections: Schema["RouteToolSelection"][] = [];
  const selected = new Map<string, Tool>();
  for (const item of items) {
    const row = selectedTool(item, choices);
    if (!row) continue;
    const { operation_id, transition_id } = item;
    const { row_id, unit, quantity } = row;
    const used = taken.get(operation_id)!;
    if (!used.has(row_id)) {
      used.add(row_id);
      totals.set(row_id, (totals.get(row_id) ?? 0n) + BigInt(quantity));
    }
    selected.set(row_id, row);
    selections.push({ operation_id, transition_id, row_id, unit, quantity });
  }
  const short = [...selected.values()].find((tool) => toolIssue(tool, totals.get(tool.row_id) ?? 0n));
  const issue = short ? "Строка " + short.row_number + ". " + toolIssue(short, totals.get(short.row_id) ?? 0n) :
    [...taken.values()].some((rows) => rows.size > 20) ? "На одну операцию можно назначить до 20 позиций." : "";
  return { selections, totals, issue };
}

function ToolRow({ item, selected, pick, show, totals, diameter, draft, change, update, loading, resolve }: {
  resolve: (item: Suggestion) => void;
  item: Suggestion; selected?: Tool; pick: (id: string) => void;
  show: Props["show"]; totals: Map<string, bigint>;
  diameter?: string; draft?: string; change: (value: string) => void;
  update: (value: string) => void; loading: boolean;
}) {
  const hasOptions = !fixed(item) && item.candidates.some((tool) => tool.status === "candidate");
  const title = item.number + " · " + (item.transition_title || item.title);
  const issue = selected && toolIssue(selected, totals.get(selected.row_id) ?? 0n);
  const mm = (draft ?? "").trim().replace(",", ".");
  const invalid = !!mm && (!/^(?:0|[1-9][0-9]{0,4})(?:\.[0-9]{1,5})?$/.test(mm) || Number(mm) <= 0);
  const status = issue ? ["Не хватает", "failed"] : selected && selected.row_id !== item.selected_row_id
    ? ["Выбран", "succeeded"] : statusLabel[!selected && item.status === "matched" ? "choice" : item.status];
  return <article className="auto-tool-row">
    <div>
      <div className="auto-tool-line">
        <strong>{item.kind ? toolNames[item.kind] : "Операция " + item.number}
          {item.diameter_mm && " Ø" + formatValue(item.diameter_mm, "mm")}</strong>
        <span className={"badge " + status[1]}>{item.status === "clarify" && item.can_set_diameter && !diameter ?
          "Нужен диаметр" : status[0]}</span>
      </div>
      <div>{title}</div>
      <small>{item.reason}</small>
      {item.status === "clarify" && !item.can_set_diameter && !hasOptions &&
        <button type="button" className="link" disabled={loading} onClick={() => resolve(item)}>
          {item.kind === "tap" ? "Сверить резьбу на чертеже" : "Открыть инструмент операции " + item.number}
        </button>}
    </div>
    {(item.can_set_diameter || !!item.candidates.length) && <div>
      {item.can_set_diameter && <form className="auto-tool-diameter" onSubmit={(event) => {
        event.preventDefault();
        if (!loading && !invalid && draft !== undefined) update(mm);
      }}>
        <label>Ø инструмента, мм
          <input inputMode="decimal" maxLength={11} placeholder="Диаметр" readOnly={loading}
            aria-label={"Ø инструмента, мм · " + title} aria-invalid={invalid}
            value={draft ?? diameter?.replace(".", ",") ?? ""} onChange={(e) => change(e.target.value)} />
        </label>
        {draft !== undefined ? <>
          <button type="submit" className="link" disabled={invalid || loading}>{mm ? "Показать" : "Очистить"}</button>
          <button type="button" className="link" onClick={() => change(diameter ?? "")}>Отменить</button>
        </> : diameter && <button type="button" className="link" disabled={loading} onClick={() => update("")}>Очистить</button>}
        {invalid && <small role="alert">Укажите положительный диаметр, до пяти знаков до и после запятой.</small>}
      </form>}
      {hasOptions && <select aria-label={"Инструмент · " + title} value={selected?.row_id ?? ""}
        disabled={loading || draft !== undefined}
        onChange={(event) => pick(event.target.value)}>
        <option value="">Не назначать</option>
        {item.candidates.map((tool) => <option key={tool.row_id} value={tool.row_id} disabled={tool.status !== "candidate"}>
          №{tool.row_number} · {tool.raw_name} · {formatValue(tool.available)} {unitLabel(tool.unit)}
          {tool.status === "shortage" ? " · Не хватает" : tool.status === "clarify" ? " · Уточнить" : ""}
        </option>)}
      </select>}
      {selected && <>
        <div className="auto-tool-line">
          <button type="button" className="link" onClick={() => show(selected.evidence_id)}>Строка {selected.row_number}</button>
          <span>На операцию {selected.quantity} {unitLabel(selected.unit)}</span>
          <b>На маршрут {String(totals.get(selected.row_id))} из {formatValue(selected.available)} {unitLabel(selected.unit)}</b>
        </div>
        {issue && <small role="alert">{issue}</small>}
      </>}
      {!!item.candidates.length && <details>
        <summary>{hasOptions ? "Сравнить позиции" : "Складские позиции"} · {item.candidates.length}</summary>
        {item.candidates.map((tool) => <div className="auto-tool-source" key={tool.row_id}>
          <div className="auto-tool-line">
            <button type="button" className="link" onClick={() => show(tool.evidence_id)}>Строка {tool.row_number}</button>
            {tool.drawing_evidence_id && <button type="button" className="link"
              onClick={() => show(tool.drawing_evidence_id!)}>Выноска</button>}
            <span>Остаток {formatValue(tool.available)} {unitLabel(tool.unit)}</span>
          </div>
          {tool.raw_name}
          <small>{tool.notes.join(" ")}</small>
        </div>)}
      </details>}
    </div>}
  </article>;
}

export function RouteToolPicker({ plan, show, close, reload, save, review, editStep, threadGroups }: Props) {
  const ref = useRef<HTMLDialogElement>(null);
  const [quantity, setQuantity] = useState("1");
  const [unit, setUnit] = useState<Schema["Unit"]>("pcs");
  const [models, setModels] = useState(false);
  const [choices, setChoices] = useState(new Map<string, string>());
  const [diameters, setDiameters] = useState(new Map<string, Diameter>());
  const [drafts, setDrafts] = useState(new Map<string, string>());
  // Keep the list mounted during a diameter lookup to preserve focus and scroll position.
  const [previous, setPrevious] = useState<Preview>();
  const [all, setAll] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [stale, setStale] = useState(false);
  const valid = /^[1-9][0-9]{0,14}$/.test(quantity);

  useEffect(() => {
    const node = ref.current;
    node?.showModal();
    return () => node?.close();
  }, []);

  const load = useCallback(async (signal: AbortSignal) => {
    if (!valid) return null;
    const body: Schema["RouteToolQuery"] = {
      version: plan.version, equipment_version_id: plan.equipment_version_id, quantity, unit, use_models: models,
      diameters: [...diameters.values()],
    };
    try {
      const result = await json<Preview>(projectPath + "/cards/" + encodeURIComponent(plan.card_id) +
        "/process-plan/tools/suggestions", {
        method: "POST", headers: { "Content-Type": "application/json" }, signal, body: JSON.stringify(body),
      });
      if (result.version !== plan.version || result.catalog_snapshot_id !== plan.catalog_snapshot_id ||
          result.equipment_version_id !== plan.equipment_version_id ||
          result.items.some((item) => !plan.operations.some((step) => step.id === item.operation_id))) return "stale";
      return result;
    } catch (reason) {
      if (reason instanceof ApiError && [403, 404, 409].includes(reason.status)) return "stale";
      throw reason;
    }
  }, [plan, quantity, unit, valid, models, diameters]);
  const { value, error: loadError, retry } = useRequest(load, 220);
  const outdated = stale || value === "stale";
  const data = !outdated && valid && !loadError ? value ?? previous : null;
  const loading = !value && !loadError;
  const items = data?.items ?? [];
  const active = items.filter((item) => !fixed(item));
  const visible = all || !active.length ? items : active;
  const { selections, totals, issue } = summarize(plan, items, choices);
  const canSave = !!data && !loading && !drafts.size && selections.length > 0 && !saving && !issue;

  function editDiameter(item: Suggestion, value: string) {
    const key = keyOf(item);
    const next = new Map(drafts);
    if (value.replace(",", ".") === (diameters.get(key)?.diameter_mm ?? "")) next.delete(key);
    else next.set(key, value);
    setDrafts(next);
  }

  function updateDiameter(item: Suggestion, value: string) {
    if (!data || loading) return;
    const key = keyOf(item);
    const next = new Map(diameters);
    if (value) next.set(key, { operation_id: item.operation_id, transition_id: item.transition_id, diameter_mm: value });
    else next.delete(key);
    setPrevious(data);
    setDiameters(next);
    setChoices((prev) => { const changed = new Map(prev); changed.delete(key); return changed; });
    setDrafts((prev) => { const changed = new Map(prev); changed.delete(key); return changed; });
    setModels(false);
    setError("");
  }

  async function apply() {
    if (!canSave || !data) return;
    setSaving(true);
    setError("");
    try {
      await save({ version: data.version, equipment_version_id: data.equipment_version_id,
        diameters: selections.flatMap((item) => diameters.get(keyOf(item)) ?? []),
        catalog_snapshot_id: data.catalog_snapshot_id, confirmed: true, selections });
      close();
    } catch (reason) {
      if (reason instanceof ApiError && [403, 404, 409, 412].includes(reason.status)) setStale(true);
      else setError(message(reason));
    } finally { setSaving(false); }
  }

  return <dialog className="panel auto-tools" ref={ref} aria-labelledby="auto-tools-title"
    onCancel={(event) => { event.preventDefault(); if (!saving) close(); }}>
    <header className="review-between">
      <h2 id="auto-tools-title">Автоподбор инструмента</h2>
      <button type="button" aria-label="Закрыть автоподбор" onClick={close} disabled={saving}><Icon name="x" /></button>
    </header>
    <div className="auto-tool-body">
      <fieldset disabled={saving || outdated}>
        <div className="auto-tool-settings">
          <label>На новую позицию
            <input maxLength={15} inputMode="numeric" aria-invalid={!valid} value={quantity}
              onChange={(e) => { setQuantity(e.target.value); setPrevious(undefined); setModels(false); setError(""); }} />
          </label>
          <select aria-label="Единица инструмента" value={unit}
            onChange={(e) => { setUnit(e.target.value as Schema["Unit"]); setPrevious(undefined); setModels(false); setError(""); }}>
            <option value="pcs">шт.</option><option value="set">компл.</option>
          </select>
          <button type="button" className="link" disabled={!valid || (!value && !loadError)}
            onClick={() => { setPrevious(undefined); setModels(!models); }}>{models ? "Подобрать по правилам" : "Уточнить с локальными моделями"}</button>
        </div>
        {outdated ? <p role="alert">Маршрут или права изменились. Обновите паспорт.</p> :
          !valid ? <p role="alert">Укажите целое количество больше нуля.</p> :
          loadError ? <Failure error={loadError} retry={retry} /> :
          !data ? <p role="status" className="notice">{models ? "Сравниваем позиции с помощью локальных моделей…" : "Проверяем склад…"}</p> :
          <>
            <div className="review-between">
              <small>Версия {data.version} · Склад на {data.as_of.split("-").reverse().join(".")} · Без бронирования</small>
              {active.length > 0 && items.length > active.length && <button type="button" className="link"
                onClick={() => setAll(!all)}>{all ? "Только к подбору · " + active.length : "Показать все · " + items.length}</button>}
            </div>
            {!!data.models.length && <small>{data.models.join(", ")}</small>}
            {data.warnings.map((w, i) => <p key={i} className="auto-tool-warning">{w}</p>)}
            {!active.length && <p>Новых назначений для этого маршрута нет.</p>}
            {visible.map((item) => <ToolRow key={keyOf(item)} item={item} show={show} totals={totals}
              resolve={(step) => {
                if ((choices.size || drafts.size || diameters.size) &&
                  !window.confirm("Выйти из автоподбора? Несохранённые варианты и диаметры сбросятся.")) return;
                close();
                if (step.kind !== "tap") return editStep(step.operation_id);
                const data = plan.engineering?.inputs;
                const move = data?.operations.find((op) => op.id === step.operation_id)
                  ?.transitions.find((t) => t.id === step.transition_id);
                const anchor = data?.surfaces.find((s) => s.id === move?.surface_id)?.evidence_id;
                const group = anchor && threadGroups?.find((g) =>
                  g.surface_evidence_id === anchor || g.evidence_id === anchor);
                review(group ? "thread:" + group.evidence_id : "thread");
              }}
              loading={loading} diameter={diameters.get(keyOf(item))?.diameter_mm} draft={drafts.get(keyOf(item))}
              change={(value) => editDiameter(item, value)} update={(value) => updateDiameter(item, value)}
              selected={selectedTool(item, choices)} pick={(id) => {
                setChoices(new Map(choices).set(keyOf(item), id));
                setError("");
              }} />)}
          </>}
      </fieldset>
    </div>
    <footer>
      {data && (loading ? <small role="status">Обновляем подбор по диаметру…</small> :
        drafts.size ? <small className="auto-tool-warning" role="status">Примените или отмените изменения диаметра перед подтверждением.</small> :
          <small>Проверьте совместимость со станком и материалом. После назначения сверьте режимы и нормы.</small>)}
      {(issue || error) && <p role="alert">{issue || error}</p>}
      <div className="auto-tool-line">
        {data && <strong aria-live="polite">Выбрано {selections.length} из {active.length}</strong>}
        <button type="button" className="link" disabled={saving} onClick={close}>Отмена</button>
        {outdated ? <button type="button" className="button" onClick={() => { close(); reload(); }}>Обновить паспорт</button> :
          <button type="button" className="button" disabled={!canSave} onClick={apply}>
            {saving ? "Сохраняем…" : "Подтвердить выбор"}
          </button>}
      </div>
    </footer>
  </dialog>;
}
