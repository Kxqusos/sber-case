import { useCallback, useState } from "react";
import { json, listSnapshots, projectPath, type CatalogSnapshot, type Page, type Schema } from "@/lib/api";
import { unitLabel } from "@/lib/tools";
import { useRequest } from "./requests";
import { Failure, Icon, Pager, plural } from "./ui";

/** Rows preserve the sheet and physical Excel numbers for source verification. */
export function Inventory() {
  const { value, error, retry } = useRequest(listSnapshots);
  const items = value?.filter((s) => s.kind === "inventory" && s.status === "published") ?? [];
  const [active, setActive] = useState("");
  const snapshot = items.find((s) => s.id === active) ?? items[0];

  return (
    <section className="panel inventory">
      <div className="documents-title">
        <h2>Складской перечень</h2>
        <button className="link" onClick={retry}>Обновить</button>
      </div>
      {error ? <Failure error={error} retry={retry} /> : !value ? <p className="notice" role="status">Загружаем снимки…</p> :
        !snapshot ? <p className="notice">Нет опубликованных снимков склада.</p> : (
          <>
            <div className="inventory-toolbar">
              <select aria-label="Снимок складского перечня" value={snapshot.id} onChange={(e) => setActive(e.target.value)}>
                {items.map((s) => (
                  <option value={s.id} key={s.id}>Склад № 1 · {s.as_of.split("-").reverse().join(".")}</option>
                ))}
              </select>
              <small>В снимке {plural(snapshot.row_count, "строка", "строки", "строк")}</small>
            </div>
            {snapshot.row_count ? <InventoryRows snapshot={snapshot} key={snapshot.id} /> : (
              <p className="notice">Для этого снимка пока нет данных об остатках.</p>
            )}
          </>
        )}
    </section>
  );
}

function InventoryRows({ snapshot }: { snapshot: CatalogSnapshot }) {
  const [cursors, setCursors] = useState<string[]>([]);
  const [q, setQ] = useState("");
  const [row, setRow] = useState("");
  const cursor = cursors.at(-1);
  const load = useCallback(() => {
    const params = new URLSearchParams({ limit: "25" });
    if (q.trim()) params.set("q", q.trim());
    if (row && Number(row) > 0) params.set("row_number", row);
    if (cursor) params.set("cursor", cursor);
    return json<Page<Schema["CatalogRow"]>>(
      `${projectPath}/catalog-snapshots/${encodeURIComponent(snapshot.id)}/rows?${params}`,
    );
  }, [cursor, q, row, snapshot.id]);
  const { value, error, retry } = useRequest(load, row || q ? 220 : 0);

  function reset() {
    setCursors([]);
    setQ("");
    setRow("");
  }

  return (
    <>
      <div className="inventory-toolbar">
        <label className="search"><Icon name="search" />
          <input type="search" aria-label="Наименование инструмента" placeholder="Найти по наименованию" maxLength={300}
            value={q} onChange={(e) => { setQ(e.target.value); setCursors([]); }} />
        </label>
        <input aria-label="Номер строки Excel" placeholder="Номер строки" inputMode="numeric" maxLength={9}
          value={row} onChange={(e) => { setRow(e.target.value.replace(/\D/g, "")); setCursors([]); }} />
        {(q || row) && <button className="link" onClick={reset}>Сбросить</button>}
      </div>
      {row && !Number(row) ? <p className="notice">Нумерация строк начинается с единицы.</p> :
        error ? <Failure error={error} retry={retry} /> : !value ? <p className="notice" role="status">Ищем позиции…</p> :
        !value.items.length ? <p className="notice">Позиции не найдены.<button className="link" onClick={reset}>Сбросить фильтры</button></p> : (
          <>
            <table>
              <thead><tr><th>Источник</th><th>Наименование</th><th>Остаток</th></tr></thead>
              <tbody>
                {value.items.map((item) => (
                  <tr key={item.id}>
                    <td>{item.sheet} · {item.row_number}</td>
                    <td>{item.raw_name}</td>
                    <td>{item.available == null ? "—" : item.available.replace(".", ",")} {unitLabel(item.unit ?? "")}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <Pager cursors={cursors} change={setCursors} next={value.next_cursor}>На странице · {value.items.length}</Pager>
          </>
        )}
    </>
  );
}
