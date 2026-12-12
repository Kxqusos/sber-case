import Image from "next/image";
import { useEffect, useRef, useState } from "react";
import { ApiError, contentUrl, previewUrl, uploadDrawing } from "@/lib/api";
import { message } from "./requests";
import { fileInfo, Icon } from "./ui";

type Attempt = { file: File; key: string };
type Upload = Awaited<ReturnType<typeof uploadDrawing>> & { file: File };

/** Aborting detaches this form from the import. The server may finish it separately. */
export function DrawingUpload({ onChange }: { onChange: (versionId: string) => void }) {
  const input = useRef<HTMLInputElement>(null);
  const current = useRef<AbortController | null>(null);
  const [dragging, setDragging] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState<Attempt>();
  const [drawing, setDrawing] = useState<Upload>();

  useEffect(() => () => current.current?.abort(), []);

  function clear() {
    current.current?.abort();
    setBusy(false);
    setError("");
    setRetry(undefined);
    setDrawing(undefined);
    onChange("");
  }

  async function upload({ file, key }: Attempt) {
    clear();
    const controller = new AbortController();
    current.current = controller;
    setBusy(true);
    try {
      const result = await uploadDrawing(file, key, controller.signal);
      if (controller.signal.aborted) return;
      setDrawing({ file, ...result });
      onChange(result.versionId);
    } catch (reason) {
      if (controller.signal.aborted) return;
      setError(message(reason));
      if (!(reason instanceof ApiError) || !reason.status || reason.status >= 500 || reason.status === 429) {
        setRetry({ file, key });
      }
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  function select(files: FileList) {
    if (!files.length) return;
    clear();
    const file = files[0];
    if (files.length > 1) return setError("Выберите один чертёж.");
    if (!/\.pdf$/i.test(file.name)) return setError("Выберите чертёж в формате PDF.");
    if (!file.size) return setError("Файл пуст. Выберите другой PDF.");
    if (file.size > 50_000_000) return setError("Размер файла превышает 50 МБ. Выберите другой PDF.");
    void upload({ file, key: crypto.randomUUID() });
  }

  return (
    <div>
      <input hidden ref={input} type="file" accept=".pdf,application/pdf" aria-label="Загрузить чертёж"
        onChange={(event) => {
          if (event.target.files) select(event.target.files);
          event.target.value = "";
        }} />
      {drawing ? (
        <div className="upload file" role="status">
          <a href={contentUrl(drawing.versionId)} target="_blank" rel="noopener noreferrer" className="thumbnail">
            <Image unoptimized src={previewUrl(drawing.versionId)} alt="Скачать чертёж" width={146} height={72} />
          </a>
          <div className="file-meta">
            <strong>{drawing.file.name}</strong>
            <small>{fileInfo(drawing.file.size, drawing.pages)}</small>
            <span className="badge succeeded">Загружен</span>
          </div>
          <button type="button" className="remove" aria-label="Убрать чертёж из карточки" onClick={clear}><Icon name="x" /></button>
        </div>
      ) : busy ? (
        <div role="status" className="upload">
          <strong>Загружаем и проверяем PDF…</strong>
          <button type="button" className="link" onClick={clear}>Выбрать другой файл</button>
        </div>
      ) : (
        <button type="button" onClick={() => input.current?.click()} className={`upload drop${dragging ? " dragging" : ""}`}
          onDragOver={(event) => { event.preventDefault(); setDragging(true); }}
          onDragLeave={() => setDragging(false)}
          onDrop={(event) => {
            event.preventDefault();
            setDragging(false);
            select(event.dataTransfer.files);
          }}>
          <Icon name="cloud-upload" />
          <strong>Выберите PDF или перетащите его сюда</strong>
          <small>До 50 МБ на файл · не более 20 листов</small>
        </button>
      )}
      {error && <div className="upload-error" role="alert">
        {error}
        {retry && <button className="link" type="button" onClick={() => upload(retry)}>Повторить</button>}
      </div>}
    </div>
  );
}
