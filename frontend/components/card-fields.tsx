import { useState } from "react";
import type { Card } from "@/lib/api";

export type Details = Pick<Card, "name" | "execution" | "figure">;

export function clean(details: Details): Details {
  return { name: details.name.trim(), execution: details.execution.trim(), figure: details.figure.trim() };
}

const variants = [
  { execution: "00", figure: "1" },
  { execution: "01", figure: "2" },
];

export function CardFields({ value, change }: { value: Details; change: (next: Details) => void }) {
  const match = variants.find((v) => v.execution === value.execution && v.figure === value.figure);
  const [manual, setManual] = useState(!match && !!(value.execution || value.figure));

  function select(key: string) {
    setManual(key === "manual");
    const selected = variants.find((option) => option.execution === key);
    change({ ...value, execution: selected?.execution ?? "", figure: selected?.figure ?? "" });
  }

  return (
    <div className="fields">
      <label>
        Обозначение детали
        <input required maxLength={300} value={value.name} placeholder="Например, Вал 1"
          onChange={(event) => change({ ...value, name: event.target.value })} />
      </label>
      <label>
        Исполнение
        <select aria-label="Исполнение" required value={manual ? "manual" : match?.execution ?? ""} onChange={(event) => select(event.target.value)}>
          <option value="">Выберите исполнение</option>
          {variants.map(({ execution, figure }) => (
            <option key={execution} value={execution}>{execution} &nbsp;·&nbsp; Рис. {figure}</option>
          ))}
          <option value="manual">Указать вручную</option>
        </select>
      </label>
      {manual && (
        <>
          <label>
            Код исполнения
            <input required maxLength={300} value={value.execution} placeholder="Например, 02"
              onChange={(event) => change({ ...value, execution: event.target.value })} />
          </label>
          <label>
            Рисунок
            <input required maxLength={300} value={value.figure} placeholder="Например, 2"
              onChange={(event) => change({ ...value, figure: event.target.value })} />
          </label>
        </>
      )}
    </div>
  );
}
