import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { ApiError, changeRoute, getCard, saveProcessPlan, saveTiming, sessionResumed, type RouteCommand, type Schema } from "@/lib/api";
import {
  createEvidence, getReviewJob, submitReview, type PdfAddress, type ReviewCommand, type Version,
} from "@/lib/review";
import { message, useCommandKey } from "./requests";
import { ReviewHistory } from "./review-history";
import { ReviewSheet } from "./review-sheet";
import { ReportPanel } from "./report-panel";
import { ProcessPlan } from "./process-plan";
import { CardRules } from "./rules";
import { DocumentSearch } from "./document-search";
import { ToolPanel } from "./tool-panel";
import { Icon, numberOf, Status, Tile } from "./ui";
import { useWorkspace } from "./workspace";

type Tab = "review" | "tools" | "plan" | "details" | "history" | "report" | "rules" | "search";
type Props = {
  initial: Version;
  renderDetails: (version: Version, reload: () => void, edit: boolean, rerun: (saved: Version) => void) => ReactNode;
};

/** One source of truth for card versions across the drawing, history and stock tabs. */
export function ReviewWorkspace({ initial, renderDetails }: Props) {
  const { user } = useWorkspace();
  const [current, setCurrent] = useState(initial);
  const [tab, setTab] = useState<Tab>(initial.card.stage === "draft" ? "review" : "plan");
  const sections = useRef<HTMLElement>(null);
  const [focus, setFocus] = useState<string>();
  const [more, setMore] = useState(false);
  const [tapRequest, setTapRequest] = useState(false);
  const [bookQuery, setBookQuery] = useState<{ query: string; ref?: Schema["MethodReference"] }>();
  const [edit, setEdit] = useState(false);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");
  const [stale, setStale] = useState(false);
  const [manual, setManual] = useState(false);
  const [page, setPage] = useState(1);
  const [selection, setSelection] = useState<PdfAddress>();
  const [retry, setRetry] = useState(0);
  const evidenceKey = useCommandKey();
  const commandKey = useCommandKey();
  const planKey = useCommandKey();
  const timingKey = useCommandKey();
  const routeKey = useCommandKey();
  const { card, etag } = current;
  const job = card.latest_job;
  const pending = !!job && ["queued", "running", "retry_wait"].includes(job.status);
  const allow = (action: string) => card.available_actions.includes(action);

  useEffect(() => {
    const nav = sections.current;
    if (nav && nav.scrollWidth > nav.clientWidth) {
      nav.querySelector('[aria-current="page"]')?.scrollIntoView({ block: "nearest", inline: "nearest" });
    }
  }, [tab]);

  const refresh = useCallback(async () => {
    const next = await getCard(card.id);
    // A previous poll must not undo the switch to manual mode.
    setCurrent((prev) => prev.card.version > next.card.version ? prev : next);
    setStale(false);
  }, [card.id]);

  function reload() {
    setError("");
    setEdit(false);
    setRetry((n) => n + 1);
    void refresh().catch((e) => setError(message(e)));
  }

  useEffect(() => {
    if (!job || !(pending || job.status === "failed")) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    let retries = 0;
    const poll = async () => {
      try {
        const updated = await getReviewJob(job.id, controller.signal);
        if (controller.signal.aborted) return;
        if (["queued", "running", "retry_wait"].includes(updated.status)) {
          retries = 0;
          timer = setTimeout(poll, 1200);
          return;
        }
        if (pending) await refresh();
        if (updated.error && !controller.signal.aborted) setError(updated.error.message);
      } catch (e) {
        if (controller.signal.aborted) return;
        if (e instanceof ApiError && e.status === 401) {
          window.addEventListener(sessionResumed, () => setRetry((n) => n + 1), {
            once: true, signal: controller.signal,
          });
          return;
        }
        if (e instanceof ApiError && [0, 429, 502, 503, 504].includes(e.status) && retries < 3) {
          timer = setTimeout(poll, 2000 * 2 ** retries++);
          return;
        }
        setError(message(e));
      }
    };
    void poll();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [job, pending, refresh, retry]);

  function open(next: Tab, editing = false) {
    setMore(false);
    setTapRequest(false);
    setTab(next);
    setBookQuery(undefined);
    setFocus(undefined);
    setEdit(editing);
    setSelection(undefined);
    setManual(false);
  }

  function review(field?: string) {
    if (field === "execution") return open("details", allow("edit"));
    if (field === "tap" || field?.startsWith("tap:")) {
      open("tools");
      setTapRequest(true);
      setFocus(field.slice(4) || undefined);
      return;
    }
    open("review");
    setFocus(field);
    sections.current?.scrollIntoView({ block: "nearest" });
  }

  async function submit(command: ReviewCommand, area?: PdfAddress, version = current): Promise<boolean> {
    if (sending || stale) return false;
    setSending(true);
    setError("");
    try {
      if (area) {
        const saved = await createEvidence(card, area, evidenceKey({ etag, area }));
        if (command.path === "extractions") {
          command = { path: "extractions", body: { document_version_id: card.drawing_version_id, evidence_ids: [saved.id] } };
        } else if (command.path === "decisions") {
          command = { path: "decisions", body: {
            items: command.body.items.map((item) => ({ ...item, evidence_ids: [saved.id] })),
          } };
        }
      }
      await submitReview(version, command, commandKey({ etag: version.etag, command }));
      await refresh();
      if (command.path !== "manual-review") setSelection(undefined);
      setManual(command.path === "manual-review");
      return true;
    } catch (e) {
      setError(message(e));
      setStale(e instanceof ApiError && e.status === 412);
      return false;
    } finally {
      setSending(false);
    }
  }

  function extract() {
    return submit({ path: "extractions", body: { document_version_id: card.drawing_version_id, pages: [page] } }, selection);
  }

  async function savePlan(data: Schema["ProcessPlanEdit"]) {
    const saved = await saveProcessPlan(card.id, data, etag, planKey({ data, etag }));
    setCurrent((previous) => previous.card.version > saved.card.version ? previous : saved);
    setError("");
    setStale(false);
  }

  async function saveTimes(data: Schema["TimingRequest"]) {
    const saved = await saveTiming(card.id, data, etag, timingKey({ data, etag }));
    setCurrent((previous) => previous.card.version > saved.card.version ? previous : saved);
    setError("");
    setStale(false);
  }

  async function commitRoute(command: RouteCommand) {
    const saved = await changeRoute(card.id, command, etag, routeKey({ command, etag }));
    setCurrent((previous) => previous.card.version > saved.card.version ? previous : saved);
    setError("");
    setStale(false);
  }

  function rerun(saved: Version) {
    // Do not race a user in another tab by re-reading an unrelated version before POST.
    setCurrent(saved);
    open("plan");
    setPage(1);
    void submit({ path: "extractions", body: {
      document_version_id: saved.card.drawing_version_id, pages: [1],
    } }, undefined, saved);
  }

  function enterManual() {
    if (card.stage === "draft" || card.stage === "processing") void submit({ path: "manual-review" });
    else setManual(true);
  }

  const busy = sending || pending || stale;
  const tabs = [
    { id: "plan", text: "Маршрут", icon: "arrow-down-up" },
    { id: "review", text: "Сверка", icon: "review-scan-search" },
    { id: "tools", text: "Инструмент", icon: "review-wrench" },
    { id: "report", text: "Лист сверки", icon: "review-file-text" },
    { id: "search", text: "Поиск", icon: "search" },
    { id: "rules", text: "Правила", icon: "clipboard-check1" },
    { id: "history", text: "История", icon: "history" },
    { id: "details", text: "Параметры", icon: "pencil" },
  ] as const;

  return (
    <div className="review-workspace">
      <header className="review-header">
        <div className="review-title">
          <Link className="review-outline" aria-label="Все детали" href="/"><Icon name="review-arrow-left" /></Link>
          <div className="review-title-main">
            <div><h1>{card.name}</h1><Status stage={card.stage} /></div>
            <small>{numberOf(card.series_id)} · Исп. {card.execution} · Рис. {card.figure}
              {card.author_id !== user.id && " · Только просмотр"}
              {card.batch_size != null && " · Партия " + card.batch_size.toLocaleString("ru-RU") + " шт."}</small>
          </div>
          {tab === "plan" && allow("edit") && <button className="review-outline edit-part" aria-label="Изменить параметры" disabled={busy} onClick={() => open("details", true)}>
            <Icon name="pencil" /><span>Изменить параметры</span>
          </button>}
          {tab === "review" && allow("edit") && !manual && (
            <button type="button" className="link" disabled={busy} onClick={() => open("details", true)}>Сменить исполнение</button>
          )}
          {tab === "review" && (manual && allow("extract") ? (
            <button className="review-outline" disabled={busy} onClick={extract}>
              <Icon name="refresh-cw" />{selection ? "Сверить область" : "Повторить анализ"}
            </button>
          ) : allow("manual_review") && (
            <button className="review-outline" disabled={sending || stale || (pending && job?.type !== "extract")} onClick={enterManual}>
              <Icon name="pencil" />Ручной режим
            </button>
          ))}
        </div>
        <div className="review-subheader">
          <nav ref={sections} aria-label="Разделы проверки">
            {tabs.filter(({ id }, index) => index < 5 || more || tab === id).map(({ id, text, icon }) => (
              <button key={id} aria-current={tab === id ? "page" : undefined} onClick={() => open(id)}
                disabled={sending || (id === "tools" && (card.stage === "draft" || card.stage === "processing"))}>
                <Icon name={id === "tools" && tab === "tools" ? "active-review-wrench" :
                  id === "report" && tab === "report" ? "active-report" :
                  id === "review" && tab !== "review" ? "active-review-scan-search" : icon} />{text}
              </button>
            ))}
          </nav>
          <button type="button" className="more-sections" aria-expanded={more}
            onClick={() => setMore(!more)} title="Правила, история и параметры детали">
            {more ? "Свернуть" : "Ещё"}<Icon name="chevron-down1" />
          </button>
        </div>
      </header>
      {error && <div className="review-error" role="alert">
        {error}
        <button className="link" onClick={reload}>{stale ? "Загрузить актуальную версию" : "Обновить статус"}</button>
      </div>}
      {tab === "review" && card.plan_edit?.operations.some((op) => op.machine || op.tools?.length || op.calculation || op.timing) &&
        <details className="plan-change-note"><summary>Что изменится в маршруте при исправлении данных?</summary>
          Подтверждение распознанной группы сохраняет другие выноски. Исправление исходных размеров или повторный
          анализ может снять назначения и расчёты. Предыдущая версия останется в истории.</details>}
      {tab === "review" && <ReviewSheet key={focus ?? "auto"} card={card} initialField={focus} busy={busy} manual={manual} setManual={setManual}
        page={page} setPage={setPage} selection={selection} setSelection={setSelection}
        extract={extract} editCard={() => open("details", true)} tools={(id) => {
          open("tools"); setTapRequest(true); setFocus(id);
        }}
        decideMany={(items) => submit({ path: "decisions", body: { items } })}
        decide={(item, region) => submit({ path: "decisions", body: { items: [item] } }, region)} />}
      {(tab === "plan" || tab === "tools") && (pending ? <section className="panel notice" role="status">
        <Tile icon="scan-search" />
        <h2>{job?.type === "extract" ? "Читаем чертёж и собираем паспорт" : "Обновляем данные детали"}</h2>
        <p>Исполнение {card.execution} · Рис. {card.figure}. После обработки появится предварительный маршрут.</p>
        <button className="link" onClick={() => open("review")}>Открыть чертёж</button>
      </section> :
        <ProcessPlan key={tab + ":" + card.id + ":" + card.version} card={card} reload={reload} save={savePlan} saveTimes={saveTimes}
          commitRoute={commitRoute} initialTapRequest={tapRequest} onParameters={() => open("details", true)}
          handbook={(query, ref) => {
            open("search");
            setBookQuery({ query, ref });
            sections.current?.scrollIntoView({ block: "start" });
          }}
          tapPanel={tab === "tools" && <ToolPanel card={card} etag={etag} reload={reload} initialEvidenceId={focus}
            onBack={(id) => review(id ? "thread:" + id : "thread")} onReport={() => open("report")} />}
          review={review} tools={() => open("tools")} />)}
      {tab === "report" && <ReportPanel card={card} etag={etag} reload={reload}
        review={review} onBack={() => open("review")} onHistory={() => open("history")} onChecks={() => open("rules")} />}
      {tab === "rules" && <CardRules card={card} busy={busy} review={review}
        run={(body) => submit({ path: "checks", body })} />}
      {tab === "search" && <DocumentSearch key={card.input_version + "/" + (bookQuery?.query ?? "")} card={card}
        initialScope={bookQuery ? "handbook" : "project"} initialQuery={bookQuery?.query} reference={bookQuery?.ref} />}
      {tab === "history" && <ReviewHistory card={card} />}
      {tab === "details" && renderDetails(current, reload, edit && !busy, rerun)}
    </div>
  );
}
