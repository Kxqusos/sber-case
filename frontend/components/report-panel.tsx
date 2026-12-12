"use client";

import Image from "next/image";
import { useCallback, useState } from "react";
import { ApiError, json, projectPath, request, type Card, type Page, type Schema } from "@/lib/api";
import { fieldName, formatValue, getEvidence, readingSource, unitOf } from "@/lib/review";
import { searchTools, unitLabel } from "@/lib/tools";
import { message, useCommandKey, useRequest } from "./requests";
import { dateTime, Failure, Icon, numberOf, plural } from "./ui";
import { useWorkspace } from "./workspace";
import "@/styles/report.css";

type Props = {
  card: Card; etag: string; reload: () => void; onBack: () => void;
  onHistory?: () => void; onChecks: () => void;
};
type Report = Schema["Report"];

function ReportIcon({ name, size }: { name: string; size: number }) {
  return <Image width={size} height={size} unoptimized src={`/icons/${name}.svg`} alt="" />;
}

function Source({ id }: { id: string }) {
  const load = useCallback(() => getEvidence(id), [id]);
  const { value, error } = useRequest(load);
  if (!value) return error ? "Недоступен" : "…";
  const location = value.address;
  if (location.type === "sheet") return <>{location.sheet} · A{location.row_from}:B{location.row_to}</>;
  if (location.type !== "pdf") return "Текст";
  return (
    <a className="source-ref" href={projectPath + "/evidence/" + encodeURIComponent(id) + "/image"}
      target="_blank" rel="noopener noreferrer" title={value.raw_text || "Открыть фрагмент"}>
      Лист {location.page}{value.figure ? " · Рис. " + value.figure : ""}
    </a>
  );
}

function Sheet({ card }: { card: Card }) {
  const { user } = useWorkspace();
  const tool = card.selected_tool;
  const count = card.open_findings;
  return (
    <article className="panel report-sheet">
      <div className="report-brand">
        <strong><ReportIcon name="report-layers" size={23} />ТехКонтроль</strong>
        <span>{numberOf(card.series_id)} / {String(card.revision).padStart(2, "0")}　·　ПРЕДПРОСМОТР</span>
      </div>
      <div className="sheet-name">
        <h2>Лист сверки　/　{card.name}</h2><span className="badge review">Черновик</span>
      </div>
      <p>Исполнение {card.execution}　·　Рис. {card.figure}　·　Редакция {String(card.revision).padStart(2, "0")}</p>
      <table>
        <thead><tr><th>Параметр</th><th>Значение</th><th>Источник</th></tr></thead>
        <tbody>
          {card.fields.map((field) => {
            const value = field.accepted ?? field.proposed;
            const links = value?.evidence_ids ?? field.evidence_ids ?? [];
            const unit = unitOf(field);
            return (
              <tr key={JSON.stringify([field.field, field.scope])}>
                <th scope="row">{fieldName(field.field)}</th>
                <td>{formatValue(value?.value ?? field.raw_value, unit)}
                  {value?.lower != null && "　" + formatValue(value.lower, unit)}
                  {value?.upper != null && "　" + formatValue(value.upper, unit)}
                  {!field.confirmed && <small>{value?.reading_status === "needs_review" ? "Проверьте вручную" : "Требует проверки"}</small>}
                  {value?.scope && <small>{value.scope}</small>}
                </td>
                <td>{value && <small>{readingSource(value)}</small>}
                  {links.length ? links.map((id, index) => (
                    <div key={id}>{links.length > 1 && `${index + 1}. `}<Source id={id} /></div>
                  )) : "—"}
                </td>
              </tr>
            );
          })}
          <tr>
            <th scope="row">Инструмент</th><td>{tool?.raw_name ?? "Не выбран"}</td>
            <td>{tool && card.tool_request ?
              <StockSource cardId={card.id} search={card.tool_request} row={tool.selection.row_id} /> : "—"}</td>
          </tr>
          <tr>
            <th scope="row">Заявка / остаток</th>
            <td>{tool ? `${tool.selection.quantity} / ${tool.available} ${unitLabel(tool.selection.unit)}` : "—"}</td>
            <td>{tool ? "Снимок склада" : "—"}</td>
          </tr>
        </tbody>
      </table>
      <p className="report-summary">
        {count ? "Открыто " + plural(count, "замечание", "замечания", "замечаний") + ". " : ""}
        {tool ? "Позиция подтверждена без резервирования." : "Выбор инструмента не подтверждён."}
      </p>
      <p>Внутренний черновик. Не является разрешением на производство.</p>
      <footer>Технолог　/　{card.author_id === user.id ? user.display_name : card.author_id}<small>Версия {card.version}</small></footer>
    </article>
  );
}

function StockSource({ cardId, search, row }: { cardId: string; search: Schema["ToolRequest"]; row: string }) {
  const load = useCallback(async () => {
    const data = await searchTools(cardId, search);
    const item = data.matches.find((match) => match.row_id === row);
    return { day: data.as_of.split("-").reverse().join("."), id: item?.evidence_id };
  }, [cardId, search, row]);
  const { value, error } = useRequest(load);
  return <>Склад № 1 · {value?.day ?? (error ? "Недоступен" : "…")}
    {value?.id && <small><Source id={value.id} /></small>}</>;
}

/** Preview current values separately from immutable, previously generated files. */
export function ReportPanel({ card, etag, reload, onBack, onHistory, onChecks }: Props) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const key = useCommandKey();
  const base = projectPath + "/cards/" + encodeURIComponent(card.id) + "/reports";
  const pending = !!card.latest_job && ["queued", "running", "retry_wait"].includes(card.latest_job.status);
  const load = useCallback(async () => {
    if (pending) return [];
    return (await json<Page<Report>>(base)).items;
  }, [pending, base]);
  const downloads = useRequest(load);
  const outstanding = card.fields.filter((item) => !item.confirmed);
  const open = card.findings.filter((item) => item.state === "open");

  async function create() {
    setSaving(true);
    setError("");
    try {
      const response = await request(base, {
        method: "POST",
        headers: { "Content-Type": "application/json", "If-Match": etag, "Idempotency-Key": key({ etag, base }) },
        body: JSON.stringify({ mode: "draft" }),
      });
      const job: Schema["CardJobAccepted"] = await response.json();
      if (response.headers.get("Location") !== projectPath + "/jobs/" + encodeURIComponent(job.job_id)) {
        throw new ApiError(502, "Не удалось получить адрес файла.");
      }
      reload();
      downloads.retry();
    } catch (reason) {
      setError(message(reason));
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="review-grid report-panel">
      <Sheet card={card} />
      <aside className="panel review-panel">
        <h2>Выпуск недоступен</h2>
        <div className="report-warning">
          <Icon name="circle-alert" />
          <div><strong>Доступен черновик PDF</strong>
            <p>Учебная проверка не подтверждает соответствие ГОСТ. Выпуск листа заблокирован.</p>
            <button type="button" className="link" onClick={onChecks}>Результаты проверки правил</button>
          </div>
        </div>
        <div>
          {open.map((item) => <div className="report-issue" key={item.id}>
            <Icon name="circle-alert" /><div><strong>{fieldName(item.field)}</strong><p>{item.message}</p></div>
          </div>)}
          <div className="report-issue">
            <Icon name={outstanding.length || !card.fields.length ? "circle-alert" : "circle-check1"} />
            <div><strong>Проверка полей</strong>
              <p>{!card.fields.length ? "Сверка ещё не начата" : outstanding.length ?
                outstanding.map((f) => fieldName(f.field)).join(", ") : "Поля подтверждены"}</p></div>
          </div>
          <div className="report-issue">
            <Icon name={card.selected_tool ? "circle-check1" : "circle-alert"} />
            <div><strong>Складская позиция</strong><p>{card.selected_tool?.raw_name ?? "Инструмент не выбран"}</p></div>
          </div>
        </div>
        <div className="report-nav">
          <button className="link" onClick={onBack}>К сверке</button>
          {onHistory && <button className="link" onClick={onHistory}>
            <ReportIcon name="report-history" size={15} />История проверки</button>}
        </div>
        {downloads.error && <Failure error={downloads.error} retry={downloads.retry} />}
        {!!downloads.value?.length && <section className="draft-list">
          <h3>Сохранённые черновики</h3>
          {downloads.value.map((item) => (
            <a key={item.id} className="link" href={base + "/" + encodeURIComponent(item.id) + "/content"} download>
              <ReportIcon name="download" size={17} />Скачать PDF · {dateTime(item.created_at)} МСК
            </a>
          ))}
        </section>}
        {error && <div role="alert">{error}<button className="link" onClick={reload}>Обновить</button></div>}
        <footer>
          <button className="review-outline" disabled={saving || pending || !card.available_actions.includes("export_draft")} onClick={create}>
            <ReportIcon name="download" size={17} />
            {saving || (pending && card.latest_job?.type === "report") ? "Готовим PDF…" : "Черновик PDF"}
          </button>
          <button className="button" disabled><ReportIcon name="report-disabled" size={17} />Выпустить лист</button>
        </footer>
      </aside>
    </div>
  );
}
