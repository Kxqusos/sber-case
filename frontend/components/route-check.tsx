import { useEffect, useRef, useState } from "react";
import { projectPath, request, type Card, type RouteCommand, type Schema } from "@/lib/api";
import { fieldName, formatValue, unitOf } from "@/lib/review";
import { transitionMachines, transitionTools } from "./engineering";
import { message } from "./requests";
import { groupLabel } from "./thread-groups";
import { dateTime, Icon, plural } from "./ui";
import "@/styles/route-check.css";
import "@/styles/group-check.css";

type Plan = Schema["ProcessPlan"];
type Props = {
  plan: Plan; card: Card; close: () => void;
  submit?: (command: RouteCommand) => Promise<void>;
  engineering?: (start?: string, row?: string, issue?: string) => void;
  timing?: (id: string) => void;
  review: (field?: string) => void;
  onParameters?: () => void;
  editOperation?: (id?: string) => void;
  onTools?: () => void;
};

type Task = { where?: string; text: string; label: string; open?: () => void };
type Group = { title: string; tasks: Task[] };

function documentTasks({ card, review }: Props): Task[] {
  const tasks: Task[] = [];
  const findings = card.findings.filter((f) => f.state === "open");
  for (const field of card.fields) {
    if (field.confirmed) continue;
    const groups = field.thread_groups ?? [];
    if (groups.some((g) => !g.confirmed)) {
      groups.forEach((g, index) => {
        if (!g.confirmed) tasks.push({
          text: "Группа " + groupLabel(g, index), label: "Сверить выноску",
          open: () => review("thread:" + g.evidence_id),
        });
      });
    } else if (!findings.some((f) => f.field === field.field)) {
      const value = field.proposed?.value || field.raw_value;
      tasks.push({
        text: fieldName(field.field) + (value ? " · " + formatValue(value, unitOf(field)) : " · значение не указано"),
        label: "Сверить поле", open: () => review(field.field),
      });
    }
  }
  for (const f of findings) {
    tasks.push({ where: fieldName(f.field), text: f.message, label: "Открыть замечание",
      open: () => review(f.field) });
  }
  return tasks;
}

function checkGroups(props: Props): Group[] {
  const { plan, card, engineering, timing, editOperation, onTools, onParameters, review } = props;
  const inputs = plan.engineering?.inputs;
  const fields: Group = { title: "Сверка с чертежом", tasks: [] };
  const route: Group = { title: "Партия и маршрут", tasks: [] };
  const geometry: Group = { title: "Заготовка и поверхности", tasks: [] };
  const steps = plan.operations.map((step) => ({
    id: step.id, title: step.number + " · " + step.title, tasks: [] as Task[],
  }));
  // The route API supplies coordinates for operations and surfaces. General checks
  // have no field code, so keep unknown messages visible with a section fallback.
  for (const item of plan.route_check.issues) {
    const { message: text, operation_id: id, transition_id: move, surface_id } = item;
    const surface = inputs?.surfaces.find((s) => s.id === surface_id);
    const step = plan.operations.find((s) => s.id === id);
    const group = steps.find((s) => s.id === id);
    const operation = inputs?.operations.find((op) => op.id === id);
    const transition = operation?.transitions.find((t) => t.id === move);
    const go = (tab: string, row?: string, hint = text) =>
      engineering ? () => engineering(tab, row, hint) : undefined;
    if (!step || !group) {
      if (/параметры паспорта|открытые замечания/i.test(text)) {
        if (!fields.tasks.length) {
          fields.tasks = documentTasks(props);
          if (!fields.tasks.length) fields.tasks.push({ text, label: "К сверке", open: () => review() });
        }
      } else if (/размер партии/i.test(text)) {
        route.tasks.push({ text: "Укажите, сколько деталей в партии.", label: "Указать партию", open: onParameters });
      } else if (/составьте маршрут|завершающей контрольной/i.test(text)) {
        route.tasks.push({ text, label: "Изменить операции", open: editOperation && (() => editOperation()) });
      } else {
        const hint = /привяжите поверхность/i.test(text) && surface
          ? "Откройте нужную операцию и выберите «" + surface.name + "» в поле «Поверхность» перехода."
          : text;
        geometry.tasks.push({ where: surface?.name, text: hint, label: surface ? "К поверхности" : "К заготовке",
          open: go("geometry", surface?.id, hint) });
      }
      continue;
    }
    const where = transition && operation ?
      "Переход " + (operation.transitions.indexOf(transition) + 1) + " · " + transition.title : undefined;
    if (/норм[уы]? времени/i.test(text)) {
      const missing = step.transition_basis && !step.transition_time_min;
      const first = missing ? plan.route_check.issues.find((t) => t.operation_id === id && t.transition_id &&
        /время ручного|режим обработки|подачу|шаг резьбы/i.test(t.message)) : undefined;
      group.tasks.push(missing ? {
        text: "Для нормы времени сначала укажите время всех переходов.", label: "К переходам",
        open: go(step.id, first?.transition_id ?? undefined, first?.message ?? "Проверьте время переходов."),
      } : { text, label: "К нормированию", open: timing && (() => timing(step.id)) });
    } else if (/разделите обработку/i.test(text)) {
      group.tasks.push({ text, label: "Изменить операции", open: editOperation && (() => editOperation(step.id)) });
    } else if (/станок перехода/i.test(text) && !transitionMachines(step).length) {
      group.tasks.push({ where, text: "Сначала проверьте ведомость и выберите станок для операции.",
        label: "К оборудованию", open: editOperation && (() => editOperation(step.id)) });
    } else if (/назначенного инструмента/i.test(text) && transition && !transitionTools(step, transition).length) {
      const thread = card.fields.find((f) => f.field === "thread");
      const groups = thread?.thread_groups ?? [];
      const evidence = surface?.evidence_id;
      const target = transition.method === "tapping" && evidence &&
        groups.find((g) => !g.confirmed && [g.evidence_id, g.surface_evidence_id].includes(evidence));
      if (target) {
        group.tasks.push({ where, text: "Сначала подтвердите резьбу. Группа " + groupLabel(target, groups.indexOf(target)),
          label: "Сверить выноску", open: () => review("thread:" + target.evidence_id) });
      } else {
        group.tasks.push({ where, text: "Назначьте инструмент операции, затем выберите его в переходе.",
          label: onTools ? "Подобрать инструмент" : "К операции",
          open: onTools ?? (editOperation && (() => editOperation(step.id))) });
      }
    } else if (/задайте припуск/i.test(text) && surface && (surface.lower_mm == null || surface.upper_mm == null)) {
      const hint = "Сначала укажите оба отклонения размера поверхности. Затем задайте припуск в переходе.";
      group.tasks.push({ where, text: hint, label: "К отклонениям", open: go("geometry", surface.id, hint) });
    } else {
      group.tasks.push({ where, text, label: transition ? "К переходу" : "К операции",
        open: go(step.id, transition?.id) });
    }
  }
  return [fields, route, geometry, ...steps].filter((group) => group.tasks.length);
}

export function RouteCheck(props: Props) {
  const { plan, card, close, submit, engineering } = props;
  const ref = useRef<HTMLDialogElement>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [value, setValue] = useState("");
  const [accepted, setAccepted] = useState(false);
  const final = card.plan_edit?.finalization;
  const { complete } = plan.route_check;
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

  const groups = complete ? [] : checkGroups(props);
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
        {!complete && !final && <div className="check-intro">
          <strong>Что нужно для фиксации маршрута</strong>
          <p>Черновик можно скачать уже сейчас. Откройте пункт, чтобы проверить данные.</p>
          {!engineering && props.editOperation && plan.operations.length > 0 &&
            <button type="button" className="link" onClick={() => { close(); props.editOperation?.(); }}>
              Сначала сохраните изменения маршрута
            </button>}
        </div>}
        {groups.map(({ title, tasks }, index) => (
          <details className="check-group" key={title} open={index === 0}>
            <summary><b>{title}</b><span>{plural(tasks.length, "пункт", "пункта", "пунктов")}</span>
              <Icon name="chevron-down1" /></summary>
            <ul>{tasks.map(({ where, text, label, open }, n) => <li key={n}>
              <div>{where && tasks[n - 1]?.where !== where && <small>{where}</small>}{text}</div>
              {open && !final && <button type="button" className="link"
                aria-label={label + " · " + (where || title) + " · " + text}
                onClick={() => { close(); open(); }}>{label}</button>}
            </li>)}</ul>
          </details>
        ))}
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
        {(complete || final) && <small>Фиксация сохраняет версию для сверки. Допуск в производство оформляется отдельно.</small>}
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
