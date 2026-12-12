import { useCallback, useEffect, useRef, useState } from "react";
import { contentUrl, json, projectPath, type Card, type Document, type Page, type Schema } from "@/lib/api";
import { useDrawingLayout } from "@/lib/drawing";
import { EvidenceDialog } from "./evidence-dialog";
import { message, useRequest } from "./requests";
import { Failure, Icon, numberOf, plural } from "./ui";
import "@/styles/document-search.css";

type SearchItem = Schema["SearchItem"];
type SearchResult = Schema["SearchResult"];
type SearchRequest = Schema["SearchRequest"];
type SearchMode = Schema["SearchMode"];
type FileVersion = Schema["DocumentVersion"];
type Props = { card?: Card; document?: FileVersion };
const modes: Record<SearchMode, string> = {
  text: "По тексту", vector: "По смыслу · WeMM", hybrid: "Комбинированный",
};
const answerTitles = {
  grounded: "Ответ по документам", insufficient: "Недостаточно данных",
  conflict: "Источники расходятся", unavailable: "Ответ недоступен",
};

function searchStatus() {
  return json<Schema["SearchStatus"]>(projectPath + "/search/status");
}

function IndexStatus() {
  const { value, error, retry } = useRequest(searchStatus);
  const vectors = value && value.model_configured && value.extension && value.vectors > 0;
  return (
    <section className="panel search-index">
      <div className="review-between">
        <h2>Индекс проекта</h2>
        <button type="button" className="link" onClick={retry}><Icon name="refresh-cw" />Обновить</button>
      </div>
      {error ? <Failure error={error} retry={retry} /> : !value ?
        <p role="status">Проверяем доступность источников…</p> : (
          <>
            <dl>
              <dt>Документы</dt><dd>{value.indexed} из {value.documents}</dd>
              <dt>Фрагменты</dt><dd>{value.chunks}</dd>
              <dt>Векторы WeMM</dt><dd>{value.vectors}</dd>
            </dl>
            {!value.documents ? <p>Загрузите исходный PDF. Учебные образцы из начального реестра в поиск не входят.</p> :
              value.failed > 0 ? <p className="index-warning">Не удалось проиндексировать документы · {value.failed}</p> :
              value.indexed < value.documents && <p>Индексация продолжается. Часть источников пока недоступна.</p>}
            {!!value.documents && (!vectors ? <p>Семантический поиск пока недоступен. Используйте поиск по тексту.</p> :
              value.vectors < value.chunks && <p>Векторы готовы для части документов. При неполном индексе поиск перейдёт на текст.</p>)}
            {value.failed_vectors > 0 && <p className="index-warning">
              Не удалось построить векторы для {value.failed_vectors} фрагм. Поиск по тексту доступен.
            </p>}
            <details>
              <summary>Версии индекса и модели</summary>
              <p>{value.index_version}</p>
              <p>{value.model_version}</p>
            </details>
          </>
        )}
    </section>
  );
}

function DocumentFilter({ file, execution, select, change }: {
  file?: FileVersion; execution: string; select: (file?: FileVersion) => void; change: (code: string) => void;
}) {
  const [cursor, setCursor] = useState<string>();
  const load = useCallback(() => json<Page<Document>>(
    projectPath + "/documents?limit=100" + (cursor ? "&cursor=" + encodeURIComponent(cursor) : ""),
  ), [cursor]);
  const { value, error, retry } = useRequest(load);
  const available = value?.items.map((item) => item.latest_version)
    .filter((v) => v.searchable !== false && v.status === "succeeded" && v.media_type === "application/pdf") ?? [];
  if (file && !available.some((v) => v.id === file.id)) available.unshift(file);
  const analysis = useDrawingLayout(file?.kind === "drawing" ? file.id : "");

  return (
    <>
      <label>Документ
        <select value={file?.id ?? ""} onChange={(e) => {
          if (e.target.value === "#more") setCursor(value?.next_cursor ?? undefined);
          else if (e.target.value === "#start") setCursor(undefined);
          else select(available.find((f) => f.id === e.target.value));
        }}>
          <option value="">Все документы проекта</option>
          {available.map((v) => <option value={v.id} key={v.id}>{v.filename} · Ред. {v.revision}</option>)}
          {cursor && <option value="#start">К началу списка</option>}
          {value?.next_cursor && <option value="#more">Следующие документы…</option>}
        </select>
      </label>
      {error && <Failure error={error} retry={retry} />}
      {!!analysis.layout?.variants.length && <label>Исполнение
        <select value={execution} onChange={(e) => change(e.target.value)}>
          <option value="">Все исполнения</option>
          {analysis.layout.variants.map((v) => <option value={v.execution} key={v.execution}>{v.execution} · Рис. {v.figure}</option>)}
        </select>
      </label>}
      {analysis.error && <Failure error={analysis.error} retry={analysis.retry} />}
    </>
  );
}

function SearchHit({ item, number, cited, open }: {
  item: SearchItem; number: number; cited: boolean; open: () => void;
}) {
  const { table, row_number, clause, conflict, conflict_rows } = item.metadata;
  const parts = [
    "Лист " + item.address.page, table && "Таблица " + table, row_number && "Строка " + row_number,
    item.execution && "Исп. " + item.execution, item.figure && "Рис. " + item.figure,
    clause && "Пункт " + clause,
  ];
  return (
    <article className={`query-hit${cited ? " cited" : ""}`}>
      <div className="review-between">
        <h3><span>{number}</span>{item.filename}</h3>
        {cited && <span className="badge succeeded">В ответе</span>}
      </div>
      <small>{parts.filter(Boolean).join("　·　")}</small>
      <p>{item.text}</p>
      {conflict === "true" && conflict_rows && (
        <small className="index-warning">Разные ограничения для одной модели. Сверьте строки {conflict_rows.split(",").join(", ")}.</small>
      )}
      <div className="history-links">
        <button className="link" onClick={open}><Icon name="crosshair1" />Открыть фрагмент</button>
        <a className="link" href={contentUrl(item.document_version_id)}>Скачать PDF</a>
      </div>
    </article>
  );
}

function SearchResults({ result, requestedAnswer }: { result: SearchResult; requestedAnswer: boolean }) {
  const [source, setSource] = useState<string>();
  const { answer, items } = result;
  const citations = new Set(answer?.evidence_ids ?? []);
  const supported = answer && answer.evidence_ids.every((id) => items.some((item) => item.evidence_id === id)) &&
    (answer.status !== "grounded" || citations.size > 0) && (answer.status !== "conflict" || citations.size >= 2);

  return (
    <section className="panel query-results" aria-label="Результаты поиска">
      <div className="review-between">
        <h2>{plural(items.length, "фрагмент", "фрагмента", "фрагментов")}</h2>
        <small>{modes[result.used_mode]}</small>
      </div>
      {result.warning && <p className="index-warning" role="status">{result.warning}</p>}
      {requestedAnswer && (
        <div className={`query-answer${supported && answer.status === "grounded" ? "" : " caution"}`}>
          <h3>{supported ? answerTitles[answer.status] : "Нет подтверждённого ответа"}</h3>
          <p>{supported ? answer.text : "Для ответа нужны проверяемые основания. Уточните вопрос или выберите другой документ."}</p>
          {supported && !!citations.size && <div className="history-links">
            {items.map((item, index) => citations.has(item.evidence_id) && (
              <button type="button" className="link" key={item.evidence_id}
                onClick={() => setSource(item.evidence_id)}>Источник {index + 1}</button>
            ))}
          </div>}
        </div>
      )}
      {!items.length && <p className="notice">Фрагменты не найдены. Проверьте обозначение, область поиска и состояние индекса.</p>}
      {items.map((item, index) => (
        <SearchHit item={item} number={index + 1} key={item.evidence_id}
          cited={!!supported && citations.has(item.evidence_id)} open={() => setSource(item.evidence_id)} />
      ))}
      {source && <EvidenceDialog id={source} close={() => setSource(undefined)} />}
    </section>
  );
}

/** Submit only on demand. Questions never enter URLs, local storage or navigation history. */
export function DocumentSearch({ card, document }: Props) {
  const [file, setFile] = useState(document);
  const [execution, setExecution] = useState("");
  const [query, setQuery] = useState("");
  const [mode, setMode] = useState<SearchMode>("hybrid");
  const [answer, setAnswer] = useState(true);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<SearchResult>();
  const current = useRef<AbortController | null>(null);
  useEffect(() => () => current.current?.abort(), []);

  function clear() {
    current.current?.abort();
    setBusy(false);
    setResult(undefined);
    setError("");
  }

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (!query.trim() || busy) return;
    clear();
    const controller = new AbortController();
    current.current = controller;
    setBusy(true);
    const data: SearchRequest = {
      query: query.trim(), mode, answer,
      ...(card ? { card_id: card.id } : {
        ...(file && { document_version_id: file.id }), ...(execution && { execution }),
      }),
    };
    try {
      const response = await json<SearchResult>(projectPath + "/search", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data), signal: controller.signal,
      });
      if (!controller.signal.aborted) setResult(response);
    } catch (reason) {
      if (!controller.signal.aborted) setError(message(reason));
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  return (
    <div className="review-grid search-grid">
      <div className="query-work">
        <section className="panel query-panel">
          <h2>Поиск по документам</h2>
          {card && <p>{numberOf(card.series_id)}　·　{card.name}　·　Исп. {card.execution}　·　Рис. {card.figure}</p>}
          <form onSubmit={submit}>
            <label htmlFor="document-query">Вопрос или ключевые слова</label>
            <div className="query-input">
              <textarea name="query" id="document-query" rows={2} maxLength={500}
                value={query} onChange={(e) => { clear(); setQuery(e.target.value); }}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) e.currentTarget.form?.requestSubmit();
                }}
                placeholder="Например, какие требования указаны для обработки поверхности?" />
              <button className="button" disabled={!query.trim() || busy}>Найти<Icon name="arrow-right" /></button>
            </div>
            <div className="query-options">
              {!card && <DocumentFilter file={file} execution={execution}
                select={(next) => { clear(); setFile(next); setExecution(""); }}
                change={(code) => { clear(); setExecution(code); }} />}
              <label>Способ поиска
                <select value={mode} onChange={(e) => { clear(); setMode(e.target.value as SearchMode); }}>
                  {Object.entries(modes).map(([id, name]) => <option key={id} value={id}>{name}</option>)}
                </select>
              </label>
              <label className="query-toggle">
                <input type="checkbox" checked={answer} onChange={(e) => { clear(); setAnswer(e.target.checked); }} />
                Сформировать ответ
              </label>
            </div>
          </form>
        </section>
        {error && <div className="panel notice" role="alert">{error}<button className="link" onClick={clear}>Закрыть</button></div>}
        {busy && <div className="panel notice" role="status">
          {answer ? "Ищем фрагменты и готовим ответ…" : "Ищем фрагменты…"}
          <button type="button" className="link" onClick={clear}>Отменить</button>
        </div>}
        {result && <SearchResults result={result} requestedAnswer={answer} />}
      </div>
      <aside className="query-side">
        <section className="panel query-guide">
          <h2>Область поиска</h2>
          <p>{card ? "Чертёж этой карточки, выбранное исполнение и общие сведения об оборудовании. Чтобы сравнить исполнения, откройте поиск в разделе «Источники»." :
            "Уточните обозначение детали, номер рисунка или пункт требования. Для сравнения исполнений выберите один чертёж и оставьте все исполнения."}</p>
          <div className="rule-note"><Icon name="info" />
            <div><strong>Проверяйте первоисточник</strong>
              <p>Откройте фрагмент и сверьте значения с оригиналом перед принятием решения.</p></div>
          </div>
        </section>
        <IndexStatus />
      </aside>
    </div>
  );
}
