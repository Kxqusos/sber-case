import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import type { Card } from "@/lib/api";
import type { useDrawingLayout, Variant } from "@/lib/drawing";
import { DrawingViewer } from "./drawing-viewer";
import { Icon } from "./ui";

export type Details = Pick<Card, "name" | "execution" | "figure">;

export function clean(details: Details): Details {
  return { name: details.name.trim(), execution: details.execution.trim(), figure: details.figure.trim() };
}

export function validDetails(details: Details, analysis: Props["analysis"]) {
  const data = clean(details);
  const variants = analysis.layout?.variants;
  return !analysis.loading && Object.values(data).every((value) => !!value && value.length <= 300) &&
    (!variants?.length || variants.some((v) => v.execution === data.execution && v.figure === data.figure));
}

export function validBatchSize(value: string) {
  return !value || (/^[1-9]\d{0,6}$/.test(value) && Number(value) <= 1_000_000);
}

export function BatchSize({ value, change }: { value: string; change: (value: string) => void }) {
  const valid = validBatchSize(value);
  return (
    <label>
      Размер партии, шт.
      <input inputMode="numeric" placeholder="Необязательно" aria-label="Размер партии, шт."
        aria-invalid={!valid} aria-describedby="batch-size-note" value={value}
        onChange={(event) => change(event.target.value)} />
      {valid ? <small id="batch-size-note">Число деталей в заказе. Потребность в инструменте задаётся отдельно.</small>
        : <small role="alert" id="batch-size-note">Введите целое число от 1 до 1 000 000 или оставьте поле пустым.</small>}
    </label>
  );
}

type Props = {
  value: Details;
  change: (next: Details) => void;
  version: string;
  analysis: ReturnType<typeof useDrawingLayout>;
};

function RowDialog({ version, variant, close }: { version: string; variant: Variant; close: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [page, setPage] = useState(variant.address.page);
  useEffect(() => { dialog.current?.showModal(); }, []);

  // The drawing toolbar must sit outside the editor's form to avoid accidental submits.
  return createPortal(
    <dialog className="evidence-dialog" aria-label="Строка таблицы исполнений" ref={dialog} onClose={close}>
      <div className="review-between">
        <h2>{variant.designation} · Рис. {variant.figure}</h2>
        <button type="button" aria-label="Закрыть" onClick={() => dialog.current?.close()}><Icon name="x" /></button>
      </div>
      <DrawingViewer version={version} page={page} goTo={setPage} verified={false}
        initialZoom={Math.min(600, Math.max(100, Math.round(76 / variant.address.bbox[2])))}
        highlight={variant.address} caption="Таблица исполнений" />
    </dialog>, document.body,
  );
}

/** Changing a drawing must never reuse the previous drawing's execution table. */
export function CardFields({ value, change, version, analysis }: Props) {
  const { layout, loading, error, retry } = analysis;
  const variants = layout?.variants ?? [];
  const selected = variants.find((v) => v.execution === value.execution && v.figure === value.figure);
  const [manual, setManual] = useState(false);
  const [showing, setShowing] = useState(false);
  const base = !variants.length && value.execution === "00" && value.figure === "1";
  const custom = manual || (!selected && !base && !!(value.execution || value.figure));

  function select(code: string) {
    setManual(code === "manual");
    const option = variants.find((item) => item.execution === code);
    const basic = !variants.length && code === "00";
    change({ ...value, execution: option?.execution ?? (basic ? "00" : ""), figure: option?.figure ?? (basic ? "1" : "") });
  }

  return (
    <div className="fields">
      <label>
        Обозначение детали
        <input required maxLength={300} value={value.name} placeholder="Например, Вал 1"
          onChange={(event) => change({ ...value, name: event.target.value })} />
      </label>
      <label>
        Исполнение
        <select aria-label="Исполнение" required disabled={!version || loading}
          value={custom ? "manual" : value.execution} onChange={(event) => select(event.target.value)}>
          <option value="">{loading ? "Ищем исполнения…" : "Выберите исполнение"}</option>
          {variants.map(({ execution, figure }) => (
            <option key={execution} value={execution}>{execution} &nbsp;·&nbsp; Рис. {figure}</option>
          ))}
          {!variants.length && !loading && <option value="00">Базовое · 00 · Рис. 1</option>}
          <option value="manual">Указать вручную</option>
        </select>
      </label>
      {custom && (
        <>
          <label>
            Код исполнения
            <input required maxLength={300} value={value.execution} placeholder="Например, 02"
              onChange={(event) => change({ ...value, execution: event.target.value })} />
          </label>
          <label>
            Рисунок
            <input required maxLength={300} value={value.figure} placeholder="Например, 2"
              onChange={(event) => change({ ...value, figure: event.target.value })} />
          </label>
        </>
      )}
      {version && <div className="drawing-layout" role="status">
        {loading ? <small>Читаем основную надпись и таблицу исполнений…</small> : error ? (
          <>
            <small>Не удалось прочитать таблицу. Укажите данные по оригиналу.</small>
            <button type="button" className="link" onClick={retry}>Повторить</button>
          </>
        ) : selected ? (
          <>
            <div className="layout-values">
              <strong>{selected.designation}</strong>
              {selected.diameter && <span>Размер ØД <b>{selected.diameter}</b></span>}
              {selected.coating && <span>Покрытие Л <b>{selected.coating}</b></span>}
            </div>
            <button type="button" className="link" onClick={() => setShowing(true)}>
              <Icon name="review-crosshair" />Сверить строку на листе {selected.address.page}
            </button>
            {showing && <RowDialog version={version} variant={selected} close={() => setShowing(false)} />}
          </>
        ) : <small>{variants.length
          ? custom ? "Укажите пару исполнения и рисунка из таблицы на чертеже." :
            "На листе найдена таблица исполнений. Выберите строку по заданию."
          : base && !manual ? "Таблица не найдена. Приняты базовое исполнение 00 и рисунок 1. Если в задании указаны другие данные, выберите «Указать вручную»." :
            "Таблица исполнений не найдена. Проверьте обозначение, исполнение и рисунок по оригиналу."}</small>}
      </div>}
    </div>
  );
}
