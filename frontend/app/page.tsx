"use client";

import Link from "next/link";
import { useCallback } from "react";
import { listCards, type CardSummary } from "@/lib/api";
import { useRequest } from "@/components/requests";
import { initialFilters, useWorkspace } from "@/components/workspace";
import { dateTime, Failure, Icon, NewCardLink, numberOf, Pager, plural, stages, Status, Tile } from "@/components/ui";

const limit = 25;

function result(card: CardSummary) {
  switch (card.latest_job?.status) {
    case "queued": return "В очереди";
    case "running": return "Обработка";
    case "retry_wait": return "Ожидает повтора";
    case "failed": return "Ошибка задания";
    case "cancelled": return "Задание отменено";
  }
  if (card.open_findings) return plural(card.open_findings, "замечание", "замечания", "замечаний");
  if (card.stage === "draft") return "Анализ не начат";
  if (card.stage === "review") return "Нет открытых замечаний";
  return "Без замечаний";
}

export default function Registry() {
  const { filters, setFilters, user, project } = useWorkspace();
  const { cursors, q, stage, author_id } = filters;
  const load = useCallback(() => listCards({
    q: q.trim() || undefined, stage: stage || undefined, author_id: author_id || undefined,
    cursor: cursors.at(-1), limit,
  }), [q, stage, author_id, cursors]);
  const { value, error, retry } = useRequest(load, q ? 200 : 0);
  const filtered = !!(q || stage || author_id);
  const start = cursors.length * limit;
  const change = (filter: Partial<typeof filters>) => setFilters({ ...filters, ...filter, cursors: [] });

  return (
    <>
      <div className="page-title">
        <div>
          <h1>Детали</h1>
          <p>{project.name} &nbsp; / &nbsp; Паспорта деталей и предварительные маршруты</p>
        </div>
        <NewCardLink />
      </div>
      <section className="panel registry" aria-label="Реестр деталей">
        <div className="toolbar">
          <label className="search">
            <Icon name="search" />
            <input aria-label="Найти по детали или номеру" type="search" placeholder="Найти по детали или номеру"
              value={q} onChange={(event) => change({ q: event.target.value })} maxLength={300} />
          </label>
          <select aria-label="Статус" className={stage ? "chosen" : ""} value={stage}
            onChange={(event) => change({ stage: event.target.value })}>
            <option value="">Все статусы</option>
            {Object.entries(stages).map(([key, title]) => <option key={key} value={key}>{title}</option>)}
          </select>
          <select aria-label="Автор" value={author_id}
            onChange={(event) => change({ author_id: event.target.value })}>
            <option value="">Все авторы</option>
            <option value={user.id}>{user.display_name}</option>
          </select>
          {filtered && <button className="link" onClick={() => setFilters(initialFilters)}>Сбросить</button>}
          <span className="sorting"><Icon name="arrow-down-up" />По дате изменения</span>
        </div>
        <div className="grid-row heading" aria-hidden="true">
          <span>Деталь и номер</span><span>Исполнение</span><span>Результат</span>
          <span>Статус</span><span>Автор</span><span>Изменено, МСК</span>
        </div>
        {error ? <Failure error={error} retry={retry} /> : !value ? (
          <p className="notice" role="status">Загружаем детали…</p>
        ) : !value.items.length ? (
          <div className="notice">
            <Tile />
            {filtered || start ? (
              <>
                <strong>Детали не найдены</strong>
                <button className="link" onClick={() => setFilters(initialFilters)}>Сбросить фильтры</button>
              </>
            ) : (
              <>
                <strong>В проекте пока нет деталей</strong>
                <Link className="link" href="/cards/new">Загрузить первый чертёж</Link>
              </>
            )}
          </div>
        ) : (
          <>
            {value.items.map((card) => (
              <Link className="grid-row entry" key={card.id} href={`/cards/${encodeURIComponent(card.id)}`}>
                <span className="name">
                  <Tile />
                  <span>
                    <strong>{card.name}</strong>
                    <small>{numberOf(card.series_id)}{card.revision > 1 && ` · ред. ${card.revision}`}{card.sample && " · Учебный пример"}</small>
                  </span>
                </span>
                <span className="execution" data-label="Исполнение">{card.execution}</span>
                <span className="result">{result(card)}</span>
                <Status stage={card.stage} />
                <span className="author">{card.author_id === user.id ? user.display_name : card.author_id}</span>
                <time dateTime={card.updated_at}>{dateTime(card.updated_at)}</time>
                <Icon name="chevron-right" />
              </Link>
            ))}
            <Pager cursors={cursors} next={value.next_cursor}
              change={(cursors) => setFilters({ ...filters, cursors })}>
              {start + 1}–{start + value.items.length}
              {!value.next_cursor && ` из ${plural(start + value.items.length, "детали", "деталей", "деталей")}`}
            </Pager>
          </>
        )}
      </section>
    </>
  );
}
