"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { createContext, useContext, useState } from "react";
import { getSession } from "@/lib/api";
import { useRequest } from "./requests";
import { Failure, Icon } from "./ui";

export const initialFilters = { q: "", stage: "", author_id: "", cursors: [] as string[] };
type Session = Awaited<ReturnType<typeof getSession>>;
type Filters = typeof initialFilters;
const WorkspaceContext = createContext<(Session & {
  filters: Filters;
  setFilters: (next: Filters) => void;
}) | null>(null);

export function useWorkspace() {
  const context = useContext(WorkspaceContext);
  if (!context) throw new Error("Нет активного проекта.");
  return context;
}

/** Keep filters in memory when returning to the list from a card. */
export function Workspace({ children }: { children: React.ReactNode }) {
  const { value, error, retry } = useRequest(getSession);
  const [filters, setFilters] = useState(initialFilters);
  const path = usePathname();
  const sources = path === "/sources" || path.startsWith("/sources/");
  return (
    <>
      <header className="topbar">
        <Link href="/" className="brand"><span><Icon name="layers" /></span>ТехКонтроль</Link>
        <nav aria-label="Основные разделы">
          <Link href="/" aria-current={!sources ? "page" : undefined}>
            <Icon name={sources ? "sources-clipboard" : "clipboard-check"} />Проверки
          </Link>
          <Link href="/sources" aria-current={sources ? "page" : undefined}>
            <Icon name={sources ? "sources-database" : "database"} />Источники
          </Link>
        </nav>
        {value && (
          <div className="profile">
            <span className="project"><Icon name="shield-check" />{value.project.name}</span>
            <details onBlur={(event) => {
              if (!event.currentTarget.contains(event.relatedTarget)) event.currentTarget.open = false;
            }} onKeyDown={(event) => {
              if (event.key === "Escape") event.currentTarget.open = false;
            }}>
              <summary aria-label="Профиль пользователя">
                <span className="avatar">{value.user.display_name.split(" ").slice(0, 2).map((s) => s[0]).join("")}</span>
                <span className="username">{value.user.display_name}</span>
                <Icon name="chevron-down" />
              </summary>
              <div className="profile-details panel">
                <strong>{value.user.display_name}</strong>
                <p>{value.project.name}</p>
                <p>Используйте только учебные документы.</p>
              </div>
            </details>
          </div>
        )}
      </header>
      <main>
        {value ? (
          <WorkspaceContext.Provider value={{ ...value, filters, setFilters }}>
            {children}
          </WorkspaceContext.Provider>
        ) : error ? <Failure error={error} retry={retry} /> : <p className="notice" role="status">Открываем проект…</p>}
      </main>
    </>
  );
}
