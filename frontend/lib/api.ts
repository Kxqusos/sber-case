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

export class ApiError extends Error {
  constructor(public readonly status: number, message: string) {
    super(message);
  }
}

export async function request(path: string, init?: RequestInit): Promise<Response> {
  const timeout = AbortSignal.timeout(60_000);
  const signal = init?.signal ? AbortSignal.any([init.signal, timeout]) : timeout;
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
    throw new ApiError(0, "Нет ответа от сервера. Повторите запрос.");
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

/** The local demo opens its one project. Corporate sign-in is outside this build. */
export async function getSession() {
  let user: User;
  try {
    user = await json<User>(root + "/me");
  } catch (error) {
    if (!(error instanceof ApiError) || error.status !== 401) throw error;
    user = await json<User>(root + "/demo/session", { method: "POST" });
  }
  const projects = await json<Page<Project>>(root + "/projects");
  const project = projects.items[0];
  if (!project) throw new ApiError(403, "Нет доступных проектов.");
  projectPath = root + "/projects/" + encode(project.id);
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
  | { action: "finalize"; body: Schema["FinalizeRouteRequest"] }
  | { action: "reopen"; body: Schema["ReopenRouteRequest"] };

export async function changeRoute(id: string, command: RouteCommand, etag: string, key: string) {
  const response = await request(projectPath + "/cards/" + encode(id) + "/process-plan/" + command.action, {
    method: command.action === "engineering" ? "PUT" : "POST",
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
