"use client";

import Link from "next/link";
import { useCallback, useState } from "react";
import { listCards, type CardSummary } from "@/lib/api";
import { useRequest } from "@/components/requests";
import { initialFilters, useWorkspace } from "@/components/workspace";
import { RouteComparison, selectionLimit } from "@/components/route-comparison";
import { dateTime, Failure, Icon, NewCardLink, numberOf, Pager, plural, stages, Status } from "@/components/ui";

const limit = 25;

function result(card: CardSummary) {
  switch (card.latest_job?.status) {
    case "queued": return "В очереди";
    case "running": return card.latest_job.type === "report" ? "Создание PDF" :
      card.latest_job.type === "extract" ? "Чтение чертежа" : "Сверка данных";
    case "retry_wait": return "Ожидает повтора";
    case "failed": return "Ошибка задания";
    case "cancelled": return "Задание отменено";
  }
  if (card.open_findings) return plural(card.open_findings, "замечание", "замечания", "замечаний");
  if (card.stage === "draft") return "Не проверено";
  return "Без замечаний";
}

function RegistryRow({ card, author, selected, toggle }: {
  card: CardSummary; author: string; selected: CardSummary[] | null; toggle: (card: CardSummary) => void;
}) {
  const number = numberOf(card.series_id);
  const revision = card.revision > 1 ? `ред. ${card.revision}` : "";
  const status = card.latest_job?.status;
  const finding = card.open_findings && (!status || status === "succeeded");
  const checked = selected?.some((item) => item.id === card.id);
  return (
    <tr className={"entry" + (checked ? " compare-picked" : "")}>
      {selected && <td className="registry-select">
        {!card.sample && <label>
          <input type="checkbox" checked={!!checked} disabled={!checked && selected.length >= selectionLimit}
            aria-label={`Сравнить ${number} ${card.name}, исполнение ${card.execution}`} onChange={() => toggle(card)} />
        </label>}
      </td>}
      <td className="registry-number">{number}{revision && <small>{revision}</small>}</td>
      <th scope="row" className="registry-part">
        <Link href={`/cards/${encodeURIComponent(card.id)}`} title={card.name}
          aria-label={`Открыть ${number} ${revision} ${card.name}, исполнение ${card.execution}`}>
          <strong>{card.name}</strong>
          {card.sample && <small>Пример</small>}
        </Link>
      </th>
      <td className="registry-execution">{card.execution}</td>
      <td className="registry-stage"><Status stage={card.stage} /></td>
      <td className="registry-result" data-tone={status === "failed" ? "error" : finding ? "warning" : undefined}>
        {result(card)}
      </td>
      <td className="registry-author" title={author}>{author}</td>
      <td className="registry-date"><time dateTime={card.updated_at}>{dateTime(card.updated_at)}</time></td>
    </tr>
  );
}

export default function Registry() {
  const { filters, setFilters, authors, authorName } = useWorkspace();
  const [selected, select] = useState<CardSummary[] | null>(null);
  const [comparing, compare] = useState(false);
  const { cursors, q, stage, author_id } = filters;
  const load = useCallback(() => listCards({
    q: q.trim() || undefined, stage: stage || undefined, author_id: author_id || undefined,
    cursor: cursors.at(-1), limit,
  }), [q, stage, author_id, cursors]);
  const { value, error, retry } = useRequest(load, q ? 200 : 0);
  const filtered = !!(q || stage || author_id);
  const start = cursors.length * limit;
  const change = (filter: Partial<typeof filters>) => setFilters({ ...filters, ...filter, cursors: [] });

  function toggle(card: CardSummary) {
    select((rows) => {
      if (!rows || card.sample) return rows;
      if (rows.some((item) => item.id === card.id)) return rows.filter((item) => item.id !== card.id);
      return rows.length < selectionLimit ? [...rows, card] : rows;
    });
  }

  return (
    <>
      <div className="page-title registry-header">
        <h1>Детали</h1>
        <div className="registry-filters" role="search" aria-label="Поиск и фильтры деталей">
          <label className="search">
            <Icon name="search" />
            <input aria-label="Найти по детали или номеру" type="search" placeholder="Название или номер"
              value={q} onChange={(event) => change({ q: event.target.value })} maxLength={300} />
          </label>
          <select aria-label="Статус" value={stage}
            onChange={(event) => change({ stage: event.target.value })}>
            <option value="">Все статусы</option>
            {Object.entries(stages).map(([key, title]) => <option key={key} value={key}>{title}</option>)}
          </select>
          <select aria-label="Автор" value={author_id} title={author_id ? authorName(author_id) : "Все авторы"}
            onChange={(event) => change({ author_id: event.target.value })}>
            <option value="">Все авторы</option>
            {author_id && !authors.has(author_id) && <option value={author_id}>{authorName(author_id)}</option>}
            {[...authors].map(([id, name]) => <option key={id} value={id}>{name}</option>)}
          </select>
          {filtered && <button className="link" type="button" onClick={() => setFilters(initialFilters)}>Сбросить</button>}
        </div>
        <div className="registry-actions">
          {selected ? <>
            <button type="button" className="link" onClick={() => select(null)}>Отмена</button>
            <button type="button" className="button" disabled={selected.length < 2} onClick={() => compare(true)}>
              {selected.length < 2 ? "Выберите 2–8" : "Сравнить · " + selected.length}
            </button>
          </> : <>
            <button type="button" className="review-outline" onClick={() => select([])}>Сравнить</button>
            <NewCardLink />
          </>}
        </div>
      </div>
      {comparing && selected && <RouteComparison cards={selected} close={() => compare(false)}
        refresh={() => { compare(false); select(null); retry(); }} />}
      <section className={"panel registry" + (selected ? " selecting" : "")} aria-label="Реестр деталей">
        {error ? <Failure error={error} retry={retry} /> : !value ? (
          <p className="notice" role="status">Загружаем детали…</p>
        ) : !value.items.length ? (
          <div className="notice">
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
            <table aria-label="Паспорта деталей">
              <thead>
                <tr>
                  {selected && <th scope="col" className="registry-select" aria-label="Выбрано для сравнения">
                    <span role="status">{selected.length}/{selectionLimit}</span>
                  </th>}
                  <th scope="col" className="registry-number">Номер</th>
                  <th scope="col">Деталь</th>
                  <th scope="col" className="registry-execution">Исполнение</th>
                  <th scope="col" className="registry-stage">Статус</th>
                  <th scope="col" className="registry-result">Результат</th>
                  <th scope="col" className="registry-author">Автор</th>
                  <th scope="col" className="registry-date" aria-sort="descending">Изменено, МСК <span aria-hidden="true">↓</span></th>
                </tr>
              </thead>
              <tbody>
                {value.items.map((card) => (
                  <RegistryRow key={card.id} card={card} selected={selected} toggle={toggle}
                    author={authorName(card.author_id)} />
                ))}
              </tbody>
            </table>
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
