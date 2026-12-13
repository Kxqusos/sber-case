import { useEffect, useRef, useState } from "react";
import { ApiError, json, projectPath, type Schema } from "@/lib/api";
import { message, useCommandKey, useRequest } from "./requests";
import { dateTime, Failure, Icon, plural } from "./ui";
import "@/styles/time-standards.css";

type Standard = Schema["TimeStandard"];
type Rule = Schema["TimeRule"];
type Kind = Schema["OperationKind"];
type Category = Rule["category"];
const kinds: Record<Kind, string> = {
  preparation: "Подготовка заготовки", casting: "Литьё", turning: "Точение", milling: "Фрезерование",
  drilling: "Сверление", threading: "Обработка резьбы", finishing: "Отделка и упрочнение", inspection: "Контроль",
};
const categories: Record<Category, string> = {
  basic: "Основное время", auxiliary: "Вспомогательное время", service: "Обслуживание",
  rest: "Отдых", service_rest: "Обслуживание и отдых", setup: "Подготовка", finish: "Завершение",
  setup_total: "Подготовка и завершение · Тпз",
};

function options(labels: Record<string, string>) {
  return Object.entries(labels).map(([id, name]) => <option key={id} value={id}>{name}</option>);
}

function load(signal: AbortSignal) {
  return json<Schema["TimeStandardList"]>(projectPath + "/time-standards", { signal });
}

function bySeries(items: Standard[]) {
  const series = new Map<string, Standard[]>();
  for (const item of items) {
    const versions = series.get(item.series_id);
    if (versions) versions.push(item);
    else series.set(item.series_id, [item]);
  }
  return Array.from(series.values(), (versions) => versions.sort((a, b) => b.version - a.version));
}

function amount(rule: Rule) {
  return rule.value.replace(".", ",") + (rule.unit === "percent" ? " %" : " мин");
}

function builtIn(item: Standard) {
  return item.example || item.page != null;
}

function StandardRows({ versions, handbook, edit }: {
  versions: Standard[]; handbook: string | null; edit: (item: Standard) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const [current, ...older] = versions;
  const { rule, kind, page, example, version, created_at: date } = current;
  const project = !builtIn(current);
  const action = project ? "Новая версия" : "Скопировать";
  const category = categories[rule.category];
  return (
    <tbody className={project ? "ts-project" : undefined}>
      <tr>
        <th scope="row" title={category}>
          <strong>{example && kind && rule.label === kinds[kind] ? category : rule.label}</strong>
          {project && rule.label !== category && <small>{category}</small>}
        </th>
        <td>{kind ? kinds[kind] : "Все операции"}</td>
        <td className="ts-value">{amount(rule)}</td>
        <td className="ts-source" title={project ? undefined : rule.source}>
          {page && handbook ? (
            <a className="link" target="_blank" rel="noopener noreferrer"
              href={projectPath + "/document-versions/" + encodeURIComponent(handbook) + "/pages/" + page}>
              Пособие · с. {page}
            </a>
          ) : page ? <>Пособие · с. {page}</> : example ? "Учебный пример" : (
            <>
              {rule.source}
              <div className="ts-history">
                {older.length ? <button className="link" type="button" aria-expanded={expanded}
                  aria-label={`История версий · ${rule.label}`} onClick={() => setExpanded(!expanded)}>
                  Версия {version}<Icon name="chevron-down1" />
                </button> : <>Версия {version}</>}
                {date && <time dateTime={date}>{dateTime(date)} МСК</time>}
              </div>
            </>
          )}
        </td>
        <td className="ts-action">
          <button type="button" className="link" onClick={() => edit(current)}
            aria-label={action + " · " + rule.label}>{action}</button>
        </td>
      </tr>
      {expanded && older.map((item) => (
        <tr className="ts-previous" key={item.id}>
          <th scope="row">{item.rule.label}</th>
          <td>{item.kind ? kinds[item.kind] : "Все операции"}</td>
          <td className="ts-value">{amount(item.rule)}</td>
          <td className="ts-source" colSpan={2}>
            {item.rule.source}
            <div className="ts-history">Версия {item.version}
              {item.created_at && <time dateTime={item.created_at}>{dateTime(item.created_at)} МСК</time>}
            </div>
          </td>
        </tr>
      ))}
    </tbody>
  );
}

type Editor = { item?: Standard; kind: Kind | null; category: Category };

function StandardDialog({ editor, close, saved }: {
  editor: Editor; close: () => void; saved: (item: Standard) => void;
}) {
  const { item } = editor;
  const copy = item && builtIn(item);
  const previous = copy ? undefined : item;
  const title = previous ? "Новая версия норматива" : copy ? "Копия норматива" : "Новый норматив";
  const dialog = useRef<HTMLDialogElement>(null);
  const key = useCommandKey();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [kind, setKind] = useState(editor.kind);
  const [category, setCategory] = useState(editor.category);
  const [unit, setUnit] = useState<Rule["unit"]>(item?.rule.unit ?? "min");
  const percentAllowed = ["service", "rest", "service_rest"].includes(category);

  useEffect(() => {
    const modal = dialog.current;
    modal?.showModal();
    return () => modal?.close();
  }, []);

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const fields = new FormData(event.currentTarget);
    const input = (name: string) => String(fields.get(name) ?? "").trim().replace(/[\x00-\x1f]+/g, " ");
    const value = input("value").replace(",", ".");
    const label = input("label");
    const source = input("source");
    if (!label) return setError("Укажите название.");
    if (!/^(?:0|[1-9]\d{0,5})(?:\.\d{1,6})?$/.test(value)) {
      return setError("Введите неотрицательное число до 6 цифр с каждой стороны запятой.");
    }
    if (category === "basic" && Number(value) === 0) return setError("Основное время должно быть больше нуля.");
    if (unit === "percent" && Number(value) > 100) return setError("Укажите долю от 0 до 100 %.");
    if (source.length < 3 || (copy && source === item?.rule.source)) {
      return setError("Укажите собственный источник и место в документе, от 3 символов.");
    }
    const body: Schema["TimeStandardCreate"] = {
      kind, rule: { category, label, value, unit, source }, previous_id: previous?.id ?? null,
    };
    setError("");
    setBusy(true);
    try {
      saved(await json<Standard>(projectPath + "/time-standards", {
        method: "POST", body: JSON.stringify(body),
        headers: { "Content-Type": "application/json", "Idempotency-Key": key(body) },
      }));
    } catch (reason) {
      setError(reason instanceof ApiError && reason.status === 409
        ? "Данные изменились. Закройте окно, обновите список и проверьте текущую версию." : message(reason));
      setBusy(false);
    }
  }

  return (
    <dialog className="panel ts-dialog" ref={dialog} aria-labelledby="ts-title"
      onCancel={(event) => { event.preventDefault(); if (!busy) close(); }}>
      <form onSubmit={submit} onChange={() => { if (error) setError(""); }}>
        <h2 id="ts-title">{title}</h2>
        {previous && <small>На основе версии {previous.version}. В сохранённых расчётах останется прежняя версия.</small>}
        {copy && <small>Проверьте значение и укажите источник для новой записи проекта.</small>}
        <fieldset disabled={busy}>
          <label>Название<input name="label" required maxLength={100} defaultValue={item?.rule.label} /></label>
          <div className="ts-pair">
            <label>Операция<select disabled={!!previous} value={kind ?? ""}
              onChange={(e) => setKind((e.target.value || null) as Kind | null)}>
              <option value="">Все операции</option>{options(kinds)}
            </select></label>
            <label>Категория<select disabled={!!previous} value={category}
              onChange={(e) => { setCategory(e.target.value as Category); setUnit("min"); }}>
              {options(categories)}
            </select></label>
          </div>
          <div className="ts-pair">
            <label>Значение<input name="value" required inputMode="decimal" maxLength={13}
              defaultValue={item?.rule.value.replace(".", ",")} /></label>
            <label>Единица<select disabled={!percentAllowed} value={unit}
              onChange={(e) => setUnit(e.target.value as Rule["unit"])}>
              <option value="min">{["setup", "finish", "setup_total"].includes(category)
                ? "Минут на партию" : "Минут на деталь"}</option>
              {percentAllowed && <option value="percent">% от оперативного времени</option>}
            </select></label>
          </div>
          <label>Источник<textarea name="source" required minLength={3} maxLength={240} rows={2}
            defaultValue={copy ? "" : item?.rule.source} placeholder="Документ, редакция, таблица или строка" /></label>
        </fieldset>
        {error && <p role="alert">{error}</p>}
        <footer>
          <button type="button" className="link" disabled={busy} onClick={close}>Отмена</button>
          <button type="submit" className="button" disabled={busy}>
            {busy ? "Сохраняем…" : previous ? "Сохранить версию" : "Добавить"}
          </button>
        </footer>
      </form>
    </dialog>
  );
}

export function TimeStandards() {
  const { value, error, retry } = useRequest(load);
  const [kind, setKind] = useState<Kind | "all" | "common">("all");
  const [category, setCategory] = useState<Category | "">("");
  const [query, setQuery] = useState("");
  const [editor, setEditor] = useState<Editor>();
  const [notice, setNotice] = useState("");
  const text = query.trim().toLowerCase();
  const records = bySeries(value?.items ?? []).filter(([s]) =>
    (kind === "all" || (s.kind ?? "common") === kind) && (!category || category === s.rule.category) &&
    (!text || [s.rule.label, s.rule.source, categories[s.rule.category]].some((v) => v.toLowerCase().includes(text))));
  const filtered = kind !== "all" || category !== "" || query !== "";

  function reset() {
    setKind("all");
    setCategory("");
    setQuery("");
  }

  function saved(item: Standard) {
    setEditor(undefined);
    if (category && item.rule.category !== category) setCategory("");
    if (kind !== "all" && (item.kind ?? "common") !== kind) setKind("all");
    setQuery("");
    setNotice(`Сохранено · ${item.rule.label} · Версия ${item.version}`);
    retry();
  }

  return (
    <section className="panel time-standards" aria-label="Нормативы времени">
      <div className="ts-filters">
        <label className="search"><Icon name="search" />
          <input type="search" aria-label="Поиск по названию или источнику" placeholder="Найти запись"
            maxLength={240} value={query} onChange={(e) => setQuery(e.target.value)} />
        </label>
        <div className="ts-choices">
          <select aria-label="Вид операции" value={kind} onChange={(e) => setKind(e.target.value as typeof kind)}>
            <option value="all">Все операции</option><option value="common">Только общие</option>{options(kinds)}
          </select>
          <select aria-label="Категория норматива" value={category}
            onChange={(e) => setCategory(e.target.value as typeof category)}>
            <option value="">Все категории</option>{options(categories)}
          </select>
          {filtered && <button className="ts-icon" aria-label="Сбросить фильтры" title="Сбросить фильтры" onClick={reset}>
            <Icon name="x" />
          </button>}
        </div>
        <button className="ts-icon" aria-label="Обновить" title="Обновить" onClick={() => { setNotice(""); retry(); }}>
          <Icon name="refresh-cw" />
        </button>
        <button className="button" aria-label="Добавить норматив" onClick={() => setEditor({
          kind: kind === "all" || kind === "common" ? null : kind, category: category || "auxiliary",
        })}><Icon name="plus" /><span>Добавить<span className="ts-wide"> норматив</span></span></button>
      </div>
      {notice && <p className="ts-notice" role="status">{notice}</p>}
      {error ? <Failure error={error} retry={retry} /> : !value ? <p className="notice" role="status">Загружаем нормативы…</p> :
        !records.length ? <p className="notice">{filtered ? "Ничего не найдено. Измените фильтры." : "Нормативов пока нет."}</p> :
          <table aria-label="Нормативы времени">
            <thead><tr>
              <th>Норматив · {plural(records.length, "запись", "записи", "записей")}</th>
              <th>Операция</th><th>Значение</th><th>Источник</th><th>Действие</th>
            </tr></thead>
            {records.map((versions) => <StandardRows key={versions[0].series_id} versions={versions}
              handbook={value.handbook_id} edit={(item) => setEditor({ item, kind: item.kind, category: item.rule.category })} />)}
          </table>}
      {editor && <StandardDialog editor={editor} close={() => setEditor(undefined)} saved={saved} />}
    </section>
  );
}
