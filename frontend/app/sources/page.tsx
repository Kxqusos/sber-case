"use client";

import { useCallback, useState } from "react";
import { Inventory } from "@/components/inventory";
import "@/styles/sources.css";
import { contentUrl, listDocuments } from "@/lib/api";
import { useRequest } from "@/components/requests";
import { dateTime, Failure, fileInfo, NewCardLink, Pager, Tile } from "@/components/ui";
import { useWorkspace } from "@/components/workspace";

const statusNames = {
  queued: "В очереди", running: "Обработка", retry_wait: "Ожидает повтора",
  succeeded: "Загружен", failed: "Ошибка", cancelled: "Отменён",
};

export default function Sources() {
  const { project } = useWorkspace();
  const [inventory, setInventory] = useState(false);
  return (
    <>
      <div className="page-title">
        <div><h1>Источники</h1><p>{project.name}　/　Документы и справочники</p></div>
        <NewCardLink />
      </div>
      <nav className="sources-tabs" aria-label="Виды источников">
        <button aria-current={!inventory ? "page" : undefined} onClick={() => setInventory(false)}>Чертежи</button>
        <button aria-current={inventory ? "page" : undefined} onClick={() => setInventory(true)}>Склад инструмента</button>
      </nav>
      {inventory ? <Inventory /> : <Documents />}
    </>
  );
}

function Documents() {
  const [cursors, setCursors] = useState<string[]>([]);
  const load = useCallback(() => listDocuments(cursors.at(-1)), [cursors]);
  const { value, error, retry } = useRequest(load);

  return (
    <section className="panel">
      <div className="documents-title">
        <h2>Документы проекта</h2>
        <button type="button" className="link" onClick={retry}>Обновить</button>
      </div>
      {error ? <Failure error={error} retry={retry} /> : !value ? (
        <p className="notice" role="status">Загружаем документы…</p>
      ) : !value.items.length ? (
        <p className="notice">Документов пока нет. Загрузите PDF при создании проверки.</p>
      ) : (
        <>
          {value.items.map(({ id, latest_version: file }) => (
            <div className="document" key={id}>
              <span className="name">
                <Tile />
                <span>
                  <strong>{file.filename}</strong>
                  <small>{fileInfo(file.size_bytes, file.pages)}</small>
                </span>
              </span>
              <span className={`badge ${file.status}`}>{statusNames[file.status]}</span>
              <time dateTime={file.updated_at}>{dateTime(file.updated_at)} МСК</time>
              {file.status === "succeeded" && (
                <a className="link" target="_blank" rel="noopener noreferrer" href={contentUrl(file.id)}>
                  {file.media_type === "application/pdf" ? "Скачать PDF" : "Скачать XLSX"}
                </a>
              )}
            </div>
          ))}
          <Pager cursors={cursors} change={setCursors} next={value.next_cursor}>
            На странице · {value.items.length}
          </Pager>
        </>
      )}
    </section>
  );
}
