"use client";

import Image from "next/image";
import { useParams } from "next/navigation";
import { ReviewWorkspace } from "@/components/review-workspace";
import { useCallback, useState } from "react";
import { ApiError, contentUrl, getCard, listSnapshots, previewUrl, updateCard, type Card } from "@/lib/api";
import { useDrawingLayout } from "@/lib/drawing";
import { fieldName, formatValue, type Version } from "@/lib/review";
import { BatchSize, CardFields, clean, validBatchSize, validDetails } from "@/components/card-fields";
import { message, useCommandKey, useRequest } from "@/components/requests";
import { BackLink, dateTime, Failure, numberOf, Status } from "@/components/ui";

export default function DetailPage() {
  const { id } = useParams<{ id: string }>();
  const load = useCallback(() => getCard(id), [id]);
  const { value, error, retry } = useRequest(load);

  if (value && value.card.available_actions.length) {
    return <ReviewWorkspace key={id} initial={value} renderDetails={(current, reload, edit, rerun) => (
      <CardDetail key={current.etag} {...current} reload={reload} edit={edit} rerun={rerun} />
    )} />;
  }

  return (
    <>
      <BackLink />
      {error ? <Failure error={error} retry={retry} /> : !value ? (
        <p role="status" className="notice">Открываем паспорт детали…</p>
      ) : <CardDetail {...value} reload={retry} />}
    </>
  );
}

function CardDetail({ card, etag, reload, edit = false, rerun }: {
  card: Card; etag: string; reload: () => void; edit?: boolean; rerun?: (saved: Version) => void;
}) {
  const [unavailable, setUnavailable] = useState(false);
  const [editing, setEditing] = useState(edit);
  const [details, setDetails] = useState(clean(card));
  const [batch, setBatch] = useState(card.batch_size?.toString() ?? "");
  const [error, setError] = useState("");
  const [stale, setStale] = useState(false);
  const [busy, setBusy] = useState(false);
  const commandKey = useCommandKey();
  const snapshots = useRequest(listSnapshots);
  const snapshot = snapshots.value?.find((item) => item.id === card.catalog_snapshot_id);
  const canEdit = card.available_actions.includes("edit");
  const analysis = useDrawingLayout(editing ? card.drawing_version_id : "");
  const valid = validDetails(details, analysis) && validBatchSize(batch);
  const batchSize = batch ? Number(batch) : null;
  const batchChanged = batchSize !== (card.batch_size ?? null);
  const changed = batchChanged || JSON.stringify(clean(details)) !== JSON.stringify(clean(card));
  const newVariant = clean(details).execution !== card.execution || clean(details).figure !== card.figure;

  async function save(event: React.FormEvent) {
    event.preventDefault();
    if (!valid || !changed || busy || stale) return;
    setError("");
    setBusy(true);
    const patch = { ...clean(details), ...(batchChanged && { batch_size: batchSize }) };
    const shouldRun = (event.nativeEvent as SubmitEvent).submitter?.getAttribute("value") === "rerun";
    try {
      const saved = await updateCard(card.id, patch, etag, commandKey(patch));
      if (shouldRun && rerun) rerun(saved);
      else reload();
    } catch (reason) {
      setError(message(reason));
      setStale(reason instanceof ApiError && reason.status === 412);
      setBusy(false);
    }
  }

  return (
    <>
      {!card.available_actions.length && <div className="card-title">
        <h1>{card.name}</h1>
        <Status stage={card.stage} />
      </div>}
      <p>{numberOf(card.series_id)}　·　Редакция {card.revision}　·　Версия {card.version}</p>
      <div className="detail">
        <section className="panel preview">
          <div>
            <h2>Чертёж детали</h2>
            <a className="link" href={contentUrl(card.drawing_version_id)} target="_blank" rel="noopener noreferrer">
              Скачать PDF
            </a>
          </div>
          {unavailable ? <p className="notice">Предпросмотр недоступен. Откройте оригинал PDF.</p> : (
            <Image unoptimized width={1000} height={700} src={previewUrl(card.drawing_version_id)}
              onError={() => setUnavailable(true)} alt="Первый лист чертежа" />
          )}
        </section>
        <section className="panel properties">
          <h2>{card.sample ? "Учебный пример" : "Реквизиты детали"}</h2>
          {editing ? (
            <form onSubmit={save}>
              <fieldset disabled={busy} className="card-form">
                <CardFields value={details} change={setDetails} version={card.drawing_version_id} analysis={analysis} />
                <BatchSize value={batch} change={setBatch} />
                {newVariant && <p className="variant-change">
                  Смена исполнения или рисунка сбросит предложения, подтверждения и выбор инструмента.
                  {card.plan_edit && " Сохранённый маршрут с назначениями останется только в истории."}
                  Исходные значения останутся в паспорте.
                </p>}
                {error && <p role="alert">{error}</p>}
                {stale && <button className="link" type="button" onClick={reload}>Загрузить актуальную версию</button>}
                <div className="actions edit-actions">
                  <button type="button" className="cancel" onClick={() => {
                    setEditing(false);
                    setError("");
                    setStale(false);
                    setDetails(clean(card));
                    setBatch(card.batch_size?.toString() ?? "");
                  }}>Отмена</button>
                  <button type="submit" className={newVariant && rerun ? "link" : "button"} disabled={!valid || !changed || busy || stale}>
                    {busy ? "Сохраняем…" : "Сохранить"}
                  </button>
                  {newVariant && rerun && <button type="submit" value="rerun" className="button"
                    disabled={!valid || busy || stale}>Сохранить и сверить</button>}
                </div>
              </fieldset>
            </form>
          ) : (
            <>
              <dl>
                <dt>Исполнение</dt><dd>{card.execution}</dd>
                <dt>Рисунок</dt><dd>{card.figure}</dd>
                <dt>Размер партии</dt><dd>{card.batch_size ? card.batch_size.toLocaleString("ru-RU") + " шт." : "Не указан"}</dd>
                <dt>Снимок склада</dt>
                <dd>{!card.catalog_snapshot_id ? "Не выбран" : snapshot
                  ? snapshot.as_of.split("-").reverse().join(".") : card.catalog_snapshot_id}</dd>
                <dt>Изменено</dt><dd>{dateTime(card.updated_at)} МСК</dd>
              </dl>
              {card.fields.some((field) => field.raw_value != null) && (
                <>
                  <h3>Исходные значения</h3>
                  <dl>
                    {card.fields.filter((item) => item.raw_value != null).map(({ field, raw_value, unit, scope }) => (
                      <div className="field-value" key={`${field}-${scope}`}>
                        <dt>{fieldName(field)}</dt>
                        <dd>{formatValue(raw_value, unit)}</dd>
                      </div>
                    ))}
                  </dl>
                </>
              )}
              {!!card.findings.length && (
                <div>
                  <h3>Замечания</h3>
                  {card.findings.map((item) => (
                    <p key={item.id}>{item.field && <b>{fieldName(item.field)}. </b>}{item.message}</p>
                  ))}
                </div>
              )}
              {card.stage === "issued" && card.content_url?.startsWith("/api/v1/projects/") && (
                <a className="link" href={card.content_url}>Скачать учебный лист</a>
              )}
              {canEdit && <button className="button" onClick={() => setEditing(true)}>Изменить данные</button>}
            </>
          )}
          {!editing && <p>{card.sample ? "Пример доступен для просмотра. Для анализа загрузите свой учебный чертёж."
            : canEdit ? "Размер партии можно изменить без повторного анализа. При смене исполнения или рисунка потребуется новая сверка."
            : "Реквизиты доступны только для просмотра."}</p>}
        </section>
      </div>
    </>
  );
}
