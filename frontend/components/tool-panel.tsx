"use client";

import Image from "next/image";
import { useCallback, useMemo, useState } from "react";
import { ApiError, projectPath, type Card, type Schema } from "@/lib/api";
import { describe, markingParts, saveTool, searchTools, unitLabel, type Candidate, type Search } from "@/lib/tools";
import { useCommandKey, useRequest, message } from "./requests";
import { Failure, Icon, plural } from "./ui";
import "@/styles/tools.css";

type Props = { card: Card; etag: string; reload: () => void; onBack: () => void; onReport?: () => void };

function StockIcon({ name, size }: { name: string; size: number }) {
  return <Image width={size} height={size} unoptimized src={`/icons/${name}.svg`} alt="" />;
}

/** Use one confirmed thread callout. Never infer the quantity from a hole count. */
export function ToolPanel(props: Props) {
  const { card } = props;
  const thread = card.fields.find((field) => field.field === "thread" && field.confirmed)?.accepted;
  const evidence = thread?.evidence_ids[0];
  const snapshot = card.catalog_snapshot_id;
  if (!snapshot || !thread?.value || !evidence) {
    return (
      <section className="panel notice tools-empty">
        <Icon name="wrench" />
        <h2>{snapshot ? "Подтвердите выноску резьбы" : "Снимок склада не выбран"}</h2>
        <p>{snapshot ? "Откройте поле «Резьбовые отверстия» на сверке и укажите конкретную выноску на чертеже."
          : "Для подбора инструмента создайте проверку со снимком складского перечня."}</p>
        <button type="button" className="link" onClick={props.onBack}>К сверке</button>
      </section>
    );
  }
  return <Selection {...props} key={evidence} marking={thread.value} evidence={evidence} snapshot={snapshot} />;
}

function Selection({ card, etag, reload, onBack, onReport, marking, evidence, snapshot }: Props & {
  marking: string; evidence: string; snapshot: string;
}) {
  const request = card.tool_request;
  const saved = card.selected_tool?.selection;
  const [quantity, setQuantity] = useState(request?.quantity ?? "1");
  const [unit, setUnit] = useState<Schema["Unit"]>(request?.unit ?? "pcs");
  const [choice, setChoice] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [stale, setStale] = useState(false);
  const [busy, setBusy] = useState(false);
  const [size, tolerance] = markingParts(marking);
  const valid = /^[1-9]\d{0,14}$/.test(quantity);
  const same = saved && saved.quantity === quantity && saved.unit === unit && saved.evidence_id === evidence;
  const reset = !!saved && !same;
  const locked = !card.available_actions.includes("edit") || stale || busy ||
    ["queued", "running", "retry_wait"].includes(card.latest_job?.status ?? "");
  const commandKey = useCommandKey();
  const search = useMemo<Search>(() => ({
    kind: "tap", marking, evidence_id: evidence, catalog_snapshot_id: snapshot, unit,
    quantity: valid ? quantity : null,
  }), [evidence, snapshot, marking, unit, valid, quantity]);
  const load = useCallback(() => searchTools(card.id, search), [card.id, search]);
  const { value: data, error: searchError, retry } = useRequest(load, 150);
  const picked = data?.matches.find((item) => item.row_id === (choice ?? (same ? saved?.row_id : null)));
  const confirmed = !!same && !!picked && picked.row_id === saved?.row_id;
  const shortage = data?.matches.find((item) => item.quantity_check === "shortage");
  const label = unitLabel(unit);

  function change(amount: string, nextUnit = unit) {
    setChoice(null);
    setQuantity(amount);
    setUnit(nextUnit);
    setError("");
  }

  async function save() {
    if (!valid || locked || (!reset && (!picked || confirmed))) return;
    const id = reset ? null : picked!.row_id;
    setBusy(true);
    setError("");
    try {
      await saveTool(card, etag, search, id, commandKey({ search, id, etag }));
      setChoice(null);
      reload();
    } catch (reason) {
      setError(message(reason));
      setStale(reason instanceof ApiError && reason.status === 412);
    } finally {
      setBusy(false);
    }
  }

  function option(item: Candidate) {
    const info = describe(item, tolerance);
    const selected = picked?.row_id === item.row_id;
    const enabled = "quantity_check" in item && item.quantity_check === "sufficient" && !locked && !reset;
    const prefix = item.raw_name.replace(/,\s*(шт|компл|комплект)\.?$/i, "").replace(/^метчик\s+/i, "");
    return (
      <label className={`stock-line${selected ? " picked" : ""}`} key={item.row_id}>
        <input type="radio" name="tool" aria-label={`Строка ${item.row_number}`} value={item.row_id}
          checked={selected} disabled={!enabled} onChange={() => { setChoice(item.row_id); setError(""); }} />
        <span className="stock-item">
          <strong>{prefix}</strong>
          <small>Строка {item.row_number}　·　{info.explanation}</small>
        </span>
        <span className="balance">{item.available ?? "—"} {unitLabel(item.unit)}</span>
        <span className={`badge ${info.tone}`}>{info.badge}</span>
      </label>
    );
  }

  return (
    <div className="tool-panel">
      <div className="stock-left">
        <section className="panel tool-controls">
          <h2>Параметры операции</h2>
          <div className="tool-parameters">
            <label>Вид инструмента
              <select value={unit} disabled={locked} onChange={(e) => change(quantity, e.target.value as Schema["Unit"])}>
                <option value="pcs">Метчик</option>
                <option value="set">Комплект метчиков</option>
              </select>
            </label>
            <label>Резьба<input readOnly value={size} /></label>
            <label>Поле допуска<input readOnly value={tolerance} /></label>
            <div className="amount">
              <label htmlFor="demand">Потребность, {label}</label>
              <div className="stepper">
                <button aria-label="Уменьшить количество" disabled={locked || !valid || quantity === "1"}
                  onClick={() => change(String(Number(quantity) - 1))}>
                  <StockIcon name={quantity === "1" ? "review-minus" : "active-review-minus"} size={18} />
                </button>
                <input id="demand" inputMode="numeric" maxLength={15} disabled={locked} value={quantity}
                  aria-invalid={!valid} onChange={(e) => change(e.target.value)} />
                <button aria-label="Увеличить количество" disabled={locked || (valid && Number(quantity) >= 999999999999999)}
                  onClick={() => change(String(valid ? Number(quantity) + 1 : 1))}>
                  <StockIcon name="active-review-plus" size={18} />
                </button>
              </div>
            </div>
            <button type="button" className="review-outline" onClick={retry} disabled={locked}>
              <Icon name="refresh-cw" />Подобрать
            </button>
          </div>
          {!valid && <p role="alert">Укажите целое количество больше нуля. Без него остаток не проверяется.</p>}
        </section>

        <section className="panel stock-results" aria-label="Результаты подбора">
          <div className="stock-heading">
            <h2>Результаты подбора</h2>
            {data && <>
              <span className="badge">{plural(data.matches.length, "совпадение", "совпадения", "совпадений")}</span>
              <small><StockIcon name="file-spreadsheet" size={16} />Склад № 1　·　{data.as_of.split("-").reverse().join(".")}</small>
            </>}
          </div>
          {searchError ? <Failure error={searchError} retry={retry} /> : !data ?
            <p className="notice" role="status">Сверяем маркировку и остаток…</p> :
            <>
              <div className="stock-line stock-labels" aria-hidden="true">
                <span /><span>Инструмент</span><span>Остаток</span><span>Результат сверки</span>
              </div>
              {data.matches.map(option)}
              {data.clarify.slice(0, 1).map(option)}
              {!data.matches.length && <p className="notice">Точных совпадений по маркировке нет.</p>}
              {data.clarify.length > 1 && <details>
                <summary>Ещё требуют уточнения · {data.clarify.length - 1}</summary>
                {data.clarify.slice(1).map(option)}
              </details>}
              {!!data.excluded.length && <details>
                <summary>Исключённые позиции · {data.excluded.length}</summary>
                {data.excluded.map(option)}
              </details>}
              <p className="stock-caption">Совпадение по маркировке и остатку требует подтверждения технологом.</p>
            </>}
        </section>
      </div>
      <aside className="panel tool-review">
        <div className="stock-heading">
          <h2>{picked ? "Проверка позиции" : "Основание подбора"}</h2>
          {picked && <span className="badge issued">№ {picked.row_number}</span>}
        </div>
        <div className="tool-fragment">
          <Image unoptimized width={432} height={188} alt="Подтверждённая выноска на чертеже"
            src={projectPath + "/evidence/" + encodeURIComponent(evidence) + "/image"} />
        </div>
        <button className="link tool-back" onClick={onBack}>
          <StockIcon name="active-review-crosshair" size={15} />Рис. {card.figure}　·　Выноска {marking}
        </button>
        <dl>
          {picked && <><dt>Метчик</dt><dd>{picked.raw_name}</dd></>}
          <dt>Маркировка</dt><dd>{marking}</dd>
          <dt>{picked ? "Заявка / остаток" : "Потребность"}</dt>
          <dd>{valid ? quantity : "—"}{picked ? ` / ${picked.available}` : ""} {label}</dd>
          {picked && <><dt>Источник</dt><dd>{data?.sheet} · A{picked.row_number}:B{picked.row_number}</dd></>}
        </dl>
        {reset ? (
          <div className="stock-callout warning">
            <StockIcon name="triangle-alert" size={18} />
            <div><strong>Изменились условия заявки</strong>
              <p>Пока сохранён прежний выбор. После изменения заявки подтвердите позицию заново.</p></div>
          </div>
        ) : !picked && shortage ? (
          <div className="stock-callout warning">
            <StockIcon name="triangle-alert" size={18} />
            <div><strong>Строка {shortage.row_number} · дефицит {shortage.shortage} {label}</strong>
              <p>В наличии {shortage.available} {label} при заявке на {quantity} {label} Выберите другую позицию.</p></div>
          </div>
        ) : picked && (
          <div className={`stock-callout${confirmed ? " done" : ""}`}>
            <Icon name={confirmed ? "circle-check1" : "info"} />
            <div><strong>{confirmed ? "Выбор подтверждён" : "Подтвердите применимость"}</strong>
              <p>{confirmed ? "Позиция внесена в паспорт. Остаток не изменён." :
                "Проверьте тип отверстия и условия обработки. Остаток на складе не изменится."}</p></div>
          </div>
        )}
        {!picked && !reset && data && <p>Выберите одну позицию из таблицы.</p>}
        {error && <p role="alert">{error}</p>}
        {stale && <button className="link" onClick={() => { setStale(false); setError(""); reload(); }}>Обновить паспорт</button>}
        <footer>
          <small>{picked ? (confirmed ? "Сохранено" : "Выбрано " + quantity + " " + label) : "Позиция не выбрана"}</small>
          {confirmed && onReport ? <button className="button" onClick={onReport}>К листу сверки<Icon name="arrow-right" /></button> :
          <button type="button" className="button" onClick={save} disabled={!valid || locked || (!reset && (!picked || confirmed))}>
            {reset ? "Изменить заявку" : confirmed ? "Подтверждено" : <><Icon name="clipboard-check" />Подтвердить выбор</>}
          </button>}
        </footer>
      </aside>
    </div>
  );
}
