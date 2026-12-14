"use client";

import Link from "next/link";
import { useCallback, useState } from "react";
import { Inventory } from "@/components/inventory";
import { RuleCatalogue } from "@/components/rules";
import { TimeStandards } from "@/components/time-standards";
import { DocumentSearch } from "@/components/document-search";
import "@/styles/sources.css";
import { contentUrl, listDocuments, type Schema } from "@/lib/api";
import { useRequest } from "@/components/requests";
import { dateTime, Failure, fileInfo, Icon, NewCardLink, Pager, Tile } from "@/components/ui";

const statusNames = {
  queued: "В очереди", running: "Обработка", retry_wait: "Ожидает повтора",
  succeeded: "Загружен", failed: "Ошибка", cancelled: "Отменён",
};
const tabs = [
  ["documents", "Документы"],
  ["stock", "Склад"],
  ["timing", "Нормативы времени"],
  ["rules", "ГОСТ и правила"],
  ["search", "Поиск"],
] as const;
type SourceTab = typeof tabs[number][0];
type FileVersion = Schema["DocumentVersion"];
const documentKinds: Record<FileVersion["kind"], string> = {
  drawing: "Чертёж", equipment: "Оборудование", inventory: "Склад", handbook: "Методическое пособие",
};

export default function Sources() {
  const [tab, setTab] = useState<SourceTab>("documents");
  const [document, setDocument] = useState<FileVersion>();
  const [handbook, setHandbook] = useState(false);
  const back = () => setTab("documents");
  if (tab === "rules") return (
    <>
      <button className="back" onClick={back}><Icon name="sources-back" />Все источники</button>
      <h1 className="rules-title">ГОСТ и правила проверки</h1>
      <RuleCatalogue back={back} />
    </>
  );
  return (
    <>
      <div className="page-title">
        <h1>Источники</h1>
        <NewCardLink />
      </div>
      <nav className="sources-tabs" aria-label="Виды источников">
        {tabs.map(([id, label]) => (
          <button key={id} aria-current={tab === id ? "page" : undefined}
            onClick={() => { setTab(id); setDocument(undefined); setHandbook(false); }}>{label}</button>
        ))}
      </nav>
      {tab === "documents" && <Documents search={(file) => {
        setDocument(file);
        setHandbook(!file || file.kind === "handbook");
        setTab("search");
      }} />}
      {tab === "documents" && <details className="panel source-library">
        <summary>Открытые чертежи и стандарты</summary>
        <p>Ссылки открываются отдельно. Эти документы служат для сверки и не участвуют в расчёте вашей детали.</p>
        <a href="https://ela.kpi.ua/server/api/core/bitstreams/cdedcf78-0b21-4b87-a285-dd9aef27ab1d/content#page=83"
          target="_blank" rel="noopener noreferrer">Корпус · резьбовые отверстия на разных разрезах, с. 83</a>
        <a href="https://rirorzn.ru/upload/iblock/565/565dba9c5c28c1b70e5c4972e89e4593.pdf#page=29"
          target="_blank" rel="noopener noreferrer">Корпуса и кронштейн · группы отверстий на фланцах, с. 29</a>
        <a href="https://protect.gost.ru/gost/details/62de9da6-e1a7-4023-955e-7dd9777eaab6"
          target="_blank" rel="noopener noreferrer">ГОСТ 2.307-2011 · размеры и предельные отклонения, пп. 5.54–5.55</a>
        <a href="https://protect.gost.ru/gost/details/11e71aab-c940-4221-97e1-498eb2563f31"
          target="_blank" rel="noopener noreferrer">ГОСТ 3.1118-82 · маршрутные карты</a>
        <a href="https://protect.gost.ru/gost/details/c143b806-c7bf-4234-9f35-466cfb73594e"
          target="_blank" rel="noopener noreferrer">ГОСТ 3.1103-2011 · основные надписи</a>
      </details>}
      {tab === "stock" && <Inventory />}
      {tab === "timing" && <TimeStandards />}
      {tab === "search" && <DocumentSearch key={document?.id ?? String(handbook)} document={document}
        initialScope={handbook ? "handbook" : "project"} />}
    </>
  );
}

function Documents({ search }: { search: (file?: FileVersion) => void }) {
  const [cursors, setCursors] = useState<string[]>([]);
  const load = useCallback(() => listDocuments(cursors.at(-1)), [cursors]);
  const { value, error, retry } = useRequest(load);

  return (
    <section className="panel">
      <div className="documents-title">
        <h2>Документы проекта</h2>
        <div className="source-actions">
          <button type="button" className="link" onClick={() => search()}><Icon name="book-open" />Найти в пособии</button>
          <button type="button" className="link" onClick={retry}>Обновить</button>
        </div>
      </div>
      {error ? <Failure error={error} retry={retry} /> : !value ? (
        <p className="notice" role="status">Загружаем документы…</p>
      ) : !value.items.length ? (
        <p className="notice">Документов пока нет. Загрузите PDF при создании паспорта детали.</p>
      ) : (
        <>
          {value.items.map(({ id, latest_version: file }) => (
            <div className="document" key={id}>
              <span className="name">
                {file.kind === "handbook" ? <span className="tile"><Icon name="book-open" /></span> : <Tile />}
                <span>
                  <strong>{file.filename}</strong>
                  <small>{documentKinds[file.kind]}　·　{fileInfo(file.size_bytes, file.pages)}</small>
                </span>
              </span>
              <span className={`badge ${file.status}`}>{statusNames[file.status]}</span>
              <time dateTime={file.updated_at}>{dateTime(file.updated_at)} МСК</time>
              {file.status === "succeeded" && <span className="source-actions">
                {file.kind === "equipment" && file.searchable !== false && (
                  <Link href={"/sources/equipment/" + encodeURIComponent(file.id)} className="link">Сверить строки</Link>
                )}
                {(file.media_type === "application/pdf" || file.kind === "handbook") && file.searchable !== false && (
                  <button className="link" onClick={() => search(file)}>Найти в документе</button>
                )}
                <a className="link" target="_blank" rel="noopener noreferrer" href={contentUrl(file.id)}>
                  {file.kind === "handbook" ? "Скачать DjVu" : file.media_type === "application/pdf" ? "Скачать PDF" : "Скачать XLSX"}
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
