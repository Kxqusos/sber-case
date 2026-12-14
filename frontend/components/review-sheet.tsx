import { useCallback, useEffect, useRef, useState } from "react";
import type { Card } from "@/lib/api";
import { useDrawingLayout } from "@/lib/drawing";
import {
  fieldName, formatValue, getEvidence, isRequirement, readingSource, unitOf,
  type CardField, type Decision, type Evidence, type Finding, type PdfAddress,
} from "@/lib/review";
import { DrawingViewer } from "./drawing-viewer";
import { useRequest } from "./requests";
import { CorrectionForm, QuestionForm, type Decide } from "./review-form";
import { GroupReview, groupProgress } from "./thread-groups";
import { EvidenceDialog } from "./evidence-dialog";
import { Failure, Icon } from "./ui";
import { useWorkspace } from "./workspace";

type Props = {
  card: Card;
  initialField?: string;
  busy: boolean;
  manual: boolean;
  setManual: (next: boolean) => void;
  page: number;
  setPage: (page: number) => void;
  selection?: PdfAddress;
  setSelection: (area?: PdfAddress) => void;
  extract: () => Promise<boolean>;
  decide: Decide;
  decideMany?: (items: Decision[]) => Promise<boolean>;
  editCard: () => void;
  tools: (evidenceId?: string) => void;
};

function key(field: CardField) {
  return JSON.stringify([field.field, field.scope]);
}

function reading(field: CardField) {
  if (field.thread_groups?.length) return groupProgress(field.thread_groups);
  const value = field.accepted ?? field.proposed;
  return formatValue(value?.value ?? field.raw_value, unitOf(field));
}

function sourceName(item: Evidence, i: number, field: string) {
  if (field === "thread") return "Выноска " + (i + 1);
  if (field === "diameter" || field === "coating") return i === 0 ? "Ячейка" : "Строка исполнения";
  if (field === "length" && i === 1 && !item.figure) return "Таблица";
  if (item.figure) return "Рис. " + item.figure;
  return "Фрагмент " + (i + 1);
}

function caption(field: CardField, source?: Evidence) {
  const title = fieldName(field.field);
  if (!source) return title;
  return source.figure ? `Рис. ${source.figure} · ${title}` : title;
}

// Name the datum and its source even if the PDF parser could not produce a value.
const guide: Record<string, string> = {
  material: "Найдите марку основного материала в штампе или таблице исполнений. Заменители указаны отдельно.",
  mass: "Найдите массу готовой детали в штампе или строке исполнения. Проверьте единицу измерения.",
  shaft_end: "Посмотрите на конец вала на выбранном виде. Укажите его форму по рисунку и техническим требованиям.",
  length: "Найдите габаритную длину на выбранном виде. Сверьте число и знаки отклонений.",
  diameter: "В строке выбранного исполнения проверьте размер ØД вместе с полем допуска.",
  coating: "Проверьте покрытие поверхности Л в строке выбранного исполнения.",
  thread: "Найдите стрелку к нужной группе отверстий. Проверьте размер, шаг и поле допуска резьбы.",
  contact_patch: "Найдите в технических требованиях процент прилегания и поверхности, к которым он относится.",
  nitriding: "Найдите в технических требованиях пункт об азотировании и проверьте, для каких поверхностей он действует.",
  substitutes: "В технических требованиях найдите разрешённые марки материалов-заменителей.",
  casting_accuracy: "В технических требованиях найдите класс точности отливки.",
  prohibited_defects: "Проверьте, какие дефекты запрещены и для каких поверхностей действует запрет.",
  allowed_defects: "Сверьте допустимые дефекты и исключения для отдельных поверхностей в технических требованиях.",
};

function canAccept(field: CardField) {
  return !!field.proposed?.value && field.proposed.reading_status !== "needs_review";
}

function progress(fields: CardField[]) {
  const checks = fields.flatMap((f) => f.thread_groups?.length ? f.thread_groups.map((g) => g.confirmed) : [f.confirmed]);
  return { confirmed: checks.filter(Boolean).length, total: checks.length };
}

function useFieldEvidence(active?: CardField, issue?: Finding, groupId?: string) {
  const load = useCallback(() => {
    if (groupId) return Promise.all([getEvidence(groupId)]);
    // Keep callout numbering stable after confirmation, even when the second arrow was chosen.
    const ids = new Set([
      ...(active?.proposed?.evidence_ids ?? []), ...(active?.accepted?.evidence_ids ?? []),
      ...(active?.evidence_ids ?? []), ...(issue?.evidence_ids ?? []),
    ]);
    return Promise.all([...ids].map(getEvidence));
  }, [active, issue, groupId]);
  return useRequest(load);
}

function Passport({ card, verified }: { card: Card; verified: boolean }) {
  const attributes = ["material", "mass", "shaft_end", "diameter", "coating", "casting_accuracy"]
    .map((code) => card.fields.find((item) => item.field === code))
    .filter((field) => !!field);
  const { confirmed, total } = progress(card.fields);
  return (
    <section className="panel review-passport">
      <div className="review-between">
        <h2>Паспорт детали</h2>
        <small><Icon name={verified ? "circle-check" : "info"} />{verified ? "Поля подтверждены" :
          total ? `Подтверждено ${confirmed} из ${total}` : "Сверка не начата"}</small>
      </div>
      <dl>
        <div><dt>Исполнение</dt><dd>{card.execution} · Рис. {card.figure}</dd></div>
        {attributes.map((field) => (
          <div key={key(field)}><dt>{fieldName(field.field)}</dt><dd>{reading(field)}</dd></div>
        ))}
      </dl>
    </section>
  );
}

function Comparison({ field, issue }: { field: CardField; issue?: Finding }) {
  const value = field.accepted ?? field.proposed;
  const unit = unitOf(field);
  const title = field.confirmed ? "Принято" : "На чертеже";
  const missing = !field.raw_value;
  return (
    <>
      {field.field === "contact_patch" && missing && value?.value ? (
        <div className="review-requirement">
          {value.scope && <span>{value.scope}</span>}
          <strong>{value.scope ? "Пятно контакта" : "Прилегание"} {formatValue(value.value, unit)}</strong>
        </div>
      ) : (value?.value || !missing) && (
        <div className={isRequirement(field.field) ? "review-values long-values" : "review-values"}>
          {!missing && <div className={issue ? "mismatch" : ""}>
            <small>В исходных данных</small><strong>{formatValue(field.raw_value, field.unit)}</strong>
          </div>}
          <div className={value?.value ? "read" : ""} style={missing ? { gridColumn: "1 / -1" } : undefined}>
            <small>{title}</small><strong>{value?.value ? formatValue(value.value, unit) : "Не прочитано"}</strong>
          </div>
        </div>
      )}
      {value?.value && <small className="reading-source">{readingSource(value)}
        {value.scope && field.field !== "contact_patch" && " · " + value.scope}
      </small>}
      {issue && issue.code !== "insufficient_evidence" && <p>{issue.message}</p>}
      {value && (value.lower != null || value.upper != null) && (
        <small>Отклонения · нижнее {value.lower == null ? "—" : formatValue(value.lower, unit)}
          {" · "}верхнее {value.upper == null ? "—" : formatValue(value.upper, unit)}</small>
      )}
      {field.confirmed && !issue && <small>Значение подтверждено и сохранено в паспорте.</small>}
    </>
  );
}

function FieldBadge({ field, issue }: { field: CardField; issue?: Finding }) {
  if (field.confirmed) return <span className="badge succeeded">Подтверждено</span>;
  if (!field.proposed?.value) return <span className="badge review">Значение не прочитано</span>;
  if (field.proposed.reading_status === "needs_review") return <span className="badge review">Сверить по чертежу</span>;
  if (!field.raw_value && issue) return <span className="badge review">Нет записи</span>;
  if (issue) return <span className="badge failed">Расхождение</span>;
  return <span className="badge processing">Сверить по чертежу</span>;
}

function FieldList({ fields, busy, editable, select }: {
  fields: CardField[]; busy: boolean; editable: boolean; select: (field: CardField) => void;
}) {
  return (
    <div className="review-list">
      {fields.map((field) => (
        <button key={key(field)} disabled={busy} onClick={() => select(field)}>
          <span className={`tile${field.confirmed ? "" : " waiting"}`}><Icon name={field.confirmed ? "check1" : "circle-alert"} /></span>
          <span>
            <strong>{fieldName(field.field)}</strong>
            <small>{field.thread_groups?.length ? groupProgress(field.thread_groups)
              : field.confirmed ? "Принято · " + reading(field)
              : !editable ? field.proposed?.value ? reading(field) : "Нет подтверждённого значения"
              : field.proposed?.value ? "Сверить · " + reading(field)
              : "Найти на чертеже и ввести"}</small>
          </span>
        </button>
      ))}
    </div>
  );
}

/** Present source and draft separately. No proposal is committed until the engineer decides. */
export function ReviewSheet({
  card, initialField, busy, manual, setManual, page, setPage, selection, setSelection, extract, decide, decideMany, editCard, tools,
}: Props) {
  const { user } = useWorkspace();
  const [picked, setPicked] = useState<string | undefined>(() => {
    const field = card.fields.find((item) => item.field === initialField?.split(":")[0]);
    return field ? key(field) : undefined;
  });
  const [pickedSource, setPickedSource] = useState<string | undefined>(() =>
    initialField?.startsWith("thread:") ? initialField.slice(7) : undefined);
  const [fragment, show] = useState<string>();
  const panel = useRef<HTMLElement>(null);
  const [asking, setAsking] = useState(false);
  const issues = card.findings.filter((f) => f.state === "open");
  const priority = (f: CardField) => {
    const issue = issues.find((i) => i.field === f.field);
    return issue?.blocking ? 0 : issue ? 1 : f.confirmed ? 5 : f.thread_groups?.length ? 2 : !f.proposed?.value ? 3 : 4;
  };
  const sorted = [...card.fields].sort((a, b) => priority(a) - priority(b));
  const complete = sorted.length > 0 && sorted.every((f) => f.confirmed) && !issues.length;
  const { confirmed, total } = progress(sorted);
  const active = sorted.find((f) => key(f) === picked) ?? sorted[0];
  const issue = issues.find((i) => i.field === active?.field);
  const proposal = active?.proposed;
  const groups = active?.thread_groups;
  const group = groups?.find((g) => g.evidence_id === pickedSource) ??
    groups?.find((g) => !g.confirmed) ?? groups?.[0];
  const links = useFieldEvidence(active, issue, group?.evidence_id);
  const evidence = links.value ?? [];
  const selected = evidence.find((item) => item.id === (pickedSource ?? active?.accepted?.evidence_ids[0]));
  const source = selected ?? evidence[0];
  const address = source?.address.type === "pdf" ? source.address : undefined;
  const sameDrawing = source && source.document_version_id === card.drawing_version_id &&
    (!source.execution || source.execution === card.execution) && (!source.figure || source.figure === card.figure);
  const thread = active?.field === "thread";
  const hasOptions = thread && evidence.length > 1;
  const allowedSource = sameDrawing && (!hasOptions || selected) ? source.id : undefined;
  const draft = card.stage === "draft";
  const processing = card.stage === "processing";
  const queued = card.latest_job && ["queued", "running", "retry_wait"].includes(card.latest_job.status);
  const editable = card.available_actions.includes("decide");
  const canDecide = !busy && editable;
  const useSheetCallouts = thread && !draft && !processing && !!links.value && !evidence.length;
  const sheet = useDrawingLayout(useSheetCallouts ? card.drawing_version_id : "", page);
  const callouts = sheet.layout?.callouts ?? [];
  const currentCallout = callouts.find((item) => item.address === selection);
  const calloutText = currentCallout?.text ?? (thread && !selection ? source?.raw_text : null);
  const suggestion = currentCallout?.text ?? (thread && !selection && (!hasOptions || selected) &&
    !proposal?.value && !active?.accepted?.evidence_ids.includes(source?.id) ? source?.raw_text : null);
  const confirmIds = thread && allowedSource ? [allowedSource] : proposal?.evidence_ids;
  const threadConfirmed = card.fields.some((f) => f.field === "thread" &&
    (f.confirmed || f.thread_groups?.some((g) => g.confirmed)));
  const overview = complete && !picked && !manual;

  useEffect(() => {
    if (address) setPage(address.page);
  }, [address, setPage]);

  useEffect(() => {
    if (initialField && window.matchMedia("(max-width: 1080px)").matches) {
      panel.current?.scrollIntoView({ block: "start" });
    }
  }, [initialField]);

  function select(field?: CardField) {
    setPicked(field ? key(field) : undefined);
    setPickedSource(undefined);
    setAsking(false);
    setManual(false);
    setSelection(undefined);
    if (panel.current && panel.current.getBoundingClientRect().top < 0) panel.current.scrollIntoView();
  }

  const submit: Decide = async (item, region) => {
    const success = await decide(item, region);
    if (success) {
      const next = groups?.find((g) => !g.confirmed && g !== group);
      select(next ? active : undefined);
      if (next) setPickedSource(next.evidence_id);
    }
    return success;
  };

  function accept() {
    if (!active || !proposal?.value || !confirmIds?.length || !allowedSource) return;
    void submit({
      action: "confirm", field: active.field, finding_id: issue?.id,
      value: proposal.value, unit: proposal.unit, lower: proposal.lower, upper: proposal.upper,
      scope: proposal.scope, evidence_ids: confirmIds,
    });
  }

  const selectLink = (item: Evidence) => {
    setPickedSource(item.id);
    setSelection(undefined);
    if (item.address.type === "pdf") setPage(item.address.page);
  };

  return (
    <div className="review-grid review-fields-grid">
      <div className="review-left">
        <DrawingViewer version={card.drawing_version_id} page={page}
          goTo={(next) => { setPage(next); setSelection(undefined); }}
          highlight={address} selection={selection} sourceId={source?.id} verified={group?.confirmed ?? !!active?.confirmed}
          onSelect={busy || group || !card.available_actions.includes("extract") ? undefined : setSelection}
          caption={group ? group.value || "Обозначение резьбы" : active ? caption(active, source) : "Чертёж детали"} />
        <Passport card={card} verified={complete} />
      </div>
      <section className="panel review-panel" ref={panel}>
        {draft ? (
          <>
            <h2>Сверка с чертежом</h2>
            {card.available_actions.includes("extract") && <>
              <div className="review-note">
                <Icon name="info" />
                <div><strong>Исполнение {card.execution} · Рис. {card.figure}</strong>
                  <p>Сервис прочитает {selection ? "выделенный фрагмент" : "текущий лист"} и предложит значения. Проверьте каждое по чертежу.</p>
                </div>
              </div>
              <button className="button" disabled={busy} onClick={extract}>
                {busy ? "Запускаем…" : selection ? "Сверить область" : "Начать сверку"}<Icon name="arrow-right" />
              </button>
            </>}
            {sorted.length > 0 && (
              <div>
                <h3>Исходные значения</h3>
                <dl className="review-originals">
                  {sorted.map((f) => <div key={key(f)}><dt>{fieldName(f.field)}</dt><dd>{reading(f)}</dd></div>)}
                </dl>
              </div>
            )}
            {card.available_actions.includes("edit") &&
              <button className="link" disabled={busy} onClick={editCard}>Изменить данные</button>}
          </>
        ) : processing || queued ? (
          <div className="review-wait" role="status">
            <h2>{processing ? "Читаем чертёж" : card.latest_job?.type === "report" ? "Готовим PDF" : "Проверяем изменения"}</h2>
            <progress aria-label="Обработка задания" />
            <p>Можно вернуться к реестру. Обработка продолжится в фоне.</p>
            {processing && card.available_actions.includes("manual_review") &&
              <p>Для самостоятельной сверки перейдите в ручной режим. Текущий анализ будет остановлен.</p>}
          </div>
        ) : (
          <>
            <div className="review-between">
              <h2>{manual ? "Ручная проверка" : overview ? "Сверка завершена" : issues.length ? "Замечания" : "Проверка полей"}</h2>
              {manual ? <span className="badge">Без ИИ</span> : complete ? (
                <span className="badge succeeded">{confirmed} из {total}</span>
              ) : !editable ? <span className="badge">Только просмотр</span> : <span className="badge review">{issues.length ? `${issues.length} открыто`
                : `Проверить · ${total - confirmed}`}</span>}
            </div>
            {overview && <div className="review-note positive">
              <Icon name="circle-check1" />
              <div><strong>Поля чертежа подтверждены</strong>
                <p>{card.selected_tool ? "Инструмент выбран. В разделе «Лист сверки» доступен черновик PDF."
                  : "Значения сохранены в паспорте. Вы можете перейти к выбору инструмента."}</p>
              </div>
            </div>}
            {active && !overview && group && groups && <>
              {links.error && <Failure error={links.error} retry={links.retry} />}
              {source && !sameDrawing && <p role="alert">Выноска относится к другому рисунку или исполнению. Проверьте выбранное исполнение.</p>}
              {issue && <p>{issue.message}{active.raw_value && " Исходная запись — " + active.raw_value}</p>}
              <GroupReview groups={groups} current={group} source={sameDrawing ? source : undefined}
                select={setPickedSource} manual={manual} setManual={setManual} submit={submit}
                card={card} confirmMany={editable && !issue && decideMany ? async (items) => {
                  if (!await decideMany(items)) return false;
                  const accepted = new Set(items.flatMap((item) => item.evidence_ids ?? []));
                  const next = groups.find((g) => !g.confirmed && !accepted.has(g.evidence_id));
                  select(next ? active : undefined);
                  if (next) setPickedSource(next.evidence_id);
                  return true;
                } : undefined}
                busy={busy} editable={editable} tools={card.catalog_snapshot_id ? tools : undefined} />
            </>}
            {active && !overview && !group && (
              <div className={manual ? "review-manual" : "review-issue"} key={key(active)}>
                {manual ? <div className="review-note">
                  <Icon name="info" /><div><strong>Ручной ввод</strong>
                    <p>{guide[active.field] ?? "Сверьте значение с источником."}</p>
                  </div>
                </div> : (
                  <>
                    <div className="review-between">
                      <FieldBadge field={active} issue={issue} />
                      <small>Рис. {card.figure}　/　Исп. {card.execution}</small>
                    </div>
                    <h3>{fieldName(active.field)}</h3>
                    <Comparison field={active} issue={issue} />
                  </>
                )}
                {links.error && <Failure error={links.error} retry={links.retry} />}
                {evidence.length > 1 && (
                  <div className="review-links">
                    {hasOptions && <small>Выберите выноску для этой заявки на метчик.{!proposal?.value && " Перенесите обозначение из нужного фрагмента."}</small>}
                    {evidence.map((item, i) => <button key={item.id} title={item.raw_text ?? undefined}
                      aria-pressed={item.id === (hasOptions ? selected?.id : source?.id) && !selection}
                      onClick={() => selectLink(item)}>{sourceName(item, i, active.field)}</button>)}
                  </div>
                )}
                {sheet.loading && <small role="status">Ищем выноски на листе…</small>}
                {editable && callouts.length > 0 && <div className="review-links">
                  <small>Выберите выноску из PDF или выделите область вручную.</small>
                  {callouts.map((item, index) => (
                    <button key={index} aria-pressed={currentCallout === item} title={item.text}
                      onClick={() => { setSelection(item.address); setManual(true); }}>
                      № {index + 1} · {item.text}
                    </button>
                  ))}
                </div>}
                {calloutText && (
                  <div className="callout-quote">
                    <small>{hasOptions && !selected ? "На выделенном фрагменте" : "Запись на чертеже"}</small>
                    <strong>{calloutText}</strong>
                  </div>
                )}
                {source && !sameDrawing && <small>Источник относится к другому исполнению. Вернитесь к выбранному рисунку.</small>}
                {!manual && !asking && sameDrawing && !selection &&
                  <button className="link" disabled={busy} onClick={() => show(source.id)}>
                    <Icon name="crosshair1" />Открыть фрагмент чертежа
                  </button>}
                {!manual && !asking && !active.confirmed && editable && !links.error && links.value && <>
                  {!source && !selection && <p>{guide[active.field]} Нажмите «Выделить» над чертежом и обведите запись.</p>}
                  {selection && <p>Вы отметили новую область. Введите значение и укажите основание исправления.</p>}
                  {sameDrawing && !selection && !hasOptions && <p>{guide[active.field]}{" "}
                    {canAccept(active) ? "Подтвердите совпадение или исправьте значение." :
                      "Перенесите значение вручную, только если его можно проверить."}</p>}
                </>}
                {editable && (manual ? (
                  <CorrectionForm key={thread ? currentCallout ? callouts.indexOf(currentCallout) : source?.id : undefined}
                    field={active} issue={issue?.id} source={allowedSource} callout={suggestion ?? undefined} busy={!canDecide}
                    selection={selection} submit={submit} cancel={() => setManual(false)} />
                ) : asking && issue ? (
                  <QuestionForm busy={!canDecide} finding={issue.id} recipient={user.display_name}
                    assignee={user.id} submit={submit} cancel={() => setAsking(false)} />
                ) : (
                  <div className="review-options">
                    {!active.confirmed && canAccept(active) && proposal?.value && !selection && (
                      <button className="button" onClick={accept} disabled={!allowedSource || !canDecide}>
                        <Icon name="review-check" />
                        {active.field === "contact_patch" ? "Добавить требование" :
                          active.field === "length" ? "Принять " + formatValue(proposal.value, proposal.unit) : "Подтвердить"}
                      </button>
                    )}
                    <button className={(active.confirmed || canAccept(active)) && !selection ? "cancel" : "button"}
                      disabled={!canDecide} onClick={() => { setManual(true); setAsking(false); }}>
                      {(active.confirmed || canAccept(active)) && !selection ? "Изменить" : "Ввести вручную"}
                    </button>
                    {issue && <button className="link" disabled={!canDecide} onClick={() => setAsking(true)}>Задать вопрос</button>}
                  </div>
                ))}
              </div>
            )}
            <FieldList fields={overview ? sorted : sorted.filter((f) => f !== active).sort((a, b) =>
              priority(a) - priority(b) || Number(b.field === "thread") - Number(a.field === "thread"))}
              busy={busy} editable={editable} select={select} />
            {editable && <div className="review-bottom">
              {manual ? <small>Изменения сохраняются после подтверждения</small> :
                <button className="link" disabled={busy || !card.available_actions.includes("extract")} onClick={extract}>
                  <Icon name="refresh-cw" />{selection ? "Сверить область" : "Повторить анализ"}
                </button>}
              {threadConfirmed && !group && card.catalog_snapshot_id && <button className="button" onClick={() => tools()} disabled={busy}>
                К заявке на метчики<Icon name="arrow-right" />
              </button>}
            </div>}
          </>
        )}
      </section>
      {fragment && <EvidenceDialog id={fragment} close={() => show(undefined)} />}
    </div>
  );
}
