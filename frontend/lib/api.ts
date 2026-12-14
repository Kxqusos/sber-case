import type { components } from "./contract";

export type Schema = components["schemas"];
export type User = Schema["User"];
export type Project = Schema["Project"];
export type Stage = Schema["Stage"];
export type CardSummary = Schema["CardSummary"];
export type CardCreate = Schema["CardCreate"];
export type CardCreated = Schema["CardCreated"];
export type Card = Schema["Card"];
export type CatalogSnapshot = Schema["CatalogSnapshot"];
export type Document = Schema["Document"];
export type Job = Schema["Job"];
export type Page<T> = { items: T[]; next_cursor: string | null };

const root = "/api/v1";
const encode = encodeURIComponent;
// Set only after the workspace has opened the user's project in the browser.
export let projectPath: string;
export const sessionExpired = "techcontrol:session-expired";
export const sessionResumed = "techcontrol:session-resumed";
let workspace: AbortController | null = null;

/** An expired or replaced session must not let old work continue under a new login. */
export function closeWorkspace() {
  const previous = workspace;
  workspace = null;
  previous?.abort();
}

export class ApiError extends Error {
  constructor(public readonly status: number, message: string) {
    super(message);
  }
}

export async function request(path: string, init?: RequestInit): Promise<Response> {
  const scoped = path.startsWith(root + "/projects/");
  const active = scoped ? workspace : null;
  if (scoped && !active) throw new ApiError(401, "После входа повторите действие.");
  const timeout = AbortSignal.timeout(60_000);
  const signals = [timeout];
  if (init?.signal) signals.push(init.signal);
  if (active) signals.push(active.signal);
  const signal = AbortSignal.any(signals);
  let response: Response;
  try {
    response = await fetch(path, {
      ...init,
      signal,
      cache: "no-store",
      mode: "same-origin",
      redirect: "error",
    });
  } catch (error) {
    if (init?.signal?.aborted) throw error;
    if (active?.signal.aborted) throw new ApiError(401, "После входа повторите действие.");
    throw new ApiError(0, "Нет ответа от сервера. Повторите запрос.");
  }
  if (active && active !== workspace) throw new ApiError(401, "После входа повторите действие.");
  if (active && response.status === 401 && active === workspace) {
    closeWorkspace();
    window.dispatchEvent(new Event(sessionExpired));
    throw new ApiError(401, "После входа повторите действие.");
  }
  if (!response.ok) {
    const data: Schema["ApiError"] | null = await response.json().catch(() => null);
    throw new ApiError(response.status, data?.error?.message || "Сервис недоступен. Повторите запрос.");
  }
  return response;
}

export async function json<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await request(path, init);
  return response.json();
}

export type Session = { user: User; project: Project };

export function openWorkspace(session: Session) {
  closeWorkspace();
  projectPath = root + "/projects/" + encode(session.project.id);
  workspace = new AbortController();
}

export function getAuthConfig(signal: AbortSignal) {
  return json<Schema["AuthConfig"]>(root + "/auth/config", { signal });
}

export async function signIn(credentials: Schema["LoginRequest"] | null, signal: AbortSignal) {
  return credentials
    ? json<User>(root + "/auth/login", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(credentials), signal,
    })
    : json<User>(root + "/demo/session", { method: "POST", signal });
}

export async function signOut() {
  await request(root + "/auth/logout", { method: "POST" });
}

export async function getSession(signal: AbortSignal, current?: Session): Promise<Session | null> {
  let user: User;
  try {
    user = await json<User>(root + "/me", { signal });
  } catch (error) {
    if (!(error instanceof ApiError) || error.status !== 401) throw error;
    return null;
  }
  if (workspace && current?.user.id === user.id && current.user.display_name === user.display_name) return current;
  const projects = await json<Page<Project>>(root + "/projects", { signal });
  const project = projects.items[0];
  if (!project) throw new ApiError(403, "Нет доступных проектов.");
  return { user, project };
}

type Filters = { q?: string; stage?: string; author_id?: string; cursor?: string; limit?: number };

function query(filters: Filters) {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(filters)) {
    if (value !== undefined && value !== "") params.set(key, String(value));
  }
  return params.size ? "?" + params : "";
}

export function listCards(filters: Filters = {}) {
  return json<Page<CardSummary>>(projectPath + "/cards" + query(filters));
}

/** Only public display names are needed for attribution in this workspace. */
export async function listMemberNames(signal: AbortSignal) {
  const names = new Map<string, string>();
  const seen = new Set<string>();
  let cursor: string | undefined;
  do {
    const page: Schema["MemberPage"] = await json(projectPath + "/members" + query({ limit: 100, cursor }), { signal });
    for (const { user } of page.items) names.set(user.id, user.display_name);
    cursor = page.next_cursor ?? undefined;
    if (cursor && seen.has(cursor)) break;
    if (cursor) seen.add(cursor);
  } while (cursor);
  return names;
}

export function listDocuments(cursor?: string) {
  return json<Page<Document>>(projectPath + "/documents" + query({ cursor }));
}

export async function listSnapshots() {
  const page = await json<Page<CatalogSnapshot>>(projectPath + "/catalog-snapshots");
  return page.items;
}

export function contentUrl(versionId: string) {
  return projectPath + "/document-versions/" + encode(versionId) + "/content";
}

export function previewUrl(versionId: string) {
  return projectPath + "/document-versions/" + encode(versionId) + "/preview";
}

/** Stop polling on unmount. An accepted import continues independently in the worker. */
export async function uploadDrawing(file: File, key: string, signal?: AbortSignal) {
  const body = new FormData();
  body.append("file", file);
  body.append("kind", "drawing");
  const response = await request(projectPath + "/documents", {
    method: "POST", headers: { "Idempotency-Key": key }, body, signal,
  });
  const accepted: Schema["ImportAccepted"] = await response.json();
  const location = response.headers.get("Location");
  if (location !== projectPath + "/jobs/" + encode(accepted.job_id)) {
    throw new ApiError(502, "Не удалось получить адрес задания.");
  }
  const until = Date.now() + 120_000;
  do {
    const job = await json<Job>(location, { signal });
    if (job.status === "succeeded" && job.result?.pages) {
      return { versionId: accepted.document_version_id, pages: job.result.pages };
    }
    if (job.status === "failed" || job.status === "cancelled") {
      throw new ApiError(422, job.error?.message ?? "Загрузка прервана. Выберите другой файл.");
    }
    await new Promise((resolve) => setTimeout(resolve, 750));
  } while (Date.now() < until);
  throw new ApiError(504, "Импорт ещё идёт. Повторите запрос или проверьте статус в источниках.");
}

export function createCard(data: CardCreate, key: string) {
  return json<CardCreated>(projectPath + "/cards", {
    method: "POST",
    headers: { "Idempotency-Key": key, "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
}

async function versionedCard(response: Response) {
  const etag = response.headers.get("ETag");
  if (!etag) throw new ApiError(502, "Сервер не передал версию паспорта.");
  const card: Card = await response.json();
  return { card, etag };
}

export async function getCard(id: string) {
  return versionedCard(await request(projectPath + "/cards/" + encode(id)));
}

export async function saveProcessPlan(id: string, data: Schema["ProcessPlanEdit"], etag: string, key: string) {
  const response = await request(projectPath + "/cards/" + encode(id) + "/process-plan", {
    method: "PUT",
    headers: { "Content-Type": "application/json", "If-Match": etag, "Idempotency-Key": key },
    body: JSON.stringify(data),
  });
  return versionedCard(response);
}

export async function saveTiming(id: string, data: Schema["TimingRequest"], etag: string, key: string) {
  const response = await request(projectPath + "/cards/" + encode(id) + "/process-plan/timing", {
    method: "PUT",
    headers: { "Content-Type": "application/json", "If-Match": etag, "Idempotency-Key": key },
    body: JSON.stringify(data),
  });
  return versionedCard(response);
}

export type RouteCommand =
  | { action: "engineering"; body: Schema["EngineeringRequest"] }
  | { action: "tools/suggestions"; body: Schema["RouteToolApply"] }
  | { action: "finalize"; body: Schema["FinalizeRouteRequest"] }
  | { action: "reopen"; body: Schema["ReopenRouteRequest"] };

export async function changeRoute(id: string, command: RouteCommand, etag: string, key: string) {
  const response = await request(projectPath + "/cards/" + encode(id) + "/process-plan/" + command.action, {
    method: command.action === "engineering" || command.action === "tools/suggestions" ? "PUT" : "POST",
    headers: { "Content-Type": "application/json", "If-Match": etag, "Idempotency-Key": key },
    body: JSON.stringify(command.body),
  });
  return versionedCard(response);
}

export async function updateCard(
  id: string, patch: Pick<Schema["CardPatch"], "name" | "execution" | "figure" | "batch_size">,
  etag: string, key: string,
) {
  const response = await request(projectPath + "/cards/" + encode(id), {
    method: "PATCH",
    headers: { "Idempotency-Key": key, "If-Match": etag, "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  return versionedCard(response);
}
