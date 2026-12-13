"use client";

import Link from "next/link";
import { useCallback, useState } from "react";
import { Inventory } from "@/components/inventory";
import { RuleCatalogue } from "@/components/rules";
import { DocumentSearch } from "@/components/document-search";
import "@/styles/sources.css";
import { contentUrl, listDocuments, type Schema } from "@/lib/api";
import { useRequest } from "@/components/requests";
import { dateTime, Failure, fileInfo, Icon, NewCardLink, Pager, Tile } from "@/components/ui";
import { useWorkspace } from "@/components/workspace";

const statusNames = {
  queued: "В очереди", running: "Обработка", retry_wait: "Ожидает повтора",
  succeeded: "Загружен", failed: "Ошибка", cancelled: "Отменён",
};
const tabs = [
  ["documents", "Документы"],
  ["stock", "Склад инструмента"],
  ["rules", "Правила проверки"],
  ["search", "Поиск по документам"],
] as const;
type SourceTab = typeof tabs[number][0];
type FileVersion = Schema["DocumentVersion"];

export default function Sources() {
  const { project } = useWorkspace();
  const [tab, setTab] = useState<SourceTab>("documents");
  const [document, setDocument] = useState<FileVersion>();
  const back = () => setTab("documents");
  if (tab === "rules") return (
    <>
      <button className="back" onClick={back}><Icon name="sources-back" />Все источники</button>
      <h1 className="rules-title">Правила проверки</h1>
      <RuleCatalogue back={back} />
    </>
  );
  return (
    <>
      <div className="page-title">
        <div><h1>Источники</h1><p>{project.name}　/　Документы и справочники</p></div>
        <NewCardLink />
      </div>
      <nav className="sources-tabs" aria-label="Виды источников">
        {tabs.map(([id, label]) => (
          <button key={id} aria-current={tab === id ? "page" : undefined}
            onClick={() => { setTab(id); setDocument(undefined); }}>{label}</button>
        ))}
      </nav>
      {tab === "documents" && <Documents search={(file) => { setDocument(file); setTab("search"); }} />}
      {tab === "stock" && <Inventory />}
      {tab === "search" && <DocumentSearch key={document?.id} document={document} />}
    </>
  );
}

function Documents({ search }: { search: (file: FileVersion) => void }) {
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
                  <small>{file.kind === "equipment" ? "Оборудование" : file.kind === "drawing" ? "Чертёж" : "Склад"}　·　{fileInfo(file.size_bytes, file.pages)}</small>
                </span>
              </span>
              <span className={`badge ${file.status}`}>{statusNames[file.status]}</span>
              <time dateTime={file.updated_at}>{dateTime(file.updated_at)} МСК</time>
              {file.status === "succeeded" && <span className="source-actions">
                {file.kind === "equipment" && file.searchable !== false && (
                  <Link href={"/sources/equipment/" + encodeURIComponent(file.id)} className="link">Сверить строки</Link>
                )}
                {file.media_type === "application/pdf" && file.searchable !== false && (
                  <button className="link" onClick={() => search(file)}>Найти в документе</button>
                )}
                <a className="link" target="_blank" rel="noopener noreferrer" href={contentUrl(file.id)}>
                  {file.media_type === "application/pdf" ? "Скачать PDF" : "Скачать XLSX"}
                </a>
              </span>}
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
