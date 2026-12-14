"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { createContext, useContext, useMemo, useState } from "react";
import { listMemberNames, type Session } from "@/lib/api";
import { useRequest } from "./requests";
import { useSession } from "./session";
import { Icon } from "./ui";

export const initialFilters = { q: "", stage: "", author_id: "", cursors: [] as string[] };
type Filters = typeof initialFilters;
const WorkspaceContext = createContext<(Session & {
  authors: ReadonlyMap<string, string>;
  authorName: (id: string) => string;
  filters: Filters;
  setFilters: (next: Filters) => void;
}) | null>(null);

export function useWorkspace() {
  const context = useContext(WorkspaceContext);
  if (!context) throw new Error("Нет активного проекта.");
  return context;
}

export function Workspace({ children }: { children: React.ReactNode }) {
  const { session, hidden, screen, logout } = useSession();
  return <>
    {session && <div key={session.user.id} hidden={hidden} inert={hidden}>
      <ProjectWorkspace value={session} logout={logout}>{children}</ProjectWorkspace>
    </div>}
    {screen}
  </>;
}

/** Project state belongs to this user and is discarded on logout or account change. */
function ProjectWorkspace({ value, logout, children }: {
  value: Session; logout: () => Promise<void>; children: React.ReactNode;
}) {
  const [filters, setFilters] = useState(initialFilters);
  const [leaving, setLeaving] = useState(false);
  const [error, setError] = useState("");
  const path = usePathname();
  const sources = path === "/sources" || path.startsWith("/sources/");
  // Open the project immediately. Keep our own name even if the directory is offline.
  const directory = useRequest(listMemberNames);
  const authors = useMemo(() => {
    const names = new Map(directory.value);
    names.set(value.user.id, value.user.display_name);
    return new Map([...names].sort((a, b) => a[1].localeCompare(b[1], "ru")));
  }, [directory.value, value.user]);
  const authorName = (id: string) => authors.get(id) ??
    (directory.value || directory.error ? "Имя недоступно" : "…");

  async function leave() {
    if (leaving) return;
    setLeaving(true);
    setError("");
    try {
      await logout();
    } catch {
      setError("Не удалось выйти. Проверьте соединение и повторите попытку.");
      setLeaving(false);
    }
  }
  return (
    <>
      <header className="topbar">
        <Link href="/" className="brand"><span><Icon name="layers" /></span>ТехКонтроль</Link>
        <nav aria-label="Основные разделы">
          <Link href="/" aria-current={!sources ? "page" : undefined}>
            <Icon name={sources ? "sources-clipboard" : "clipboard-check"} />Детали
          </Link>
          <Link href="/sources" aria-current={sources ? "page" : undefined}>
            <Icon name={sources ? "sources-database" : "database"} />Источники
          </Link>
        </nav>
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
              {error && <p role="alert">{error}</p>}
              <button type="button" className="logout" aria-disabled={leaving} onClick={leave}>
                {leaving ? "Выходим…" : "Выйти"}
              </button>
            </div>
          </details>
        </div>
      </header>
      <main>
        <WorkspaceContext.Provider value={{ ...value, authors, authorName, filters, setFilters }}>
          {children}
        </WorkspaceContext.Provider>
      </main>
    </>
  );
}
