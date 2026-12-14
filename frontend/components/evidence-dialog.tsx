import Image from "next/image";
import { useCallback, useEffect, useRef, useState } from "react";
import { contentUrl, projectPath } from "@/lib/api";
import { getEvidence } from "@/lib/review";
import { useRequest } from "./requests";
import { Failure, Icon } from "./ui";
import "@/styles/handbook-scan.css";

function HandbookScan({ id, page, version, text }: {
  id: string; page: number; version: string; text?: string | null;
}) {
  const [zoom, setZoom] = useState(100);
  const [status, setStatus] = useState<"loading" | "ready" | "error">("loading");
  const viewport = useRef<HTMLDivElement>(null);

  function resize(next: number) {
    const pane = viewport.current;
    if (!pane) return;
    const x = (pane.scrollLeft + pane.clientWidth / 2) / zoom;
    const y = (pane.scrollTop + pane.clientHeight / 2) / zoom;
    setZoom(next);
    requestAnimationFrame(() => {
      pane.scrollLeft = x * next - pane.clientWidth / 2;
      pane.scrollTop = y * next - pane.clientHeight / 2;
    });
  }

  return (
    <>
      <div className="scan-tools">
        <small>Номер страницы в файле DjVu может отличаться от печатного.</small>
        <div role="group" aria-label="Масштаб скана">
          <button type="button" aria-label="Уменьшить страницу" disabled={status !== "ready" || zoom <= 50}
            onClick={() => resize(zoom - 25)}><Icon name="minus" /></button>
          <span aria-live="polite">{zoom}%</span>
          <button type="button" aria-label="Увеличить страницу" disabled={status !== "ready" || zoom >= 400}
            onClick={() => resize(zoom + 25)}><Icon name="review-plus" /></button>
          <button type="button" aria-label="По ширине" title="По ширине" disabled={status !== "ready"}
            onClick={() => resize(100)}><Icon name="scan" /></button>
        </div>
      </div>
      <div className="scan-viewport" ref={viewport} role="region" aria-label="Скан страницы" tabIndex={0}>
        {status === "loading" && <p className="notice" role="status">Загружаем скан…</p>}
        {status === "error" ? <p className="notice" role="alert">Скан недоступен. Скачайте оригинал пособия.</p> :
          <Image unoptimized draggable={false} src={projectPath + "/evidence/" + encodeURIComponent(id) + "/image"}
            width={1200} height={1700} alt={`Скан пособия, страница DjVu ${page}`} style={{ width: zoom + "%" }}
            onLoad={() => setStatus("ready")} onError={() => setStatus("error")} />}
      </div>
      <div className="scan-source">
        {text && <details>
          <summary>Распознанный фрагмент</summary>
          <p>{text}</p>
        </details>}
        <div className="review-between">
          <small>Сверьте числа и формулы со сканом. Для нормирования используйте утверждённые источники.</small>
          <a className="link" href={contentUrl(version)}>Скачать DjVu</a>
        </div>
      </div>
    </>
  );
}

/** Open only the selected evidence, with the original document's access checks. */
export function EvidenceDialog({ id, close }: { id: string; close: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  const load = useCallback(() => getEvidence(id), [id]);
  const { value, error, retry } = useRequest(load);
  const [unavailable, setUnavailable] = useState(false);
  useEffect(() => { ref.current?.showModal(); }, []);
  const address = value?.address;

  return (
    <dialog className={address?.type === "djvu" ? "evidence-dialog handbook-dialog" : "evidence-dialog"}
      aria-label="Источник" ref={ref} onClose={close}>
      <div className="review-between">
        <h2>{address?.type === "djvu" ? `Пособие · Страница DjVu ${address.page}` :
          address?.type === "pdf" ? `Источник · Лист ${address.page}` : "Источник"}</h2>
        <button type="button" aria-label="Закрыть фрагмент" onClick={() => ref.current?.close()}><Icon name="x" /></button>
      </div>
      {error ? <Failure error={error} retry={retry} /> : !address || !value ?
        <p className="notice" role="status">Загружаем источник…</p> : address.type === "djvu" ? (
          <HandbookScan key={id} id={id} page={address.page} version={value.document_version_id} text={value.raw_text} />
        ) : address.type === "pdf" ? (
          <>
            {unavailable ? <p role="alert">Фрагмент недоступен. Откройте оригинал.</p> : (
              <Image unoptimized src={projectPath + "/evidence/" + encodeURIComponent(id) + "/image"}
                width={1200} height={600} alt="Увеличенный фрагмент документа" onError={() => setUnavailable(true)} />
            )}
            <div className="review-between">
              <small>{[value.figure && "Рис. " + value.figure, value.execution && "Исполнение " + value.execution].filter(Boolean).join(" · ")}</small>
              <a className="link" href={contentUrl(value.document_version_id)}>Скачать оригинал PDF</a>
            </div>
          </>
        ) : (
          <>
            {address.type === "sheet" && <strong>{address.sheet} · Строка {address.row_from} · {address.column_from}–{address.column_to}</strong>}
            <p>{value.raw_text}</p>
          </>
        )}
    </dialog>
  );
}
