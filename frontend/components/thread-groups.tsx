import Image from "next/image";
import { useCallback, useEffect, useRef, useState } from "react";
import { projectPath, type Card } from "@/lib/api";
import { getEvidence, type CardField, type Decision, type Evidence } from "@/lib/review";
import { EvidenceDialog } from "./evidence-dialog";
import { useRequest } from "./requests";
import type { Decide } from "./review-form";
import { Icon, plural } from "./ui";
import "@/styles/group-review.css";

export type ThreadGroups = NonNullable<CardField["thread_groups"]>;
export type ThreadGroup = ThreadGroups[number];
type ConfirmMany = (items: Decision[]) => Promise<boolean>;

function holes(group: ThreadGroup) {
  return group.count == null ? "" : plural(group.count, "отверстие", "отверстия", "отверстий");
}

export function groupLabel(group: ThreadGroup, index: number) {
  return [`№ ${index + 1}`, group.value || "Проверить резьбу", holes(group)].filter(Boolean).join(" · ");
}

export function groupProgress(groups: ThreadGroups) {
  return `Подтверждено ${groups.filter((g) => g.confirmed).length} из ${groups.length}`;
}

export function ThreadPicker({ groups, value, disabled, select }: {
  groups: ThreadGroups;
  value: string;
  disabled: boolean;
  select: (id: string) => void;
}) {
  return (
    <label className="thread-picker">Группа отверстий
      <select value={value} onChange={(e) => select(e.target.value)} disabled={disabled}>
        {!value && <option value="" disabled>Выберите подтверждённую группу</option>}
        {groups.map((group, i) => <option key={group.evidence_id} value={group.evidence_id}
          disabled={!group.confirmed || !group.value}>
          {groupLabel(group, i)}{!group.confirmed && " · Сначала сверьте по чертежу"}
        </option>)}
      </select>
    </label>
  );
}

function location(source: Evidence) {
  if (source.address.type !== "pdf") return "";
  const { page, bbox: [x, y, w, h] } = source.address;
  const col = Math.min(2, Math.floor((x + w / 2) * 3));
  const row = Math.min(2, Math.floor((y + h / 2) * 3));
  const region = [
    ["вверху слева", "вверху по центру", "вверху справа"],
    ["слева", "в центре", "справа"],
    ["внизу слева", "внизу по центру", "внизу справа"],
  ][row][col];
  return `Лист ${page}, ${region}`;
}

/** A decision is bound to the exact PDF source, including repeated identical markings. */
function GroupCorrection({ group, disabled, submit, cancel }: {
  group: ThreadGroup; disabled: boolean; submit: Decide; cancel: () => void;
}) {
  const [marking, edit] = useState(group.value ?? "");
  const [reason, explain] = useState("");
  const ready = !!marking.trim() && !!reason.trim() && !disabled;
  return (
    <form className="review-correction" onSubmit={(event) => {
      event.preventDefault();
      if (ready) void submit({
        action: "correct", field: "thread", evidence_ids: [group.evidence_id],
        value: marking.trim(), reason: reason.trim(),
      });
    }}>
      <fieldset className="card-form" disabled={disabled}>
        <label>Обозначение резьбы с полем допуска
          <input required placeholder="Например, М12-6H" maxLength={300} value={marking}
            onChange={(event) => edit(event.target.value)} />
        </label>
        <label>Почему вы исправляете обозначение?
          <textarea required rows={2} maxLength={4000} value={reason} onChange={(event) => explain(event.target.value)} />
        </label>
        <div className="actions">
          <button type="button" className="cancel" onClick={cancel}>Отмена</button>
          <button className="button" disabled={!ready}>Сохранить группу</button>
        </div>
      </fieldset>
    </form>
  );
}

function GroupPreview({ group, index, card, seen }: {
  group: ThreadGroup; index: number; card: Card; seen: (id: string) => void;
}) {
  const load = useCallback(() => getEvidence(group.evidence_id), [group.evidence_id]);
  const { value: source, error } = useRequest(load);
  const image = useRef<HTMLImageElement>(null);
  const [loaded, setLoaded] = useState(false);
  const [failed, setFailed] = useState(false);
  const unavailable = failed || error || (source && (source.address.type !== "pdf" ||
    source.document_version_id !== card.drawing_version_id || source.id !== group.evidence_id ||
    (source.execution && source.execution !== card.execution) || (source.figure && source.figure !== card.figure)));
  useEffect(() => {
    if (!loaded || !image.current) return;
    const observer = new IntersectionObserver(([entry]) => {
      if (entry.intersectionRatio < 0.8) return;
      seen(group.evidence_id);
      observer.disconnect();
    }, { threshold: 0.8 });
    observer.observe(image.current);
    return () => observer.disconnect();
  }, [group.evidence_id, loaded, seen]);
  return <article>
    <div><strong>{groupLabel(group, index)}</strong>{source && <small>{location(source)}</small>}</div>
    {unavailable ? <p role="alert">Фрагмент недоступен. Вернитесь к сверке по одной группе.</p> :
      !source ? <small>Загружаем выноску…</small> :
        <Image ref={image} alt={group.raw_text} unoptimized loading="eager" width={560} height={180}
          src={projectPath + "/evidence/" + encodeURIComponent(group.evidence_id) + "/image"}
          onLoad={() => setLoaded(true)} onError={() => setFailed(true)} />}
  </article>;
}

function BatchReview({ card, groups, batch, busy, confirm, close }: {
  card: Card; groups: ThreadGroups; batch: ThreadGroups; busy: boolean; confirm: ConfirmMany; close: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [visible, setVisible] = useState(new Set<string>());
  const [failed, setFailed] = useState(false);
  const seen = useCallback((id: string) => setVisible((v) => new Set(v).add(id)), []);
  const ready = batch.every((group) => visible.has(group.evidence_id));
  const saving = busy && !failed;
  useEffect(() => { dialog.current?.showModal(); }, []);
  async function submit() {
    if (!ready || busy) return;
    setFailed(false);
    const ok = await confirm(batch.map((group) => ({
      action: "confirm", field: "thread", evidence_ids: [group.evidence_id], value: group.value!,
    })));
    if (ok) close();
    else setFailed(true);
  }
  return <dialog ref={dialog} className="thread-batch" aria-label="Сверка групп резьбы"
    onCancel={(event) => { event.preventDefault(); if (!saving) close(); }}>
    <header>
      <h2>Сверьте группы с чертежом</h2>
      <p>Проверьте обозначения и количество отверстий. При расхождении вернитесь к группе и исправьте её отдельно.</p>
    </header>
    <section>
      {batch.map((group) => <GroupPreview key={group.evidence_id} card={card}
        group={group} index={groups.indexOf(group)} seen={seen} />)}
    </section>
    <footer>
      {failed ? <p role="alert">Проверьте сообщение сервера в окне сверки.</p> :
        !ready && <small role="status">Просмотрите все выноски · показано {visible.size} из {batch.length}</small>}
      <div className="review-between">
        <button type="button" className="link" disabled={saving} onClick={close}>Назад к сверке</button>
        <button type="button" className="button" disabled={!ready || busy} onClick={submit}>
          Подтвердить {plural(batch.length, "группу", "группы", "групп")}
        </button>
      </div>
    </footer>
  </dialog>;
}

export function GroupReview({ card, groups, current, source, select, manual, setManual, submit, busy, editable, tools, confirmMany }: {
  card: Card;
  confirmMany?: ConfirmMany;
  groups: ThreadGroups;
  current: ThreadGroup;
  source?: Evidence;
  select: (id: string) => void;
  manual: boolean;
  setManual: (value: boolean) => void;
  submit: Decide;
  busy: boolean;
  editable: boolean;
  tools?: (id: string) => void;
}) {
  const [fragment, show] = useState<string>();
  const [preview, setPreview] = useState(false);
  const batch = groups.filter((g) => !g.confirmed && g.value?.trim() && g.raw_text.trim() && (g.count ?? 0) > 0);
  const rows = useRef<HTMLDivElement>(null);
  const ready = !!source && !busy && editable;
  const next = groups.find((g) => !g.confirmed && g !== current);
  useEffect(() => {
    const list = rows.current;
    const item = list?.querySelector("button[aria-pressed=true]");
    if (!list || !item) return;
    const bounds = list.getBoundingClientRect();
    const target = item.getBoundingClientRect();
    if (target.top < bounds.top) list.scrollTop += target.top - bounds.top;
    else if (target.bottom > bounds.bottom) list.scrollTop += target.bottom - bounds.bottom;
  }, [current.evidence_id]);
  return (
    <section className="thread-review" aria-label="Резьбовые отверстия">
      <div className="review-between">
        <h3>Резьбовые отверстия</h3>
        <small aria-live="polite">{groupProgress(groups)}</small>
      </div>
      <p>Выберите группу отверстий, чтобы увидеть её выноску на чертеже.</p>
      <div className="thread-rows" ref={rows}>
        {groups.map((group, i) => <button type="button" key={group.evidence_id}
          disabled={busy || manual} aria-pressed={group === current} onClick={() => select(group.evidence_id)}>
          <span>{i + 1}</span>
          <span><strong>{group.value || group.raw_text || "Без обозначения"}</strong>
            {holes(group) && <small>{holes(group)}</small>}</span>
          <span className={group.confirmed ? "checked" : ""}>
            {group.confirmed ? "Подтверждено" : !editable ? "Не проверено" : group.value ? "Сверить" : "Ввести"}
          </span>
        </button>)}
      </div>
      <div className="thread-detail">
        <div className="review-between">
          <small>{source ? location(source) : "Фрагмент чертежа"}</small>
          <button type="button" className="link" disabled={!source} onClick={() => show(current.evidence_id)}>
            <Icon name="crosshair1" />Открыть выноску
          </button>
        </div>
        <strong>{current.raw_text || "Проверьте запись на чертеже"}</strong>
        {current.confirmed && <small>Принято для группы № {groups.indexOf(current) + 1} · {current.value}</small>}
      </div>
      {editable && (manual ? <GroupCorrection group={current} key={current.evidence_id}
        disabled={!ready} submit={submit} cancel={() => setManual(false)} /> : <>
        {!current.value && <p>Обозначение не прочитано полностью. Откройте выноску и введите размер резьбы и поле допуска.</p>}
        <div className="review-options">
          {!current.confirmed && current.value && <button className="button" disabled={!ready}
            onClick={() => void submit({
              action: "confirm", field: "thread", value: current.value!, evidence_ids: [current.evidence_id],
            })}><Icon name="review-check" />Подтвердить {current.value}
          </button>}
          {current.confirmed && next && <button className="button" disabled={busy}
            onClick={() => select(next.evidence_id)}>Сверить группу № {groups.indexOf(next) + 1}</button>}
          <button className={current.value ? "cancel" : "button"} disabled={!ready}
            onClick={() => setManual(true)}>{current.value ? "Исправить" : "Ввести резьбу"}</button>
          {confirmMany && batch.length > 1 && <button type="button" className="link"
            disabled={busy} onClick={() => setPreview(true)}>Подтвердить группы · {batch.length}</button>}
          {current.confirmed && tools && <button className="link" disabled={busy}
            onClick={() => tools(current.evidence_id)}>Подобрать метчик для {current.value}</button>}
        </div>
      </>)}
      {fragment && <EvidenceDialog id={fragment} close={() => show(undefined)} />}
      {preview && editable && confirmMany && batch.length > 1 &&
        <BatchReview key={card.version} card={card} groups={groups} batch={batch} busy={busy}
          confirm={confirmMany} close={() => setPreview(false)} />}
    </section>
  );
}
