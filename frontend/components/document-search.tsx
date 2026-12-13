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
type Scope = NonNullable<SearchRequest["scope"]>;
type Props = { card?: Card; document?: FileVersion; initialScope?: Scope; initialQuery?: string; reference?: Schema["MethodReference"] };
const examples = [
  "От чего зависит выбор заготовки?",
  "Как выбрать станок для операции?",
  "Как определить припуск на обработку?",
  "Из чего состоит техническая норма времени?",
];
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
            {!value.documents ? <p>В проекте пока нет документов для поиска. Учебные образцы из начального реестра в индекс не входят.</p> :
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

function DocumentFilter({ file, execution, select, change, handbook }: {
  file?: FileVersion; execution: string; select: (file?: FileVersion) => void; change: (code: string) => void;
  handbook: boolean;
}) {
  const [cursor, setCursor] = useState<string>();
  const load = useCallback(() => json<Page<Document>>(
    projectPath + "/documents?limit=100" + (cursor ? "&cursor=" + encodeURIComponent(cursor) : ""),
  ), [cursor]);
  const { value, error, retry } = useRequest(load);
  const available = value?.items.map((item) => item.latest_version)
    .filter((v) => v.searchable !== false && v.status === "succeeded" &&
      (handbook ? v.kind === "handbook" : v.media_type === "application/pdf" && v.kind !== "handbook")) ?? [];
  if (file && !available.some((v) => v.id === file.id)) available.unshift(file);
  const analysis = useDrawingLayout(file?.kind === "drawing" ? file.id : "");

  return (
    <>
      <label>{handbook ? "Издание" : "Документ"}
        <select value={file?.id ?? ""} onChange={(e) => {
          if (e.target.value === "#more") setCursor(value?.next_cursor ?? undefined);
          else if (e.target.value === "#start") setCursor(undefined);
          else select(available.find((f) => f.id === e.target.value));
        }}>
          <option value="">{handbook ? "Все пособия проекта" : "Все документы проекта"}</option>
          {available.map((v) => <option value={v.id} key={v.id}>{v.filename} · Ред. {v.revision}</option>)}
          {cursor && <option value="#start">К началу списка</option>}
          {value?.next_cursor && <option value="#more">Следующие документы…</option>}
        </select>
      </label>
      {error && <Failure error={error} retry={retry} />}
      {handbook && value && !cursor && !value.next_cursor && !available.length &&
        <p className="index-warning">Пособие ещё не подключено. Обратитесь к администратору проекта.</p>}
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
  const { table, row_number, clause, conflict, conflict_rows, section, title } = item.metadata;
  const handbook = item.address.type === "djvu";
  const parts = handbook ? [
    "Страница DjVu " + item.address.page, section && "§ " + section, title && item.filename,
  ] : [
    "Лист " + item.address.page, table && "Таблица " + table, row_number && "Строка " + row_number,
    item.execution && "Исп. " + item.execution, item.figure && "Рис. " + item.figure,
    clause && "Пункт " + clause,
  ];
  return (
    <article className={`query-hit${cited ? " cited" : ""}`}>
      <div className="review-between">
        <h3><span>{number}</span>{handbook && title ? title : item.filename}</h3>
        {cited && <span className="badge succeeded">В ответе</span>}
      </div>
      <small>{parts.filter(Boolean).join("　·　")}</small>
      <p>{item.text}</p>
      {conflict === "true" && conflict_rows && (
        <small className="index-warning">Разные ограничения для одной модели. Сверьте строки {conflict_rows.split(",").join(", ")}.</small>
      )}
      <div className="history-links">
        <button className="link" onClick={open}><Icon name="crosshair1" />{handbook ? "Открыть скан" : "Открыть фрагмент"}</button>
        <a className="link" href={contentUrl(item.document_version_id)}>{handbook ? "Скачать DjVu" : "Скачать PDF"}</a>
      </div>
    </article>
  );
}

function SearchResults({ result, requestedAnswer, handbook }: {
  result: SearchResult; requestedAnswer: boolean; handbook: boolean;
}) {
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
          <h3>{supported ? handbook && answer.status === "grounded" ? "Ответ по пособию" : answerTitles[answer.status] :
            "Нет подтверждённого ответа"}</h3>
          <p>{supported ? answer.text : "Для ответа нужны проверяемые основания. Уточните вопрос или выберите другой документ."}</p>
          {supported && !!citations.size && <div className="history-links">
            {items.map((item, index) => citations.has(item.evidence_id) && (
              <button type="button" className="link" key={item.evidence_id}
                onClick={() => setSource(item.evidence_id)}>Источник {index + 1}
                {handbook && " · с. " + item.address.page}</button>
            ))}
          </div>}
        </div>
      )}
      {!items.length && <p className="notice">{handbook ?
        "Фрагменты не найдены. Уточните термин или проверьте, проиндексировано ли пособие." :
        "Фрагменты не найдены. Проверьте обозначение, область поиска и состояние индекса."}</p>}
      {items.map((item, index) => (
        <SearchHit item={item} number={index + 1} key={item.evidence_id}
          cited={!!supported && citations.has(item.evidence_id)} open={() => setSource(item.evidence_id)} />
      ))}
      {source && <EvidenceDialog id={source} close={() => setSource(undefined)} />}
    </section>
  );
}

/** Submit only on demand. Questions never enter URLs, local storage or navigation history. */
export function DocumentSearch({ card, document, initialScope = "project", initialQuery = "", reference }: Props) {
  const [section, setSection] = useState(reference);
  const [scope, setScope] = useState<Scope>(document ? document.kind === "handbook" ? "handbook" : "project" : initialScope);
  const handbook = scope === "handbook";
  const [file, setFile] = useState(document);
  const version = handbook && card ? reference?.document_version_id : file?.id;
  const [execution, setExecution] = useState("");
  const [query, setQuery] = useState(initialQuery);
  const input = useRef<HTMLTextAreaElement>(null);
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

  function chooseScope(next: Scope) {
    if (next === scope) return;
    clear();
    setScope(next);
    setSection(undefined);
    setFile(undefined);
    setExecution("");
  }

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (!query.trim() || busy) return;
    clear();
    const controller = new AbortController();
    current.current = controller;
    setBusy(true);
    const data: SearchRequest = {
      query: query.trim(), mode, answer, scope,
      document_version_id: version,
      handbook_section: section?.section ?? undefined,
      ...(card ? { card_id: card.id } : execution && { execution }),
    };
    try {
      const response = await json<SearchResult>(projectPath + "/search", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data), signal: controller.signal,
      });
      if (controller.signal.aborted) return;
      if (response.items.some((hit) => (hit.address.type === "djvu") !== handbook ||
          (version && hit.document_version_id !== version) ||
          (section?.section && hit.metadata.section !== section.section))) {
        setError("Источники ответа не совпадают с областью поиска. Повторите запрос.");
        return;
      }
      setResult(response);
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
          <h2>{handbook ? "Поиск по пособию" : "Поиск по документам"}</h2>
          {card && <p>{numberOf(card.series_id)}　·　{card.name}　·　Исп. {card.execution}　·　Рис. {card.figure}</p>}
          <div className="query-scope" role="group" aria-label="Область поиска">
            <button type="button" aria-pressed={!handbook} onClick={() => chooseScope("project")}>Документы проекта</button>
            <button type="button" aria-pressed={handbook} onClick={() => chooseScope("handbook")}>
              <Icon name="book-open" />Методическое пособие
            </button>
          </div>
          {section && <div className="query-section">
            <strong>{section.title}</strong>
            <button type="button" className="link" onClick={() => { clear(); setSection(undefined); }}>Искать по всему пособию</button>
          </div>}
          <form onSubmit={submit}>
            <label htmlFor="document-query">Вопрос или ключевые слова</label>
            <div className="query-input">
              <textarea ref={input} name="query" id="document-query" rows={2} maxLength={500}
                value={query} onChange={(e) => { clear(); setQuery(e.target.value); }}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) e.currentTarget.form?.requestSubmit();
                }}
                placeholder={handbook ? "Например, от чего зависит выбор заготовки?" :
                  "Например, какие требования указаны для обработки поверхности?"} />
              <button className="button" disabled={!query.trim() || busy}>Найти<Icon name="arrow-right" /></button>
            </div>
            <div className="query-options">
              {!card && <DocumentFilter key={scope} file={file} execution={execution} handbook={handbook}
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
        {result && <SearchResults result={result} requestedAnswer={answer} handbook={handbook} />}
      </div>
      <aside className="query-side">
        {handbook ? <section className="panel query-guide">
          <h2>Вопросы по методике</h2>
          <p>Поиск только по учебному пособию. Размеры детали и остатки на складе проверяйте в документах проекта.</p>
          <div className="query-examples">
            {examples.map((question) => <button key={question} type="button"
              onClick={() => { clear(); setSection(undefined); setQuery(question); input.current?.focus(); }}>{question}</button>)}
          </div>
          <div className="rule-note"><Icon name="info" />
            <div><strong>Сверяйте формулы со сканом</strong>
              <p>В распознанном тексте возможны ошибки. Учебные примеры не заменяют утверждённые нормы предприятия.</p>
            </div>
          </div>
        </section> : <section className="panel query-guide">
          <h2>Область поиска</h2>
          <p>{card ? "Чертёж этой детали, выбранное исполнение и общие сведения об оборудовании. Чтобы сравнить исполнения, откройте поиск в разделе «Источники»." :
            "Уточните обозначение детали, номер рисунка или пункт требования. Для сравнения исполнений выберите один чертёж и оставьте все исполнения."}</p>
          <div className="rule-note"><Icon name="info" />
            <div><strong>Проверяйте первоисточник</strong>
              <p>Откройте фрагмент и сверьте значения с оригиналом перед принятием решения.</p></div>
          </div>
        </section>}
        <IndexStatus />
      </aside>
    </div>
  );
}
