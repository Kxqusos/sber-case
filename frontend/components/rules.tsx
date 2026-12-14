import { useCallback, useState } from "react";
import { json, projectPath, type Card, type Page, type Schema } from "@/lib/api";
import { fieldName } from "@/lib/review";
import { EvidenceDialog } from "./evidence-dialog";
import { useRequest } from "./requests";
import { dateTime, Failure, Icon, Pager } from "./ui";
import "@/styles/rules.css";

type Rule = Schema["Rule"];
type Ruleset = Schema["Ruleset"];
type CheckRun = Schema["CheckRun"];
type CardProps = {
  card: Card;
  busy: boolean;
  run: (body: Schema["CheckRequest"]) => Promise<boolean>;
  review?: (field?: string) => void;
};

const statusLabels = {
  approved: ["Утверждено", "succeeded"], training: ["Не утверждено", "review"],
  unavailable: ["Недоступно", ""], passed: ["Проверено", "succeeded"],
  failed: ["Расхождение", "failed"], needs_review: ["Нужна сверка", "review"],
};

function RuleBadge({ status }: { status: Rule["status"] | Schema["CheckState"] }) {
  const [label, tone] = statusLabels[status];
  return <span className={`badge ${tone}`}>{label}</span>;
}

function officialSource(rule: Rule) {
  const url = rule.source_url;
  return url && /^https:\/\/protect\.gost\.ru\/gost\/details\/[0-9a-f-]+$/i.test(url) ? url : null;
}

function Reference({ rule, link }: { rule: Rule; link?: boolean }) {
  const url = link && officialSource(rule);
  return <strong>{url ? (
    <a className="standard-link" href={url} target="_blank" rel="noopener noreferrer"
      aria-label={`Открыть ${rule.edition} в каталоге Росстандарта в новой вкладке`}>{rule.edition}</a>
  ) : rule.edition}　·　{rule.clause}</strong>;
}

function RuleDetails({ rule, link }: { rule: Rule; link?: boolean }) {
  const url = link && officialSource(rule);
  return (
    <dl className="rule-details">
      {url && <>
        <dt>Источник</dt>
        <dd><a className="standard-link" href={url} target="_blank" rel="noopener noreferrer">
          {rule.edition} в каталоге Росстандарта
        </a></dd>
      </>}
      <dt>Когда применяется</dt><dd>{rule.applies_to}</dd>
      <dt>Исключения</dt><dd>{rule.exceptions.join(" · ") || "Не указаны"}</dd>
      <dt>Статус</dt><dd><RuleBadge status={rule.status} />{rule.required ? "Обязательное правило" : "Справочное правило"}</dd>
    </dl>
  );
}

function Scope({ profile }: { profile: Ruleset }) {
  return (
    <>
      {profile.rules.some((rule) => rule.status !== "approved") && (
        <div className="rule-note">
          <Icon name="info" />
          <div><strong>Профиль не утверждён для выпуска</strong>
            <p>Службе стандартизации предприятия нужно подтвердить редакции правил и исключения.
              Повторная сверка полей это ограничение не снимет.</p>
          </div>
        </div>
      )}
      <p>{profile.applies_to}</p>
      {!!profile.required_fields.length && <div>
        <h3>Обязательные поля</h3>
        <p>{profile.required_fields.map(fieldName).join(", ")}</p>
      </div>}
      <small>Редакция {profile.edition} · {dateTime(profile.updated_at)} МСК</small>
    </>
  );
}

/** Read-only catalogue. The visible edition is taken from the server, not from the rule code. */
export function RuleCatalogue({ back }: { back: () => void }) {
  const [cursors, setCursors] = useState<string[]>([]);
  const [active, setActive] = useState("");
  const load = useCallback(() => {
    const cursor = cursors.at(-1);
    return json<Page<Ruleset>>(projectPath + "/rulesets" + (cursor ? "?cursor=" + encodeURIComponent(cursor) : ""));
  }, [cursors]);
  const { value, error, retry } = useRequest(load);
  if (error) return <Failure error={error} retry={retry} />;
  if (!value) return <p className="panel notice" role="status">Загружаем профили…</p>;
  const profile = value.items.find((item) => item.id === active) ?? value.items[0];
  if (!profile) return <p className="panel notice">В проекте пока нет профилей проверки.</p>;
  return (
    <div className="review-grid rules-grid">
      <section className="panel rule-catalogue">
        {value.items.length > 1 && <select aria-label="Профиль правил" value={profile.id}
          onChange={(e) => setActive(e.target.value)}>
          {value.items.map((item) => <option key={item.id} value={item.id}>{item.name} · {item.edition}</option>)}
        </select>}
        <div className="review-between">
          <h2>{profile.name}　/　{profile.edition}</h2>
          {profile.rules.some((item) => item.status === "training") && <span className="badge review">Предварительная проверка</span>}
        </div>
        {!profile.rules.length && <p className="notice">Правила ещё не опубликованы.</p>}
        {profile.rules.map((rule) => (
          <details className="rule-row" key={profile.id + rule.code}>
            <summary>
              <span className="tile"><Icon name="book-open" /></span>
              <span><Reference rule={rule} /><small>{rule.description}</small></span>
              {rule.status !== "training" && <RuleBadge status={rule.status} />}
              <Icon name="chevron-down1" />
            </summary>
            <RuleDetails rule={rule} link />
          </details>
        ))}
        {(value.next_cursor || cursors.length > 0) && (
          <Pager cursors={cursors} change={setCursors} next={value.next_cursor}>Профили проверки</Pager>
        )}
      </section>
      <aside className="panel rule-aside">
        <h2>Область применения</h2>
        <Scope profile={profile} />
        <button className="review-outline" onClick={back}><Icon name="arrow-left1" />К источникам</button>
      </aside>
    </div>
  );
}

function RunAction({ card, busy, run }: CardProps) {
  const [reason, setReason] = useState("");
  if (!card.available_actions.includes("check")) return null;
  const repeated = !!card.check_run_id;
  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (busy || (repeated && !reason.trim())) return;
    if (await run(reason.trim() ? { reason: reason.trim() } : {})) setReason("");
  }
  return (
    <form className="run-rules" onSubmit={submit}>
      {repeated && (
        <label>Причина повторной сверки
          <input required value={reason} onChange={(e) => setReason(e.target.value)}
            maxLength={4000} placeholder="Что нужно проверить повторно?" disabled={busy} />
        </label>
      )}
      <button className="button" disabled={busy || (repeated && !reason.trim())}>
        <Icon name="clipboard-check" />{repeated ? "Повторить сверку" : "Проверить по правилам"}
      </button>
      <small>Используются текущие значения паспорта. Повторное распознавание не запускается.</small>
    </form>
  );
}

function RuleResult({ result, rule, show, card, review }: Pick<CardProps, "card" | "review"> & {
  result: Schema["RuleResult"]; rule?: Rule; show: (id: string) => void;
}) {
  const field = card.fields.find((item) => item.field === result.field);
  const group = field?.thread_groups?.find((item) => result.evidence_ids.includes(item.evidence_id));
  const target = group ? "thread:" + group.evidence_id : result.field;
  const execution = result.field === "execution";
  const actionable = result.status !== "passed" && (field || execution);
  return (
    <article className="rule-result">
      <div className="review-between">
        <h3>{fieldName(result.field)}</h3>
        <RuleBadge status={result.status} />
      </div>
      {rule && <Reference rule={rule} link />}
      <p>{result.message}</p>
      {!actionable && result.status !== "passed" && !field && review &&
        <button type="button" className="link" onClick={() => review()}>Открыть чертёж для сверки</button>}
      {(result.evidence_ids.length > 0 || (actionable && review)) && (
        <div className="history-links">
          {actionable && review && <button type="button" className="link" onClick={() => review(target)}>
            <Icon name="review-scan-search" />
            {execution ? "Сверить исполнение и рисунок" : `Сверить «${fieldName(result.field)}»`}
          </button>}
          {result.evidence_ids.map((id, i) => <button className="link" key={id} onClick={() => show(id)}>
            <Icon name="crosshair1" />Источник {i + 1}
          </button>)}
        </div>
      )}
      {rule && <details>
        <summary>Основание и исключения</summary>
        <p>{rule.description}</p>
        <RuleDetails rule={rule} />
      </details>}
    </article>
  );
}

function Results({ check, profile, show, card, review }: Pick<CardProps, "card" | "review"> & {
  check: CheckRun; profile: Ruleset; show: (id: string) => void;
}) {
  const [filter, setFilter] = useState("");
  // Release authority is a property of the profile, not a missing value in the drawing.
  const results = check.results.filter((item) => item.rule_code && item.rule_code !== "release_authorization");
  const states: Schema["CheckState"][] = ["failed", "needs_review", "unavailable", "passed"];
  const ordered = states.flatMap((status) => results.filter((item) => item.status === status));
  return (
    <>
      <div className="review-between rule-filters">
        <small>Версия паспорта {check.version} · {dateTime(check.updated_at)} МСК</small>
        <select aria-label="Статус проверки правил" value={filter} onChange={(e) => setFilter(e.target.value)}>
          <option value="">Все результаты · {results.length}</option>
          {states.map((status) => {
            const count = results.filter((item) => item.status === status).length;
            return count > 0 && <option key={status} value={status}>{statusLabels[status][0]} · {count}</option>;
          })}
        </select>
      </div>
      {ordered.filter((item) => !filter || item.status === filter).map((result) =>
        <RuleResult key={JSON.stringify([result.rule_code, result.field, result.evidence_ids])} result={result}
          card={card} review={review} show={show} rule={profile.rules.find((rule) => rule.code === result.rule_code)} />)}
    </>
  );
}

/** A past run stays in history. Never use a different run to fill an empty current result. */
export function CardRules(props: CardProps) {
  const { card } = props;
  const [evidence, setEvidence] = useState<string>();
  const load = useCallback(async () => {
    const recent = await json<Page<CheckRun>>(`${projectPath}/cards/${encodeURIComponent(card.id)}/checks?limit=1`);
    const check = recent.items[0];
    const current = check && check.id === card.check_run_id && check.input_version === card.input_version &&
      check.ruleset_id === card.ruleset_id;
    const profile = current && check.ruleset_id ?
      await json<Ruleset>(projectPath + "/rulesets/" + encodeURIComponent(check.ruleset_id)) : undefined;
    return { check, current, profile };
  }, [card.id, card.input_version, card.check_run_id, card.ruleset_id]);
  const { value, error, retry } = useRequest(load);
  const check = value?.check;
  const profile = value?.profile;
  const pending = ["queued", "running", "retry_wait"].includes(card.latest_job?.status ?? "");
  return (
    <div className="review-grid rules-grid">
      <section className="panel rule-catalogue">
        <div className="review-between">
          <h2>Результаты сверки</h2>
          {value?.current && profile?.rules.some((item) => item.status !== "approved") &&
            <span className="badge review">Предварительная проверка</span>}
        </div>
        {error ? <Failure error={error} retry={retry} /> :
          !value || pending ? <p className="notice" role="status">{pending ? "Дождитесь завершения задания…" : "Загружаем сверку…"}</p> :
          !check ? <p className="notice">{card.stage === "draft" ?
            "Откройте ручной режим или начните распознавание на вкладке «Сверка»." : "Для этого паспорта пока нет результатов сверки."}</p> :
          !value.current ? <p className="notice">Данные изменились. Выполните новую сверку.</p> :
          !profile || !check.results.some((item) => item.rule_code && item.rule_code !== "release_authorization") ?
            <p className="notice">В предыдущей сверке профиль правил не применялся. Повторите сверку.</p> :
            <Results key={check.id} check={check} profile={profile} show={setEvidence} card={card} review={props.review} />}
        {!error && value && !pending && !check && props.review &&
          <button type="button" className="link" onClick={() => props.review?.()}>Открыть чертёж для сверки</button>}
      </section>
      <aside className="panel rule-aside">
        <h2>{profile?.name ?? "Профиль проверки"}</h2>
        {profile ? <Scope profile={profile} /> : <p>Проверка по отдельным пунктам не подтверждает соответствие изделия ГОСТ.</p>}
        <RunAction {...props} />
      </aside>
      {evidence && <EvidenceDialog id={evidence} close={() => setEvidence(undefined)} />}
    </div>
  );
}
