import { useCallback, useState } from "react";
import { ApiError, json, projectPath, type Schema } from "@/lib/api";
import { formatValue } from "@/lib/review";
import { useRequest } from "./requests";
import { Failure } from "./ui";

type Plan = Schema["ProcessPlan"];
type Inputs = Schema["EngineeringInput"];
type Suggestions = Schema["EngineeringSuggestions"];
type Suggestion = Suggestions["suggestions"][number];

/** Recheck against the unsaved editor state, including edits made after the last request. */
function available(plan: Plan, inputs: Inputs, suggestions: Suggestion[]) {
  const surfaces = new Set(inputs.surfaces.map((s) => s.id));
  const sources = new Set(inputs.surfaces.map((s) => s.evidence_id));
  const transitions = new Set(inputs.operations.flatMap((op) => op.transitions.map((t) => t.id)));
  return suggestions.filter(({ operation_id, surface, transition }) => {
    const step = plan.operations.find((s) => s.id === operation_id);
    if (!step || step.calculation || step.timing || !surface.evidence_id ||
      transition.surface_id !== surface.id || surfaces.has(surface.id) ||
      sources.has(surface.evidence_id) || transitions.has(transition.id)) return false;
    surfaces.add(surface.id);
    sources.add(surface.evidence_id);
    transitions.add(transition.id);
    return true;
  });
}

export function useDrawingSuggestions(plan: Plan, inputs: Inputs, active: boolean) {
  const { card_id, version, equipment_version_id } = plan;
  const load = useCallback(async (signal: AbortSignal) => {
    if (!active) return null;
    const query = new URLSearchParams({ version: String(version) });
    if (equipment_version_id) query.set("equipment_version_id", equipment_version_id);
    const response = await json<Suggestions>(projectPath + "/cards/" + encodeURIComponent(card_id) +
      "/process-plan/engineering/suggestions?" + query, { signal });
    if (response.version !== version || response.equipment_version_id !== equipment_version_id) {
      throw new ApiError(409, "Версия маршрута изменилась. Обновите паспорт.");
    }
    return response;
  }, [active, card_id, version, equipment_version_id]);
  const { value, error, retry } = useRequest(load);
  const [picked, setPicked] = useState<string[]>([]);
  const rows = value ? available(plan, inputs, value.suggestions) : [];
  const selected = rows.filter((s) => picked.includes(s.transition.id));
  const count = selected.length;
  const operations = !count ? inputs.operations : inputs.operations.map((op) => ({
    ...op, transitions: [...op.transitions, ...selected.filter((s) => s.operation_id === op.id).map((s) => s.transition)],
  }));
  const limit = inputs.surfaces.length + count > 100 ? "В маршруте допустимо до 100 поверхностей." :
    operations.some((op) => op.transitions.length > 40) ? "Для одной операции допустимо до 40 переходов." :
      operations.reduce((sum, op) => sum + op.transitions.length, 0) > 240 ? "В маршруте допустимо до 240 переходов." : "";
  const draft = count && !limit ? {
    ...inputs, operations, surfaces: [...inputs.surfaces, ...selected.map((s) => s.surface)],
  } : null;
  return { rows, picked, setPicked, count, draft, limit, value, error, retry };
}

export function DrawingSuggestions({ plan, data, methods, manual }: {
  plan: Plan; data: ReturnType<typeof useDrawingSuggestions>;
  methods: Record<Schema["TransitionInput"]["method"], string>; manual: () => void;
}) {
  const { rows, picked, setPicked, count, value, error, retry } = data;
  if (error) return <Failure error={error} retry={retry} />;
  if (!value) return <p role="status">Ищем размеры для переходов…</p>;
  const all = count === rows.length;
  return <>
    <div className="review-between">
      <h3>Переходы из чертежа · {rows.length}</h3>
      {!!rows.length && <button className="link" type="button"
        onClick={() => setPicked(all ? [] : rows.map((s) => s.transition.id))}>
        {all ? "Снять выбор" : "Выбрать все"}
      </button>}
    </div>
    {!rows.length ? <>
      <p>Новых переходов для этого маршрута не найдено.</p>
      <button className="link" type="button" onClick={manual}>Указать размеры вручную</button>
    </> : <p>Выберите переходы и сверьте их с чертежом. Способ обработки и установ нужно проверить перед фиксацией.</p>}
    {rows.length < value.suggestions.length && <small>
      Пропущены повторные выноски или операции с расчётами и нормами.
    </small>}
    {value.warnings.map((warning, index) => <p className="eng-warn" key={index}>{warning}</p>)}
    {!!rows.length && <div className="eng-suggestions">
      {rows.map(({ surface, transition, operation_id, note }) => {
        const step = plan.operations.find((op) => op.id === operation_id)!;
        const { id, estimate } = transition;
        const checked = picked.includes(id);
        return <div key={id} className="eng-suggestion" data-picked={checked}>
          <label className="eng-toggle">
            <input type="checkbox" checked={checked}
              onChange={() => setPicked(checked ? picked.filter((i) => i !== id) : [...picked, id])} />
            <span>
              <b>{surface.name}</b>
              <span>{step.number} · {methods[transition.method]}{estimate &&
                " · Оценка по " + estimate.count + " × " + formatValue(estimate.length_mm, "mm")}</span>
              <small>{surface.source}</small>
              {!estimate && <small>{note}</small>}
            </span>
          </label>
          {surface.evidence_id && <a className="link" target="_blank" rel="noopener noreferrer"
            href={projectPath + "/evidence/" + encodeURIComponent(surface.evidence_id) + "/image"}
            aria-label={"Фрагмент чертежа · " + surface.name}>Фрагмент ↗</a>}
        </div>;
      })}
    </div>}
  </>;
}
