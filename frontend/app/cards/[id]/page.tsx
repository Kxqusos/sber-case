"use client";

import Image from "next/image";
import { useParams } from "next/navigation";
import { ReviewWorkspace } from "@/components/review-workspace";
import "@/styles/review.css";
import { useCallback, useState } from "react";
import { ApiError, contentUrl, getCard, listSnapshots, previewUrl, updateCard, type Card } from "@/lib/api";
import { CardFields, clean } from "@/components/card-fields";
import { message, useCommandKey, useRequest } from "@/components/requests";
import { BackLink, dateTime, Failure, numberOf, Status } from "@/components/ui";

const fields: Record<string, string> = {
  length: "Длина", contact_patch: "Прилегание", material: "Материал", mass: "Масса",
};

export default function DetailPage() {
  const { id } = useParams<{ id: string }>();
  const load = useCallback(() => getCard(id), [id]);
  const { value, error, retry } = useRequest(load);

  if (value && value.card.available_actions.length) {
    return <ReviewWorkspace key={id} initial={value} renderDetails={(current, reload, edit) => (
      <CardDetail key={current.etag} {...current} reload={reload} edit={edit} />
    )} />;
  }

  return (
    <>
      <BackLink />
      {error ? <Failure error={error} retry={retry} /> : !value ? (
        <p role="status" className="notice">Открываем проверку…</p>
      ) : <CardDetail {...value} reload={retry} />}
    </>
  );
}

function CardDetail({ card, etag, reload, edit = false }: { card: Card; etag: string; reload: () => void; edit?: boolean }) {
  const [unavailable, setUnavailable] = useState(false);
  const [editing, setEditing] = useState(edit);
  const [details, setDetails] = useState(clean(card));
  const [error, setError] = useState("");
  const [stale, setStale] = useState(false);
  const [busy, setBusy] = useState(false);
  const commandKey = useCommandKey();
  const snapshots = useRequest(listSnapshots);
  const snapshot = snapshots.value?.find((item) => item.id === card.catalog_snapshot_id);
  const canEdit = card.available_actions.includes("edit");
  const valid = Object.values(clean(details)).every(Boolean);
  const changed = JSON.stringify(clean(details)) !== JSON.stringify(clean(card));

  async function save(event: React.FormEvent) {
    event.preventDefault();
    if (!valid || !changed || busy || stale) return;
    setError("");
    setBusy(true);
    const patch = clean(details);
    try {
      await updateCard(card.id, patch, etag, commandKey(patch));
      reload();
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
          <h2>Карточка проверки</h2>
          {editing ? (
            <form onSubmit={save}>
              <fieldset disabled={busy} className="card-form">
                <CardFields value={details} change={setDetails} />
                {error && <p role="alert">{error}</p>}
                {stale && <button className="link" type="button" onClick={reload}>Загрузить актуальную версию</button>}
                <div className="actions">
                  <button type="button" className="cancel" onClick={() => {
                    setEditing(false);
                    setError("");
                    setStale(false);
                    setDetails(clean(card));
                  }}>Отмена</button>
                  <button type="submit" className="button" disabled={!valid || !changed || busy || stale}>
                    {busy ? "Сохраняем…" : "Сохранить"}
                  </button>
                </div>
              </fieldset>
            </form>
          ) : (
            <>
              <dl>
                <dt>Исполнение</dt><dd>{card.execution}</dd>
                <dt>Рисунок</dt><dd>{card.figure}</dd>
                <dt>Снимок склада</dt>
                <dd>{!card.catalog_snapshot_id ? "Не выбран" : snapshot
                  ? snapshot.as_of.split("-").reverse().join(".") : card.catalog_snapshot_id}</dd>
                <dt>Изменено</dt><dd>{dateTime(card.updated_at)} МСК</dd>
              </dl>
              {!!card.fields.length && (
                <>
                  <h3>Исходные значения</h3>
                  <dl>
                    {card.fields.map(({ field, raw_value, unit, scope }) => (
                      <div className="field-value" key={`${field}-${scope}`}>
                        <dt>{fields[field] ?? field}</dt>
                        <dd>{raw_value === null ? "Не указано" : [raw_value, unit === "mm" ? "мм" : unit].join(" ")}</dd>
                      </div>
                    ))}
                  </dl>
                </>
              )}
              {!!card.findings.length && (
                <div>
                  <h3>Замечания</h3>
                  {card.findings.map((item) => (
                    <p key={item.id}>{item.field && <b>{fields[item.field] ?? item.field}. </b>}{item.message}</p>
                  ))}
                </div>
              )}
              {card.stage === "issued" && card.content_url?.startsWith("/api/v1/projects/") && (
                <a className="link" href={card.content_url}>Скачать учебный лист</a>
              )}
              {canEdit && <button className="button" onClick={() => setEditing(true)}>Изменить данные</button>}
            </>
          )}
          <p>{canEdit
            ? "При смене исполнения или рисунка потребуется повторить сверку."
            : "Учебная карточка для просмотра. Исходный файл содержит демонстрационные данные."}</p>
        </section>
      </div>
    </>
  );
}
