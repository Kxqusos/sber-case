import Link from "next/link";
import { useCallback, useState } from "react";
import { getCard, json, listCards, projectPath, saveProcessPlan, type CardSummary, type Schema } from "@/lib/api";
import { EvidenceDialog } from "./evidence-dialog";
import { canReviewMachine, PlanEditor } from "./plan-editor";
import { useCommandKey, useRequest } from "./requests";
import { Failure, numberOf } from "./ui";
import { useWorkspace } from "./workspace";

type Machine = Schema["MachineMatch"];
type Assignment = { rows: Machine[]; register: string };
type Plan = Schema["ProcessPlan"];

// Never write a global "true" limit. The record belongs to a versioned operation.
export function MachineChoice({ rows, register }: Assignment) {
  const { user } = useWorkspace();
  const [picked, setPicked] = useState("");
  const load = useCallback(async (signal: AbortSignal) => {
    const cards: CardSummary[] = [];
    let cursor: string | undefined;
    do {
      const result = await listCards({ author_id: user.id, stage: "review", limit: 100, cursor });
      cards.push(...result.items.filter((item) => !item.sample));
      cursor = result.next_cursor ?? undefined;
    } while (cursor && !signal.aborted);
    const requested = new URLSearchParams(window.location.search).get("card");
    return { cards, initial: cards.find((c) => c.id === requested)?.id ?? (cards.length === 1 ? cards[0].id : "") };
  }, [user.id]);
  const { value, error, retry } = useRequest(load);
  if (error) return <Failure error={error} retry={retry} />;
  if (!value) return <p>Проверяем доступные маршруты…</p>;
  if (!value.cards.length) return <p>Сначала <Link href="/" className="link">откройте деталь</Link> и подготовьте маршрут.</p>;
  const cardId = picked || value.initial;
  return <section className="machine-target">
    <label>Деталь
      <select value={cardId} onChange={(e) => setPicked(e.target.value)}>
        <option value="" disabled>Выберите деталь для сравнения</option>
        {value.cards.map((c) => <option key={c.id} value={c.id}>{numberOf(c.series_id)} · {c.name}</option>)}
      </select>
    </label>
    {cardId && <CompareOperation key={cardId} register={register} rows={rows} cardId={cardId} />}
  </section>;
}

function CompareOperation({ cardId, rows, register }: Assignment & { cardId: string }) {
  const [picked, choose] = useState("");
  const [edit, setEdit] = useState<{ id: string; machine: Machine }>();
  const [source, show] = useState<string>();
  const key = useCommandKey();
  const load = useCallback(async (signal: AbortSignal) => {
    const [current, plan] = await Promise.all([getCard(cardId), json<Plan>(projectPath + "/cards/" +
      encodeURIComponent(cardId) + "/process-plan?equipment_version_id=" + encodeURIComponent(register), { signal })]);
    return { ...current, plan };
  }, [cardId, register]);
  const { value, error, retry } = useRequest(load);
  if (error) return <Failure error={error} retry={retry} />;
  if (!value) return <p>Сопоставляем строки с операциями…</p>;
  const { card, plan, etag } = value;
  const link = <Link className="link" href={"/cards/" + encodeURIComponent(cardId)}>Открыть маршрут</Link>;
  if (card.version !== plan.version || plan.equipment_version_id !== register) {
    return <p>Данные изменились. <button className="link" onClick={retry}>Обновить</button></p>;
  }
  if (!card.available_actions.includes("edit")) return <p>Маршрут доступен для просмотра. {link}</p>;
  const original = card.plan_edit;
  const changed = original && (original.equipment_version_id !== register && !!original.equipment_version_id ||
    original.operations.some((before, i) => before.id !== plan.operations[i]?.id ||
      before.machine?.evidence_id !== plan.operations[i]?.machine?.evidence_id ||
      (before.tools?.length ?? 0) !== plan.operations[i]?.tools.length));
  if (changed) return <p>Сначала проверьте ведомость и назначения в редакторе детали. {link}</p>;
  const ids = new Set(rows.map((r) => r.evidence_id));
  const options = plan.operations.filter((op) => op.machines.some((m) => ids.has(m.evidence_id)));
  if (!options.length) return <p>Для операций этой детали модель не подходит по виду обработки. {link}</p>;
  const op = options.find((o) => o.id === picked) ?? options[0];
  return <>
    <label>Операция
      <select value={op.id} onChange={(e) => choose(e.target.value)}>
        {options.map((o) => <option key={o.id} value={o.id}>{o.number} · {o.title}</option>)}
      </select>
    </label>
    {op.machines.filter((m) => ids.has(m.evidence_id)).map((row) => {
      const current = op.machine?.evidence_id === row.evidence_id;
      const title = "Строка " + (row.row_number ?? "без номера");
      return <section key={row.evidence_id} className="machine-choice">
        <b>{title}{row.max_length_mm && " · " + row.max_length_mm + " мм"}
          {current ? " · Назначена" : row.recommended ? " · Подходит по длине" : ""}</b>
        <p>{current && op.machine?.resolution || row.reason}</p>
        {!current && canReviewMachine(row) && <button className="link" type="button" onClick={() => setEdit({ id: op.id, machine: row })}>
          Сверить и выбрать строку {row.row_number}
        </button>}
      </section>;
    })}
    {link}
    {edit && <PlanEditor plan={plan} start={edit} changedRegister={false} show={show}
      threadGroups={card.fields.find((f) => f.field === "thread")?.thread_groups}
      cancel={() => setEdit(undefined)} save={async (data) => {
        await saveProcessPlan(cardId, data, etag, key({ cardId, etag, data }));
        setEdit(undefined);
        retry();
      }} />}
    {source && <EvidenceDialog id={source} close={() => show(undefined)} />}
  </>;
}
