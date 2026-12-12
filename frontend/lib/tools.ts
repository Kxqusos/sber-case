import { ApiError, json, projectPath, request, type Card, type Schema } from "./api";

export type Search = Schema["ToolRequest"];
export type SearchResult = Schema["ToolSearchResult"];
export type Candidate = Schema["ToolMatch"] | Schema["IncompleteTool"] | Schema["ExcludedTool"];

const headers = { "Content-Type": "application/json" };
const cardUrl = (id: string) => projectPath + "/cards/" + encodeURIComponent(id);

export function searchTools(cardId: string, search: Search) {
  return json<SearchResult>(cardUrl(cardId) + "/tool-search", {
    method: "POST",
    headers,
    body: JSON.stringify(search),
  });
}

/** A selection is bound to the exact drawing callout, row, quantity and unit. */
export async function saveTool(
  card: Card, etag: string, search: Search, rowId: string | null, key: string,
) {
  const { catalog_snapshot_id, quantity, evidence_id, unit } = search;
  const selection: Schema["ToolSelection"] | null = rowId && quantity ? {
    catalog_snapshot_id, quantity, unit, evidence_id, row_id: rowId, confirmed: true,
  } : null;
  const result = await request(cardUrl(card.id) + (selection ? "/tool-selection" : ""), {
    method: selection ? "PUT" : "PATCH",
    headers: { ...headers, "Idempotency-Key": key, "If-Match": etag },
    body: JSON.stringify(selection ?? { tool_request: search }),
  });
  if (selection) {
    const job: Schema["CardJobAccepted"] = await result.json();
    if (result.headers.get("Location") !== projectPath + "/jobs/" + encodeURIComponent(job.job_id)) {
      throw new ApiError(502, "Не удалось получить адрес задания.");
    }
  }
}

export function unitLabel(unit: string) {
  return unit === "pcs" ? "шт." : unit === "set" ? "компл." : unit;
}

export function markingParts(value: string) {
  const match = /([МM]\s*\d+(?:[.,]\d+)?(?:\s*[xх×]\s*\d+(?:[.,]\d+)?)?)[\s–—−-]+(\d{1,2}[HНG])/i.exec(value);
  return match ? [match[1], match[2]] : [value, "—"];
}

const reasons: Record<string, string> = {
  different_size: "Другой размер", different_unit: "Другая единица", different_tolerance: "Другой допуск",
  different_pitch: "Другой шаг", ambiguous_marking: "Неоднозначная маркировка",
  tolerance_class: "поле допуска", pitch: "шаг резьбы", whole_quantity: "целый остаток",
};

export function describe(row: Candidate, tolerance: string) {
  if ("missing" in row) {
    const incomplete = row.missing.map((code) => reasons[code] ?? code).join(", ");
    return { badge: "Уточнить " + (incomplete === "поле допуска" ? tolerance : incomplete),
      tone: "review", explanation: "Требуется уточнить " + incomplete };
  }
  if ("reason" in row) {
    return { badge: "Исключено", tone: "", explanation: reasons[row.reason] ?? row.reason };
  }
  const explanation = row.notes?.join(" ") || "Размер и допуск указаны";
  if (row.quantity_check === "not_checked") return { badge: "Без количества", tone: "", explanation };
  if (row.quantity_check === "shortage") return {
    badge: "Не хватает " + row.shortage + " " + unitLabel(row.unit), tone: "failed", explanation,
  };
  if (/бесстружечн/i.test(explanation)) return { badge: "Другой тип", tone: "review", explanation };
  return { badge: "В наличии", tone: "succeeded", explanation };
}
