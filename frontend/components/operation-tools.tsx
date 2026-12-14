import { useCallback, useState } from "react";
import { ApiError, json, projectPath, type Schema } from "@/lib/api";
import { formatValue } from "@/lib/review";
import { unitLabel } from "@/lib/tools";
import { useRequest } from "./requests";
import { ThreadPicker, groupLabel, type ThreadGroups } from "./thread-groups";
import { Failure, Icon, plural } from "./ui";
import "@/styles/operation-tools.css";

type Tool = Schema["OperationTool"];
type Kind = Schema["CuttingToolKind"];
type Operation = Schema["OperationKind"];
type Params = Schema["OperationToolQuery"];
type Props = {
  plan: Schema["ProcessPlan"];
  operation: Operation;
  selected: Tool[];
  totals: Map<string, bigint>;
  show: (id: string) => void;
  change: (tools: Tool[]) => void;
  initial?: boolean;
  threadGroups?: ThreadGroups;
};

export const toolNames: Record<Kind, string> = {
  turning_tool: "Резец", mill: "Фреза", drill: "Сверло", tap: "Метчик",
  reamer: "Развёртка", countersink: "Зенкер или зенковка", wheel: "Шлифовальный круг",
};

export const toolKinds: Record<Operation, Kind[]> = {
  turning: ["turning_tool", "drill", "reamer", "countersink"],
  milling: ["mill", "drill", "reamer", "countersink", "tap", "turning_tool"],
  drilling: ["drill", "reamer", "countersink", "tap"],
  threading: ["tap", "drill", "turning_tool", "countersink"],
  casting: [], inspection: [], preparation: [], finishing: ["wheel"],
};

const quantityPattern = /^[1-9][0-9]{0,14}$/;
const pageSize = 6;
const maxTools = 20;

// A plan uses a single immutable stock snapshot. A repeated row is one stock
// position even when the engineer needs the tool in several operations.
export function toolTotals(steps: { tools: Tool[] }[]) {
  const sums = new Map<string, bigint>();
  for (const { tools } of steps) {
    for (const row of tools) {
      if (quantityPattern.test(row.quantity)) {
        sums.set(row.row_id, (sums.get(row.row_id) ?? 0n) + BigInt(row.quantity));
      }
    }
  }
  return sums;
}

export function toolIssue(row: Tool, total: bigint) {
  if (!quantityPattern.test(row.quantity)) return "Укажите целое количество больше нуля.";
  if (row.status === "clarify" || !/^\d+(?:\.0+)?$/.test(row.available)) {
    return "Проверьте позицию и единицу измерения по снимку склада.";
  }
  const shortage = total - BigInt(row.available.split(".")[0]);
  return shortage > 0n ? "На весь маршрут не хватает " + shortage + " " + unitLabel(row.unit) : "";
}

function References({ row, show, groups }: { row: Tool; show: Props["show"]; groups?: ThreadGroups }) {
  const drawingId = row.drawing_evidence_id;
  const group = groups?.find((g) => g.evidence_id === drawingId);
  return (
    <div className="operation-tool-links">
      <button type="button" className="link" onClick={() => show(row.evidence_id)}>
        <Icon name="crosshair1" />Строка {row.row_number}
      </button>
      {drawingId && <button type="button" className="link" onClick={() => show(drawingId)}>
        <Icon name="crosshair1" />{groups && group ? "Группа " + groupLabel(group, groups.indexOf(group)) : "Выноска"}
      </button>}
    </div>
  );
}

function SelectedTools({ selected, totals, change, show, threadGroups }: Props) {
  return selected.map((row) => {
    const total = totals.get(row.row_id) ?? 0n;
    const issue = toolIssue(row, total);
    const unit = unitLabel(row.unit);
    return (
      <div key={row.row_id} className={"operation-tool-pick" + (issue ? " problem" : "")}>
        <div className="operation-pick-line">
          <div>
            <strong>{row.raw_name}</strong>
            <p>На складе {formatValue(row.available)} {unit} · На весь маршрут {total.toString()} {unit}</p>
          </div>
          <label>На операцию, {unit}
            <input aria-label={"Количество для строки " + row.row_number} inputMode="numeric"
              maxLength={15} value={row.quantity} aria-invalid={!!issue}
              onChange={(e) => change(selected.map((item) =>
                item.row_id === row.row_id ? { ...item, quantity: e.target.value } : item))} />
          </label>
        </div>
        {issue && <small role="alert">{issue}</small>}
        <div className="review-between">
          <References row={row} show={show} groups={threadGroups} />
          <button type="button" className="editor-danger" onClick={() =>
            change(selected.filter((item) => item.row_id !== row.row_id))}>Снять позицию</button>
        </div>
      </div>
    );
  });
}

function ToolSearch({ plan, operation, selected, totals, change, show, threadGroups }: Props) {
  const kinds = toolKinds[operation];
  const [kind, setKind] = useState<Kind>(kinds[0]);
  const [query, setQuery] = useState("");
  const [diameter, setDiameter] = useState("");
  const [unit, setUnit] = useState<Params["unit"]>("pcs");
  const [quantity, setQuantity] = useState("1");
  const [offset, setOffset] = useState(0);
  const [status, setStatus] = useState<Params["status"]>(null);
  const [pickedGroup, setGroup] = useState("");
  const groups = kind === "tap" ? threadGroups : undefined;
  const groupId = groups?.find((g) => g.evidence_id === pickedGroup && g.confirmed && g.value)?.evidence_id;
  const needGroup = !!groups?.length && !groupId;
  const hasConfirmed = !!groups?.some((g) => g.confirmed && g.value);
  const usesDiameter = kind !== "turning_tool" && kind !== "tap";
  const mm = usesDiameter ? diameter.trim().replace(",", ".") : "";
  const invalidDiameter = !!mm && (!/^(?:0|[1-9]\d{0,4})(?:\.\d{1,5})?$/.test(mm) || Number(mm) <= 0);
  const invalidQuantity = !quantityPattern.test(quantity);

  // The request and rendered rows share a single filter state. A changed
  // filter clears outdated results and cancels the previous fetch.
  const load = useCallback(async (signal: AbortSignal) => {
    if (invalidQuantity || invalidDiameter || needGroup) return null;
    const body: Params = {
      version: plan.version, operation_kind: operation, kind, query: query.trim(), quantity, unit,
      ...(mm && { diameter_mm: mm }), status, offset, limit: pageSize,
      ...(groupId && { drawing_evidence_id: groupId }),
    };
    const page = await json<Schema["OperationToolPage"]>(
      projectPath + "/cards/" + encodeURIComponent(plan.card_id) + "/process-plan/tools/search",
      { method: "POST", headers: { "Content-Type": "application/json" }, signal, body: JSON.stringify(body) },
    );
    if (page.version !== plan.version || page.catalog_snapshot_id !== plan.catalog_snapshot_id ||
        page.items.some((row) => row.catalog_snapshot_id !== page.catalog_snapshot_id ||
          row.kind !== kind || row.unit !== unit || row.quantity !== quantity ||
          (groupId && row.drawing_evidence_id !== groupId))) {
      throw new ApiError(409, "Данные паспорта или склада изменились. Обновите паспорт.");
    }
    return page;
  }, [plan, operation, kind, query, quantity, unit, mm, offset, invalidQuantity, invalidDiameter, status, groupId, needGroup]);
  const { value: page, error, retry } = useRequest(load, 260);

  return (
    <div className="operation-tool-search">
      <div className="operation-tool-filters">
        <label>Тип инструмента
          <select aria-label="Тип инструмента" value={kind} onChange={(e) => {
            setKind(e.target.value as Kind); setOffset(0); setDiameter(""); setQuery(""); setUnit("pcs"); setStatus(null);
          }}>
            {kinds.map((value) => <option value={value} key={value}>{toolNames[value]}</option>)}
          </select>
        </label>
        <label>Поиск инструмента
          <input type="search" maxLength={160} placeholder="Название, код или строка" value={query}
            onChange={(e) => { setOffset(0); setQuery(e.target.value); setStatus(null); }} />
        </label>
      </div>
      {!!groups?.length && <>
        {hasConfirmed && <ThreadPicker groups={groups} value={groupId ?? ""} disabled={false}
          select={(id) => { setGroup(id); setOffset(0); setStatus(null); setQuery(""); }} />}
        {groupId && <button type="button" className="link" onClick={() => show(groupId)}>
          <Icon name="crosshair1" />Открыть выноску на чертеже
        </button>}
        {groups.some((g) => !g.confirmed) && <small className="operation-tool-warning">
          {hasConfirmed ? "Часть групп ещё не подтверждена." : "Нет подтверждённых групп."}
          {" "}Сохраните изменения маршрута, затем на вкладке «Сверка» откройте «Резьбовые отверстия» и подтвердите нужную группу.
        </small>}
      </>}
      {kind === "tap" && plan.selected_tool && <button className="link" type="button" onClick={() => {
        const choice = plan.selected_tool!.selection;
        setGroup(choice.evidence_id);
        setQuery("строка " + choice.row_id.slice(1));
        setUnit(choice.unit);
        setQuantity(choice.quantity);
        setStatus(null);
        setOffset(0);
      }}>Найти позицию из заявки на метчики</button>}
      <div className="operation-tool-sizes">
        {usesDiameter && <label>Диаметр, мм
          <input inputMode="decimal" maxLength={11} value={diameter} aria-invalid={invalidDiameter}
            placeholder="Любой" onChange={(e) => { setOffset(0); setDiameter(e.target.value); setStatus(null); }} />
        </label>}
        <label>Количество
          <input inputMode="numeric" aria-label="Количество инструмента" value={quantity} maxLength={15}
            aria-invalid={invalidQuantity} onChange={(e) => { setOffset(0); setQuantity(e.target.value); setStatus(null); }} />
        </label>
        <label>Единица
          <select aria-label="Единица инструмента" value={unit} onChange={(e) => {
            setOffset(0); setUnit(e.target.value as Params["unit"]); setStatus(null);
          }}>
            <option value="pcs">Штуки</option>
            <option value="set">Комплекты</option>
          </select>
        </label>
      </div>
      {invalidDiameter && <p role="alert">Укажите положительный диаметр в мм, до пяти знаков с каждой стороны запятой.</p>}
      {invalidQuantity && <p role="alert">Укажите целое количество больше нуля, не более 15 цифр.</p>}
      {!invalidQuantity && !invalidDiameter && !needGroup && (error ? <Failure error={error} retry={retry} /> :
        !page ? <small role="status">Ищем позиции в снимке склада…</small> : <>
          <small role="status">Склад на {page.as_of.split("-").reverse().join(".")} · {plural(page.total, "позиция", "позиции", "позиций")}</small>
          {!page.warning && <div className="cutting-groups" role="group" aria-label="По остатку на одну операцию">
            {([["Все", null], ["Кандидаты", "candidate"], ["Дефицит", "shortage"], ["Неполные данные", "clarify"]] as const)
              .map(([text, value]) => (
                <button key={text} type="button" aria-pressed={status === value}
                  onClick={() => { setOffset(0); setStatus(value); }}>
                  {text} · {value ? page.counts[value] : Object.values(page.counts).reduce((a, b) => a + b, 0)}
                </button>
              ))}
          </div>}
          {!page.warning && totals.size > 0 && <small>Группы рассчитаны для одной операции. При добавлении учитывается весь маршрут.</small>}
          {page.warning && <p className="operation-tool-warning">{page.warning}</p>}
          {!page.items.length && !page.warning && <p>Совпадений нет. Измените условия поиска.</p>}
          {page.items.map((row) => {
            const added = selected.some((item) => item.row_id === row.row_id);
            const spent = totals.get(row.row_id) ?? 0n;
            const requested = added ? spent : spent + BigInt(row.quantity);
            const issue = toolIssue(row, requested);
            const enough = row.status === "candidate" && !issue;
            const label = added ? "В операции" : row.status === "clarify" ? "Сверить со складом" : enough ? "Хватает" : "Дефицит";
            return (
              <div className="operation-tool-hit" key={row.row_id}>
                <div className="review-between">
                  <strong>{row.raw_name}</strong>
                  <span className={"badge " + (added || enough ? "succeeded" : "review")}>{label}</span>
                </div>
                <p>Остаток {formatValue(row.available)} {unitLabel(row.unit)}
                  {row.diameter_mm && " · Ø " + formatValue(row.diameter_mm, "mm")}
                  {spent > 0n && " · Уже в маршруте " + spent + " " + unitLabel(row.unit)}</p>
                {!added && issue && row.status !== "clarify" && <p className="operation-tool-warning">{issue}</p>}
                {!!row.notes.length && <small>{row.notes.join(" ")}</small>}
                <div className="review-between">
                  <References row={row} show={show} groups={groups} />
                  {!added && enough && <button type="button" className="review-outline" disabled={selected.length >= maxTools}
                    onClick={() => change([...selected, row])}>Добавить в операцию</button>}
                </div>
              </div>
            );
          })}
          {(offset > 0 || page.next_offset !== null) && <div className="review-between operation-paging">
            <button type="button" className="link" disabled={!offset} onClick={() => setOffset(Math.max(0, offset - pageSize))}>Назад</button>
            <small>{offset + 1}–{offset + page.items.length} из {page.total}</small>
            <button type="button" className="link" disabled={page.next_offset === null}
              onClick={() => setOffset(page.next_offset ?? offset)}>Далее</button>
          </div>}
        </>)}
    </div>
  );
}

export function OperationTools(props: Props) {
  const [open, toggle] = useState(!!props.initial);
  const { operation, plan, selected } = props;
  if (!toolKinds[operation].length) return null;
  return (
    <section className="operation-tools" aria-label="Режущий инструмент">
      <div className="review-between">
        <h3>Режущий инструмент</h3>
        {plan.catalog_snapshot_id && <button type="button" className="link" aria-expanded={open}
          onClick={() => toggle(!open)}><Icon name="review-wrench" />{open ? "Скрыть подбор" : "Подобрать инструмент"}</button>}
      </div>
      {!plan.catalog_snapshot_id ? <small>Для подбора нужен снимок склада. Операцию можно сохранить без инструмента.</small> :
        <small>Количество на эту операцию задаётся отдельно от партии и заявки в паспорте. Склад не резервируется.</small>}
      <SelectedTools {...props} />
      {selected.length >= maxTools && <small role="alert">На одну операцию можно добавить до 20 позиций.</small>}
      {open && plan.catalog_snapshot_id && <ToolSearch {...props} />}
    </section>
  );
}
