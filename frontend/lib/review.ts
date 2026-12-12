import { ApiError, json, projectPath, request, type Card, type Job, type Page, type Schema } from "./api";

export type CardField = Schema["CardField"];
export type Decision = Schema["Decision"];
export type Evidence = Schema["Evidence"];
export type Finding = Schema["Finding"];
export type HistoryEvent = Schema["HistoryEvent"];
export type PdfAddress = Schema["PdfAddress"];
export type Version = { card: Card; etag: string };

const encode = encodeURIComponent;
const cardUrl = (id: string) => `${projectPath}/cards/${encode(id)}`;
const drawingUrl = (version: string) => `${projectPath}/document-versions/${encode(version)}`;

export function getEvidence(id: string) {
  return json<Evidence>(`${projectPath}/evidence/${encode(id)}`);
}

export function createEvidence(card: Card, address: PdfAddress, key: string) {
  const data: Schema["EvidenceCreate"] = { address, execution: card.execution, figure: card.figure };
  return json<Evidence>(drawingUrl(card.drawing_version_id) + "/evidence", {
    method: "POST",
    headers: { "Idempotency-Key": key, "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
}

export async function getSheet(version: string, page: number, signal: AbortSignal) {
  const result = await request(drawingUrl(version) + "/pages/" + page, { signal });
  return {
    blob: await result.blob(),
    name: decodeURIComponent(result.headers.get("X-Filename") || "Чертёж детали"),
    count: Number(result.headers.get("X-Page-Count")) || page,
  };
}

export function getHistory(id: string, cursor?: string) {
  const suffix = cursor ? "?cursor=" + encode(cursor) : "";
  return json<Page<HistoryEvent>>(cardUrl(id) + "/history" + suffix);
}

export function getVersion(id: string, version: number) {
  return json<Card>(cardUrl(id) + "/versions/" + version);
}

export function getReviewJob(id: string, signal?: AbortSignal) {
  return json<Job>(`${projectPath}/jobs/${encode(id)}`, { signal });
}

export type ReviewCommand =
  | { path: "extractions"; body: Schema["ExtractionRequest"] }
  | { path: "decisions"; body: Schema["DecisionBatch"] }
  | { path: "manual-review"; body?: never };

/** Read the updated card after every command, including an accepted asynchronous job. */
export async function submitReview({ card, etag }: Version, command: ReviewCommand, key: string) {
  const response = await request(cardUrl(card.id) + "/" + command.path, {
    method: "POST",
    headers: {
      "Idempotency-Key": key,
      "If-Match": etag,
      ...(command.body && { "Content-Type": "application/json" }),
    },
    body: JSON.stringify(command.body),
  });
  if (response.status === 202) {
    const job: Schema["CardJobAccepted"] = await response.json();
    if (response.headers.get("Location") !== `${projectPath}/jobs/${encode(job.job_id)}`) {
      throw new ApiError(502, "Не удалось получить адрес задания.");
    }
  }
}

const names: Record<string, string> = {
  length: "Габаритная длина", contact_patch: "Контроль прилегания сфер", thread: "Резьбовые отверстия",
  material: "Материал", mass: "Масса", shaft_end: "Конец вала",
};
const units: Record<string, string> = { length: "mm", contact_patch: "%", mass: "kg" };
const labels: Record<string, string> = { mm: "мм", kg: "кг" };

export function fieldName(field: string) {
  return names[field] ?? field;
}

export function unitOf(field: CardField) {
  return units[field.field] ?? field.proposed?.unit ?? field.unit ?? null;
}

export function unitName(unit: string | null) {
  return unit ? labels[unit] ?? unit : "";
}

export function formatValue(value?: string | null, unit?: string | null) {
  if (!value) return "Не указано";
  const localized = /^-?\d+(\.\d+)?$/.test(value) ? value.replace(".", ",").replace("-", "−") : value;
  return unit ? localized + " " + unitName(unit) : localized;
}
