import { useEffect, useRef, useState } from "react";
import { projectPath, request, type Card, type RouteCommand, type Schema } from "@/lib/api";
import { message } from "./requests";
import { dateTime, Icon } from "./ui";
import "@/styles/route-check.css";

type Plan = Schema["ProcessPlan"];
type Props = {
  plan: Plan; card: Card; close: () => void;
  submit?: (command: RouteCommand) => Promise<void>;
  engineering?: (id?: string) => void; timing?: (id: string) => void;
  review: () => void;
};

export function RouteCheck({ plan, card, close, submit, engineering, timing, review }: Props) {
  const ref = useRef<HTMLDialogElement>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [value, setValue] = useState("");
  const [accepted, setAccepted] = useState(false);
  const final = card.plan_edit?.finalization;
  const { complete, issues } = plan.route_check;
  useEffect(() => {
    const node = ref.current;
    node?.showModal();
    return () => node?.close();
  }, []);

  async function commit() {
    if (busy || !submit) return;
    const version = plan.version;
    setBusy(true);
    setError("");
    try {
      if (final) await submit({ action: "reopen", body: { version, reason: value.trim() } });
      else if (complete && accepted) {
        await submit({ action: "finalize", body: { version, designation: value.trim(), confirmed: true } });
      }
    } catch (reason) {
      setError(message(reason));
    } finally { setBusy(false); }
  }

  const groups = [
    { id: null, title: "Паспорт и заготовка" },
    ...plan.operations.map((step) => ({ id: step.id, title: step.number + " · " + step.title })),
  ];
  return (
    <dialog ref={ref} className="panel route-check" aria-label="Проверка маршрута"
      onCancel={(event) => { event.preventDefault(); if (!busy) close(); }}>
      <header className="review-between">
        <h2>Проверка маршрута</h2>
        <button aria-label="Закрыть проверку" disabled={busy} onClick={close}><Icon name="x" /></button>
      </header>
      <div className="check-body">
        {final && <div>
          <strong>{final.designation} · версия {final.version}</strong>
          <p>Зафиксировал {final.author} · {dateTime(final.at)} МСК</p>
        </div>}
        {!complete && <p>Осталось проверить · {issues.length}</p>}
        {groups.map(({ id, title }) => {
          const entries = issues.filter((item) => item.operation_id === id);
          if (!entries.length) return null;
          const operation = plan.engineering?.inputs.operations.find((op) => op.id === id);
          return <section key={id ?? "card"}>
            <strong>{title}</strong>
            <ul>{entries.map((item, index) => {
              const surface = plan.engineering?.inputs.surfaces.find((s) => s.id === item.surface_id);
              const tr = operation?.transitions.find((t) => t.id === item.transition_id);
              return <li key={index}>{tr ? tr.title + " · " : surface ? surface.name + " · " : ""}{item.message}</li>;
            })}</ul>
            {!final && <div className="step-actions">
              {!id && <button className="link" onClick={() => { close(); review(); }}>К сверке</button>}
              {engineering && <button className="link" onClick={() => { close(); engineering(id ?? undefined); }}>
                {id ? "К переходам" : "Заготовка и поверхности"}
              </button>}
              {id && timing && <button className="link" onClick={() => { close(); timing(id); }}>К нормированию</button>}
            </div>}
          </section>;
        })}
        {submit && (final ? <label>Причина возврата в работу
          <input required minLength={3} maxLength={240} value={value} onChange={(e) => setValue(e.target.value)} />
        </label> : complete && <>
          <strong>Все обязательные данные заполнены</strong>
          <label>Обозначение маршрутной карты
            <input maxLength={100} value={value} onChange={(e) => setValue(e.target.value)} placeholder="МК-001" />
          </label>
          <label className="route-consent">
            <input type="checkbox" checked={accepted} onChange={(e) => setAccepted(e.target.checked)} />
            Проверены последовательность обработки, базы, применимость оборудования, инструмента, режимов и нормативов.
          </label>
        </>)}
        <small>Фиксация сохраняет учебную версию для сверки. Допуск в производство и подписи ответственных оформляются отдельно.</small>
        {error && <p role="alert">{error}</p>}
      </div>
      <footer>
        <button className="link" onClick={close} disabled={busy}>Закрыть</button>
        {submit && (complete || final) && <button className="button" onClick={commit}
          disabled={busy || (final ? value.trim().length < 3 : !accepted || !value.trim() || !engineering)}>
          {busy ? "Сохраняем…" : final ? "Вернуть в работу" : "Зафиксировать маршрут"}
        </button>}
      </footer>
    </dialog>
  );
}

export function RouteDownload({ plan, disabled }: { plan: Plan; disabled: boolean }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function download() {
    setBusy(true);
    setError("");
    try {
      const url = projectPath + "/cards/" + encodeURIComponent(plan.card_id) +
        "/process-plan/route-card.pdf?version=" + plan.version;
      const response = await request(url);
      if (!response.headers.get("content-type")?.startsWith("application/pdf")) throw new Error("Не удалось получить PDF.");
      const a = document.createElement("a");
      a.href = URL.createObjectURL(await response.blob());
      a.download = "route-card-" + plan.card_id + "-v" + plan.version + ".pdf";
      a.click();
      window.setTimeout(() => URL.revokeObjectURL(a.href), 5000);
    } catch (reason) { setError(message(reason)); }
    finally { setBusy(false); }
  }
  return <>
    <button className="link download-route" disabled={busy || disabled} title="Скачать маршрутную карту" onClick={download}>
      <Icon name="file-text1" />{busy ? "Готовим PDF…" : "Карта PDF"}
    </button>
    {error && <span role="alert">{error}</span>}
  </>;
}
