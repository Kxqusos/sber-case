import Image from "next/image";
import { useCallback, useEffect, useRef, useState } from "react";
import { contentUrl, projectPath } from "@/lib/api";
import { getEvidence } from "@/lib/review";
import { useRequest } from "./requests";
import { Failure, Icon } from "./ui";

/** Open only the selected evidence, with the original document's access checks. */
export function EvidenceDialog({ id, close }: { id: string; close: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  const load = useCallback(() => getEvidence(id), [id]);
  const { value, error, retry } = useRequest(load);
  const [unavailable, setUnavailable] = useState(false);
  useEffect(() => { ref.current?.showModal(); }, []);
  const address = value?.address;

  return (
    <dialog className="evidence-dialog" aria-label="Источник" ref={ref} onClose={close}>
      <div className="review-between">
        <h2>{address?.type === "pdf" ? `Источник · Лист ${address.page}` : "Источник"}</h2>
        <button aria-label="Закрыть фрагмент" onClick={() => ref.current?.close()}><Icon name="x" /></button>
      </div>
      {error ? <Failure error={error} retry={retry} /> : !address || !value ?
        <p className="notice" role="status">Загружаем источник…</p> : address.type === "pdf" ? (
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
