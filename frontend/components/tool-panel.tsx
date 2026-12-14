"use client";

import Image from "next/image";
import { useCallback, useMemo, useState } from "react";
import { ApiError, projectPath, type Card, type Schema } from "@/lib/api";
import { describe, markingParts, saveTool, searchTools, unitLabel, type Candidate, type Search } from "@/lib/tools";
import { useCommandKey, useRequest, message } from "./requests";
import { ThreadPicker, groupLabel, type ThreadGroups } from "./thread-groups";
import { Failure, Icon, plural } from "./ui";
import "@/styles/tools.css";

type Props = {
  card: Card;
  etag: string;
  reload: () => void;
  onBack: (evidenceId?: string) => void;
  onReport?: () => void;
  initialEvidenceId?: string;
};

function StockIcon({ name, size }: { name: string; size: number }) {
  return <Image width={size} height={size} unoptimized src={`/icons/${name}.svg`} alt="" />;
}

/** A stock request refers to one reviewed group. The route can use several groups. */
export function ToolPanel(props: Props) {
  const { card } = props;
  const [picked, select] = useState(props.initialEvidenceId ?? card.tool_request?.evidence_id);
  const thread = card.fields.find((field) => field.field === "thread");
  const groups = thread?.thread_groups ?? [];
  const confirmed = groups.filter((g) => g.confirmed && g.value);
  const current = confirmed.find((g) => g.evidence_id === picked) ?? confirmed[0];
  const single = !groups.length && thread?.confirmed ? thread.accepted : undefined;
  const evidence = current?.evidence_id ?? single?.evidence_ids[0];
  const marking = current?.value ?? single?.value;
  const snapshot = card.catalog_snapshot_id;
  if (!card.available_actions.includes("edit")) {
    const saved = card.selected_tool;
    return (
      <section className="panel notice tools-empty">
        <Icon name="wrench" />
        <h2>{saved ? "Заявка на метчики" : "Заявки на метчики нет"}</h2>
        {saved && <p>{saved.raw_name} · {saved.selection.quantity} {unitLabel(saved.selection.unit)}</p>}
        <small>Только просмотр</small>
        {thread && <button type="button" className="link" onClick={() => props.onBack(saved?.selection.evidence_id)}>
          Посмотреть выноску на чертеже
        </button>}
      </section>
    );
  }
  if (!snapshot || !marking || !evidence) {
    return (
      <section className="panel notice tools-empty">
        <Icon name="wrench" />
        <h2>{!snapshot ? "Снимок склада не выбран" : thread ? "Сначала проверьте резьбу" : "Резьбовые отверстия не найдены"}</h2>
        <p>{snapshot ? thread ? "В разделе «Сверка» подтвердите обозначение хотя бы одной группы отверстий. По нему сервис подберёт метчик."
          : "Для остальных инструментов откройте «По операциям»."
          : "Для подбора инструмента создайте проверку со снимком складского перечня."}</p>
        {snapshot && thread && <button type="button" className="link" onClick={() => props.onBack(groups[0]?.evidence_id)}>
          Сверить резьбу на чертеже
        </button>}
      </section>
    );
  }
  return <Selection {...props} key={evidence} marking={marking} evidence={evidence} snapshot={snapshot}
    groups={groups} select={select} />;
}

function Selection({ card, etag, reload, onBack, onReport, marking, evidence, snapshot, groups, select }: Props & {
  marking: string; evidence: string; snapshot: string; groups: ThreadGroups; select: (id: string) => void;
}) {
  const request = card.tool_request?.evidence_id === evidence ? card.tool_request : null;
  const saved = card.selected_tool?.selection;
  const otherGroup = saved && saved.evidence_id !== evidence;
  const next = groups.find((g) => !g.confirmed);
  const [quantity, setQuantity] = useState(request?.quantity ?? "1");
  const [unit, setUnit] = useState<Schema["Unit"]>(request?.unit ?? "pcs");
  const [choice, setChoice] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [stale, setStale] = useState(false);
  const [busy, setBusy] = useState(false);
  const [size, tolerance] = markingParts(marking);
  const valid = /^[1-9]\d{0,14}$/.test(quantity);
  const same = saved && saved.quantity === quantity && saved.unit === unit && saved.evidence_id === evidence;
  const reset = !!saved && !otherGroup && !same;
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
          <h2>Заявка на метчики</h2>
          {!!groups.length && <div className="thread-choice">
            <ThreadPicker groups={groups} value={evidence} disabled={busy || stale} select={select} />
            {next && <button type="button" className="link" disabled={busy} onClick={() => onBack(next.evidence_id)}>
              Сверить группу {groupLabel(next, groups.indexOf(next))}
            </button>}
          </div>}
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
              {!data.matches.length && <p className="notice">На складе нет точного совпадения с {marking}. Проверьте обозначение в выноске и единицу измерения.</p>}
              {data.clarify.length > 1 && <details>
                <summary>Другие позиции с неполной маркировкой · {data.clarify.length - 1}</summary>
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
        <button className="link tool-back" onClick={() => onBack(evidence)}>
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
        {otherGroup && <p className="stock-callout warning">
          В листе сверки уже есть заявка для другой группы. При подтверждении новая заявка заменит её. Назначения в маршруте сохранятся.
        </p>}
        {!picked && !reset && data?.matches.some((item) => item.quantity_check === "sufficient") &&
          <p>Выберите метчик из строк со статусом «В наличии».</p>}
        {error && <p role="alert">{error}</p>}
        {stale && <button className="link" onClick={() => { setStale(false); setError(""); reload(); }}>Обновить паспорт</button>}
        <footer>
          <small>{picked ? (confirmed ? "Сохранено" : "Выбрано " + quantity + " " + label) : "Позиция не выбрана"}</small>
          {confirmed && onReport ? <button className="button" onClick={onReport}>К листу сверки<Icon name="arrow-right" /></button> :
          <button type="button" className="button" onClick={save} disabled={!valid || locked || (!reset && (!picked || confirmed))}>
            {reset ? "Изменить заявку" : confirmed ? "Подтверждено" : otherGroup ? "Заменить заявку" :
              <><Icon name="clipboard-check" />Подтвердить выбор</>}
          </button>}
        </footer>
      </aside>
    </div>
  );
}
