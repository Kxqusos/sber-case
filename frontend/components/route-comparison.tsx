import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { json, projectPath, type CardSummary, type Schema } from "@/lib/api";
import { formatValue } from "@/lib/review";
import { needsReview } from "./engineering";
import { message } from "./requests";
import { Icon, numberOf } from "./ui";
import "@/styles/route-comparison.css";

export const selectionLimit = 8;
type Plan = Schema["ProcessPlan"];
type Props = { cards: CardSummary[]; close: () => void; refresh: () => void };
type Result = { plan: Plan } | { error: string; stale?: boolean };
type Estimate = NonNullable<Schema["TransitionResult"]["estimate"]>;

// Sum the exact decimal strings displayed for these transitions, without mixing
// estimates with T₀, batch quantities or the time standards.
function sumEstimates(rows: Estimate[]) {
  if (!rows.length) return null;
  const parts = rows.map((r) => r.time_min.split("."));
  const scale = Math.max(...parts.map(([, fraction]) => fraction?.length ?? 0));
  const sum = parts.reduce((s, [whole, fraction = ""]) => s + BigInt(whole + fraction.padEnd(scale, "0")), 0n);
  if (!scale) return String(sum);
  const digits = String(sum).padStart(scale + 1, "0");
  const fraction = digits.slice(-scale).replace(/0+$/, "");
  return digits.slice(0, -scale) + (fraction ? "." + fraction : "");
}

function overview(plan: Plan) {
  const ops = plan.operations;
  const archived = plan.engineering && needsReview(plan.engineering.inputs);
  const transitions = archived ? [] : plan.engineering?.operations.flatMap((op) => op.transitions) ?? [];
  const machines = new Set<string>();
  const tools = new Set<string>();
  for (const step of [...ops, ...transitions]) {
    if (step.machine) machines.add(step.machine.evidence_id);
    if ("tools" in step) step.tools.forEach((t) => tools.add(t.row_id));
    else if (step.tool) tools.add(step.tool.row_id);
  }
  const estimates = transitions.flatMap((t) => t.estimate ? [t.estimate] : []);
  const modes = transitions.filter((t) => t.mode?.time_min != null);
  const norms = plan.time_summary;
  const replacement = !!(archived || norms?.example || ops.some((op) => op.timing?.example));
  const complete = !replacement && norms?.complete && ops.length > 0 && norms.operation_count === ops.length &&
    norms.timed_count === ops.length && norms.batch_size === plan.batch_size;
  return {
    operations: ops.length, transitions: transitions.length, machines: machines.size, tools: tools.size,
    modes: modes.length, estimates: estimates.length, sum: sumEstimates(estimates),
    timed: ops.filter((op) => op.timing && !op.timing.example).length, replacement, batch: plan.batch_size,
    incomplete: replacement || plan.route_check?.complete === false,
    piece: complete ? norms.piece_min : null, setup: complete ? norms.setup_min : null,
    total: complete && plan.batch_size ? norms.batch_min : null,
  };
}

const value = (v?: string | null) => v == null ? "—" : formatValue(v);
const coverage = (done: number, all: number) => all ? done + " из " + all : "—";
const headings = ["Деталь", "Опер.", "Переходы", "Станки / инстр.", "Т₀ по режимам", "Оценки", "Σ оценок, мин",
  "Нормы", "Тшт, мин", "Тпз, мин", "Партия, шт.", "Тпарт, мин"];

function csvCell(input?: string | number | null) {
  const text = String(input ?? "").replace(/[\r\n\t]/g, " ");
  const safe = /^[\s\u0000-\u001f\u200b]*[=+@\-＝＋＠－]/u.test(text) ? "'" + text : text;
  return '"' + safe.replaceAll('"', '""') + '"';
}

function download(cards: CardSummary[], plans: Plan[]) {
  const header = ["Паспорт", "Деталь", "Исполнение", "Версия", "Полнота маршрута", "Операций", "Переходов", "Станков", "Позиций инструмента",
    "Переходов с Т₀ по режимам", "Переходов с оценкой", "Сумма укрупнённых оценок по отмеченным переходам, мин",
    "Нормировано операций", "Охват норм", "Нужна замена исходных данных", "Тшт, мин", "Тпз, мин", "Партия, шт.", "Тпарт, мин"];
  const data = cards.map((card, i) => {
    const row = overview(plans[i]);
    return [numberOf(card.series_id), card.name, "Исп. " + card.execution, plans[i].version,
      row.incomplete ? "Есть замечания" : "Проверка пройдена",
      row.operations, row.transitions, row.machines, row.tools, row.modes, row.estimates, row.sum?.replace(".", ","),
      row.timed, coverage(row.timed, row.operations), row.replacement ? "Да" : "Нет",
      row.piece?.replace(".", ","), row.setup?.replace(".", ","), row.batch, row.total?.replace(".", ",")];
  });
  const csv = [header, ...data].map((line) => line.map(csvCell).join(";")).join("\r\n");
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob(["\uFEFF", csv], { type: "text/csv;charset=utf-8" }));
  a.download = "route-comparison.csv";
  a.click();
  window.setTimeout(() => URL.revokeObjectURL(a.href), 5000);
}

function Breakdown({ plan }: { plan: Plan }) {
  const archived = plan.engineering && needsReview(plan.engineering.inputs);
  return <div className="comparison-steps">
    {plan.operations.map((step) => {
      const moves = archived ? [] : plan.engineering?.operations.find((op) => op.id === step.id)?.transitions ?? [];
      const equipment = new Set([step.machine, ...moves.map((t) => t.machine)].flatMap((m) =>
        m ? [m.model || m.machine] : []));
      const estimates = moves.flatMap((m) => m.estimate ? [m.estimate] : []);
      return <div key={step.id}>
        <b>{step.number} · {step.title}</b>
        <span>{[...equipment].join(", ") || "Станок не назначен"} · Инструмент {step.tools.length}</span>
        <span>Переходов {moves.length}{estimates.length > 0 && " · Оценки " + value(sumEstimates(estimates)) + " мин"}</span>
        <span>{step.timing && !step.timing.example ? "Тшт " + value(step.timing.piece_min) + " · Тпз " + value(step.timing.setup_min) + " мин" : "Без нормы"}</span>
      </div>;
    })}
  </div>;
}

function ComparisonRow({ card, result }: { card: CardSummary; result?: Result }) {
  const [expanded, expand] = useState(false);
  const plan = result && "plan" in result ? result.plan : undefined;
  const row = plan && overview(plan);
  return <>
    <tr className="comparison-row">
      <th scope="row">
        <Link href={"/cards/" + encodeURIComponent(card.id)} prefetch={false}>{card.name}</Link>
        <small>{numberOf(card.series_id)} · Исп. {card.execution} · Вер. {card.version}</small>
        {row?.incomplete && <small className="comparison-warning">Маршрут не завершён</small>}
        {row?.replacement && <small className="comparison-warning">Требуется заменить условные данные</small>}
      </th>
      {row ? <>
        <td data-label={headings[1]}>{row.operations ?
          <button type="button" className="link" aria-label={"Операции · " + numberOf(card.series_id)}
            aria-expanded={expanded} onClick={() => expand(!expanded)}>
            {row.operations}<Icon name="chevron-down1" />
          </button> : "—"}</td>
        <td data-label={headings[2]}>{row.transitions || "—"}</td>
        <td data-label={headings[3]}>{row.operations ? row.machines + " / " + row.tools : "—"}</td>
        <td data-label={headings[4]}>{coverage(row.modes, row.transitions)}</td>
        <td data-label={headings[5]}>{coverage(row.estimates, row.transitions)}</td>
        <td data-label={headings[6]} className="comparison-estimate">{value(row.sum)}
          {row.estimates > 0 && row.estimates < row.transitions && <small>Частично</small>}</td>
        <td data-label={headings[7]}>{coverage(row.timed, row.operations)}</td>
        <td data-label={headings[8]}>{value(row.piece)}</td>
        <td data-label={headings[9]}>{value(row.setup)}</td>
        <td data-label={headings[10]}>{row.batch ?? "—"}</td>
        <td data-label={headings[11]} className="comparison-total">{value(row.total)}</td>
      </> : <td className="comparison-message" colSpan={headings.length - 1}>
        {result && "error" in result ? result.error : "Загружаем маршрут…"}
      </td>}
    </tr>
    {expanded && plan && <tr className="comparison-detail"><td colSpan={headings.length}><Breakdown plan={plan} /></td></tr>}
  </>;
}

function Routes({ cards, close, refresh }: Props) {
  const [results, setResults] = useState<Result[]>([]);
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    async function read() {
      // One in flight, no proposal requests. Never combine a new plan with old registry details.
      for (const card of cards) {
        if (signal.aborted) return;
        let next: Result;
        try {
          const plan = await json<Plan>(projectPath + "/cards/" + encodeURIComponent(card.id) + "/process-plan", { signal });
          next = plan.card_id === card.id && plan.version === card.version && plan.input_version === card.input_version &&
            plan.execution === card.execution && plan.figure === card.figure ? { plan } :
            { error: "Паспорт изменился. Обновите список деталей.", stale: true };
        } catch (reason) { next = { error: message(reason) }; }
        if (signal.aborted) return;
        setResults((previous) => [...previous, next]);
      }
    }
    const id = window.setTimeout(read, 0);
    return () => { window.clearTimeout(id); controller.abort(); };
  }, [cards]);
  const loaded = results.flatMap((r) => "plan" in r ? [r.plan] : []);
  const stale = results.some((r) => "stale" in r && r.stale);
  return <>
    <div className="comparison-content">
      <table aria-label="Сравнение маршрутов и трудоёмкости">
        <thead><tr>{headings.map((label) => <th scope="col" key={label}>{label}</th>)}</tr></thead>
        <tbody>{cards.map((card, i) => <ComparisonRow key={card.id} card={card} result={results[i]} />)}</tbody>
      </table>
      <div className="comparison-notes">
        <p>Откройте число операций для детализации. Оснащение — разные станки и позиции склада.</p>
        <p>Т₀ и оценки показывают охват переходов. Σ оценок учитывает только переходы со справочной оценкой и в нормы не входит.</p>
        <p>Тшт и Тпз показаны только при полном охвате операций текущей версии. Для Тпарт также нужен размер партии. Прочерк означает отсутствие данных.</p>
      </div>
    </div>
    <footer>
      <small role="status">Загружено · {loaded.length} из {cards.length}</small>
      {stale && <button className="link" type="button" onClick={refresh}>Обновить список деталей</button>}
      {loaded.length === cards.length && <button className="link" type="button" onClick={() => download(cards, loaded)}>Скачать CSV</button>}
      <button className="button" type="button" onClick={close}>К выбору</button>
    </footer>
  </>;
}

export function RouteComparison(props: Props) {
  const ref = useRef<HTMLDialogElement>(null);
  const [revision, retry] = useState(0);
  useEffect(() => {
    const dialog = ref.current;
    dialog?.showModal();
    return () => dialog?.close();
  }, []);
  const { cards, close } = props;
  if (cards.length < 2 || cards.length > selectionLimit || cards.some((card) => card.sample)) return null;
  return (
    <dialog className="panel route-comparison" ref={ref} aria-label="Сравнение маршрутов"
      onCancel={(event) => { event.preventDefault(); close(); }}>
      <header>
        <h2>Сравнение маршрутов</h2>
        <button type="button" className="link" onClick={() => retry((n) => n + 1)}><Icon name="refresh-cw" />Обновить</button>
        <button type="button" className="comparison-close" aria-label="Закрыть сравнение" onClick={close}><Icon name="x" /></button>
      </header>
      <Routes key={revision} {...props} />
    </dialog>
  );
}
