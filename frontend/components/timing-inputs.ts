import type { Schema } from "@/lib/api";

type Rule = Schema["TimeRule"];
type Category = Schema["TimeCategory"];
type Standard = Schema["TimeStandard"];
type Suggestion = Schema["TimingSuggestions"]["suggestions"][number];
export type Row = Rule & { quantity: string; standard?: string; version?: number; example?: boolean; suggested?: boolean; page?: number | null };

export const names: Record<Category, string> = {
  basic: "Основное", auxiliary: "Вспомогательное", service: "Обслуживание", rest: "Отдых",
  service_rest: "Обслуживание и отдых", setup: "Подготовка", finish: "Завершение", setup_total: "Подготовка и завершение",
};
export const service: Category[] = ["service_rest", "service", "rest"];
export const setup: Category[] = ["setup_total", "setup", "finish"];
const decimal = (n: string) => n.trim().replace(",", ".");

export function empty(category: Category): Row {
  return { category, label: names[category], source: "", value: "", unit: "min", quantity: "1" };
}

export function fromStandard(s: Standard): Row {
  return { ...s.rule, quantity: "1", standard: s.id, version: s.version, page: s.page };
}

export function present(row: Row) {
  return !!(row.example || row.standard || row.value.trim() || row.source.trim() || row.label !== names[row.category] || row.quantity !== "1");
}

export function issue(row: Row) {
  if (row.example) return "Замените условную норму или снимите её с операции.";
  const value = decimal(row.value);
  if (!row.label.trim()) return "Укажите название действия.";
  if (!/^(?:0|[1-9]\d{0,5})(?:\.\d{1,6})?$/.test(value)) return "Введите время или процент с точностью до 6 знаков.";
  if (row.category === "basic" && Number(value) === 0) return "Основное время должно быть больше нуля.";
  if (row.unit === "percent" && Number(value) > 100) return "Процент не должен превышать 100.";
  if (row.source.trim().length < 3) return "Укажите источник, в том числе для нулевого значения.";
  if (!/^[1-9]\d{0,4}$/.test(row.quantity) || Number(row.quantity) > 10000) return "Количество от 1 до 10 000.";
  return "";
}

/** A choice of units or even a partially typed source is an intentional manual entry. */
export function occupied(rows: Row[]) {
  return [...new Set(rows.filter((r) => !r.example && (present(r) || r.unit !== "min")).map((r) => r.category))];
}

/** Apply only to empty categories. Never allocate a combined entry to two purposes. */
export function proposeRows(rows: Row[], suggestions: Suggestion[], kind: Schema["OperationKind"]) {
  const draft = [...rows];
  const offers: Suggestion[] = [];
  let warning = "";
  for (const offer of suggestions) {
    const { standard } = offer;
    const { category } = standard.rule;
    if (standard.example || standard.id.startsWith("demo-") || (standard.kind && standard.kind !== kind)) continue;
    const previous = draft.find((r) => r.page && r.standard);
    if (standard.page && previous && previous.standard?.split("-").at(-1) !== standard.id.split("-").at(-1)) {
      warning = "Сверьте диапазон станка. Он отличается от уже выбранного норматива.";
      continue;
    }
    const taken = occupied(draft);
    if (taken.includes(category)) continue;
    const family = service.includes(category) ? service : setup.includes(category) ? setup : [];
    const next = { ...fromStandard(standard), suggested: true };
    const exact = draft.findIndex((r) => r.category === category);
    if (exact >= 0) {
      draft[exact] = next;
    } else {
      const first = draft.findIndex((r) => family.includes(r.category));
      if (first < 0 || taken.some((key) => family.includes(key))) continue;
      const replacement = category === family[0] ? [next] :
        family.slice(1).map((key) => key === category ? next : empty(key));
      const keep = draft.filter((r) => !family.includes(r.category));
      if (keep.length + replacement.length > 24) {
        warning = "Чтобы разделить нормативы, удалите лишнюю строку. В операции допускается до 24 строк.";
        continue;
      }
      keep.splice(first, 0, ...replacement);
      draft.splice(0, draft.length, ...keep);
    }
    offers.push(offer);
  }
  return { draft, offers, warning };
}
