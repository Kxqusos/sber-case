"use client";

import Image from "next/image";
import { useCallback, useState } from "react";
import { ApiError, json, projectPath, request, type Card, type Page, type Schema } from "@/lib/api";
import { fieldName, formatValue, getEvidence, readingSource, unitOf } from "@/lib/review";
import { searchTools, unitLabel } from "@/lib/tools";
import { message, useCommandKey, useRequest } from "./requests";
import { groupLabel } from "./thread-groups";
import { dateTime, Failure, Icon, numberOf, plural } from "./ui";
import { useWorkspace } from "./workspace";
import "@/styles/report.css";

type Props = {
  card: Card; etag: string; reload: () => void; onBack: () => void;
  onHistory?: () => void; onChecks: () => void;
  review?: (field?: string) => void;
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
  const { authorName } = useWorkspace();
  const tool = card.selected_tool;
  const count = card.findings.filter((item) => item.state === "open").length;
  const request = card.tool_request;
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
            if (field.thread_groups?.length) {
              return field.thread_groups.map((group, index) => (
                <tr key={group.evidence_id}>
                  <th scope="row">Резьба · группа № {index + 1}</th>
                  <td>{group.value || "Не прочитано"}
                    {group.count != null && <> · {plural(group.count, "отверстие", "отверстия", "отверстий")}</>}
                    <small className={group.confirmed ? "report-verified" : "report-unchecked"}>
                      {group.confirmed ? "Подтверждено" : "Сверить по чертежу"}
                    </small>
                  </td>
                  <td><Source id={group.evidence_id} /><small>{group.raw_text}</small></td>
                </tr>
              ));
            }
            const value = field.accepted ?? field.proposed;
            const links = value?.evidence_ids ?? field.evidence_ids ?? [];
            const unit = unitOf(field);
            return (
              <tr key={JSON.stringify([field.field, field.scope])}>
                <th scope="row">{fieldName(field.field)}</th>
                <td>{formatValue(value?.value ?? field.raw_value, unit)}
                  {value?.lower != null && "　" + formatValue(value.lower, unit)}
                  {value?.upper != null && "　" + formatValue(value.upper, unit)}
                  {!field.confirmed && <small className="report-unchecked">
                    {value?.value ? "Сверить по чертежу" : "Указать значение по чертежу"}
                  </small>}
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
          {request && <>
            <tr>
              <th scope="row">Заявка на метчик</th>
              <td>{request.marking} · {request.quantity ? `${request.quantity} ${unitLabel(request.unit)}` : "Количество не задано"}</td>
              <td><Source id={request.evidence_id} /></td>
            </tr>
            <tr>
              <th scope="row">Позиция склада</th>
              <td>{tool?.raw_name ?? "Не выбрана"}
                {tool && <small>Остаток {tool.available} {unitLabel(tool.selection.unit)}</small>}
              </td>
              <td>{tool ? <StockSource cardId={card.id} search={request} row={tool.selection.row_id} /> : "—"}</td>
            </tr>
          </>}
        </tbody>
      </table>
      {!!count && <p className="report-summary">Открыто {plural(count, "замечание", "замечания", "замечаний")}.</p>}
      {tool && <p>Позиция склада подтверждена без резервирования.</p>}
      <p>Предварительная проверка. Черновик не даёт разрешения на производство.</p>
      <footer>Технолог　/　{authorName(card.author_id)}<small>Версия {card.version}</small></footer>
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

type Task = { target: string; label: string; note?: string };

function reviewTasks(card: Card) {
  const tasks: Task[] = [];
  const open = card.findings.filter((item) => item.state === "open");
  for (const field of card.fields) {
    const issues = open.filter((item) => item.field === field.field);
    if (field.thread_groups?.length) {
      field.thread_groups.forEach((group, index) => {
        const issue = issues.find((item) => item.evidence_ids.includes(group.evidence_id));
        if (!group.confirmed || issue) {
          tasks.push({
            target: "thread:" + group.evidence_id,
            label: "Сверить группу " + groupLabel(group, index),
            note: issue?.message,
          });
        }
      });
      continue;
    }
    if (field.confirmed && !issues.length) continue;
    const value = field.proposed?.value ?? field.raw_value;
    tasks.push({
      target: field.field,
      label: `Сверить «${fieldName(field.field)}»`,
      note: issues.length ? issues.map((item) => item.message).join(" ") :
        !value ? "Найдите запись на чертеже и введите значение." : undefined,
    });
  }
  for (const issue of open) {
    const field = card.fields.find((item) => item.field === issue.field);
    if (field && (!field.thread_groups?.length ||
      field.thread_groups.some((group) => issue.evidence_ids.includes(group.evidence_id)))) continue;
    tasks.push({ target: issue.field, label: `Сверить «${fieldName(issue.field)}»`, note: issue.message });
  }
  return tasks;
}

/** Preview current values separately from immutable, previously generated files. */
export function ReportPanel({ card, etag, reload, onBack, onHistory, onChecks, review }: Props) {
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
  const tasks = reviewTasks(card);
  const canRequest = card.catalog_snapshot_id && card.stage === "review" && card.fields.some((field) =>
    field.field === "thread" && (field.confirmed || field.thread_groups?.some((group) => group.confirmed)));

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
        <h2>{tasks.length ? `Осталось сверить · ${tasks.length}` : "Состояние сверки"}</h2>
        {!card.fields.length ? <button type="button" className="link" onClick={onBack}>
          Начать сверку по чертежу
        </button> : tasks.length ? (
          <ul className="report-tasks">
            {tasks.map(({ target, label, note }, index) => (
              <li key={target + index}>
                <button type="button" className="link" onClick={() => review ? review(target) : onBack()}>
                  <Icon name="review-scan-search" />{label}
                </button>
                {note && <p>{note}</p>}
              </li>
            ))}
          </ul>
        ) : <div className="report-issue"><Icon name="circle-check1" />Все поля подтверждены</div>}
        {canRequest && review && !card.selected_tool && (
          <button type="button" className="link" onClick={() =>
            review(card.tool_request ? "tap:" + card.tool_request.evidence_id : "tap")}>
            <Icon name="review-wrench" />
            {card.tool_request ? "Выбрать метчик для " + card.tool_request.marking : "Открыть отдельную заявку на метчик"}
          </button>
        )}
        <div className="report-warning">
          <Icon name="info" />
          <div><strong>Доступен только черновик</strong>
            <p>Для выпуска листа нужно утвердить профиль проверки на предприятии.</p>
            <button type="button" className="link" onClick={onChecks}>Проверки и ссылки на стандарты</button>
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
        </footer>
      </aside>
    </div>
  );
}
