import Image from "next/image";
import Link from "next/link";
import type { Stage } from "@/lib/api";

const sizes = {
  "arrow-down-up": 16, "arrow-left": 17, "arrow-right": 17, "arrow-right-disabled": 17,
  "chevron-down": 16, "chevron-left": 16, "chevron-right": 18, "chevron-right1": 16,
  "clipboard-check": 17, "cloud-upload": 25, database: 17, database1: 15,
  "file-text": 21, layers: 23, plus: 17, "scan-search": 21, search: 18,
  "shield-check": 17, wrench: 21, x: 19,
  "review-arrow-left": 18, pencil: 17, "review-scan-search": 17, "review-wrench": 17,
  "review-file-text": 17, history: 17, user: 15, "file-text1": 18, minus: 16,
  "review-plus": 16, scan: 18, maximize2: 17, crosshair: 16, "circle-check": 16,
  "review-check": 17, "circle-alert": 18, check1: 18, "refresh-cw": 17,
  "review-crosshair": 16, "circle-check1": 18, info: 18, crosshair1: 16,
  "active-review-scan-search": 17, "active-review-wrench": 17, "arrow-left1": 17,
  "active-report": 17, "chevron-down1": 16,
  "clipboard-check1": 17, "book-open": 21, "sources-clipboard": 17,
  "sources-database": 17, "sources-back": 18, "triangle-alert": 18,
};

/** Local SVGs retain the dimensions exported from the design. */
export function Icon({ name }: { name: keyof typeof sizes }) {
  return <Image src={`/icons/${name}.svg`} alt="" width={sizes[name]} height={sizes[name]} unoptimized />;
}

export function Tile({ icon = "file-text" }: { icon?: "file-text" | "scan-search" | "wrench" }) {
  return <span className={`tile ${icon}`}><Icon name={icon} /></span>;
}

export const stages: Record<Stage, string> = {
  draft: "Черновик", processing: "В работе", review: "На проверке",
  ready: "Готова к выпуску", issued: "Выпущен", archived: "Архив",
};

export function Status({ stage }: { stage: Stage }) {
  return <span className={`badge ${stage}`}>{stages[stage]}</span>;
}

export function BackLink() {
  return <Link href="/" className="back"><Icon name="arrow-left" />Все проверки</Link>;
}

export function NewCardLink() {
  return <Link className="button" href="/cards/new"><Icon name="plus" />Новая проверка</Link>;
}

export function Failure({ error, retry }: { error: string; retry: () => void }) {
  return (
    <div className="notice" role="alert">
      {error}
      <button type="button" className="link" onClick={retry}>Повторить</button>
    </div>
  );
}

export function numberOf(seriesId: string) {
  return seriesId.replace(/^pr-/i, "ПР-");
}

export function dateTime(iso: string) {
  return new Date(iso).toLocaleString("ru-RU", {
    timeZone: "Europe/Moscow", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit",
  }).replace(/[.]( г[.])?,? /, ", ");
}

export function fileInfo(bytes: number, pages: number | null) {
  const size = bytes < 1000 ? `${bytes} Б` : bytes < 1e6 ? `${Math.round(bytes / 1000)} КБ`
    : `${(bytes / 1e6).toLocaleString("ru-RU", { maximumFractionDigits: 2 })} МБ`;
  return pages ? `${plural(pages, "лист", "листа", "листов")} · ${size}` : size;
}

export function plural(n: number, one: string, few: string, many: string) {
  const form = new Intl.PluralRules("ru").select(n);
  return `${n} ${form === "one" ? one : form === "few" ? few : many}`;
}

export function Pager({ cursors, next, change, children }: {
  cursors: string[];
  next: string | null;
  change: (cursors: string[]) => void;
  children: React.ReactNode;
}) {
  return (
    <footer className="pager">
      <small>{children}</small>
      <nav aria-label="Страницы">
        <button aria-label="Предыдущая страница" disabled={!cursors.length}
          onClick={() => change(cursors.slice(0, -1))}><Icon name="chevron-left" /></button>
        <span aria-current="page">{cursors.length + 1}</span>
        <button aria-label="Следующая страница" disabled={!next}
          onClick={() => next && change([...cursors, next])}><Icon name="chevron-right1" /></button>
      </nav>
    </footer>
  );
}
