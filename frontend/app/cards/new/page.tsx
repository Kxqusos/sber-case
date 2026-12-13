"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { createCard, listSnapshots, type CardCreate } from "@/lib/api";
import { useDrawingLayout, type DrawingLayout } from "@/lib/drawing";
import { BatchSize, CardFields, clean, validBatchSize, validDetails, type Details } from "@/components/card-fields";
import { DrawingUpload } from "@/components/drawing-upload";
import { message, useCommandKey, useRequest } from "@/components/requests";
import { BackLink, Failure, Icon, Tile } from "@/components/ui";

function initialVariant(layout?: DrawingLayout) {
  const variants = layout?.variants ?? [];
  if (variants.length === 1) {
    const { execution, figure } = variants[0];
    return { execution, figure };
  }
  if (!variants.length && (layout?.kind === "shaft" || layout?.kind === "housing")) {
    return { execution: "00", figure: "1" };
  }
  return { execution: "", figure: "" };
}

export default function NewCard() {
  const router = useRouter();
  const snapshots = useRequest(listSnapshots);
  const inventory = snapshots.value?.filter((s) => s.kind === "inventory" && s.status === "published" && s.row_count > 0) ?? [];
  const [selected, setSelected] = useState<string>();
  const [name, setName] = useState<string>();
  const [variant, setVariant] = useState<Pick<Details, "execution" | "figure">>();
  const [drawing, setDrawing] = useState("");
  const [batch, setBatch] = useState("");
  const [baseline, setBaseline] = useState({ length: "", material: "" });
  const analysis = useDrawingLayout(drawing);
  const details = {
    name: name ?? analysis.layout?.designation ?? "",
    ...(variant ?? initialVariant(analysis.layout)),
  };
  const [saving, setSaving] = useState<"draft" | "plan">();
  const [error, setError] = useState("");
  const commandKey = useCommandKey();
  const snapshot = selected ?? (inventory.length === 1 ? inventory[0].id : "");
  const ready = !!drawing && validDetails(details, analysis) && validBatchSize(batch) &&
    !!(snapshots.value || snapshots.error) && !saving;

  function changeDrawing(id: string) {
    setDrawing(id);
    setName(undefined);
    setVariant(undefined);
    setBatch("");
    setBaseline({ length: "", material: "" });
    setError("");
  }

  async function create(action: "draft" | "plan") {
    if (!ready) return;
    setSaving(action);
    setError("");
    const data: CardCreate = {
      ...clean(details), drawing_version_id: drawing, catalog_snapshot_id: snapshot || null,
      fields: [
        ...(baseline.length.trim() ? [{ field: "length", raw_value: baseline.length.trim(), unit: "mm" }] : []),
        ...(baseline.material.trim() ? [{ field: "material", raw_value: baseline.material.trim() }] : []),
      ],
      start_analysis: action === "plan", batch_size: batch ? Number(batch) : null,
    };
    try {
      const card = await createCard(data, commandKey(data));
      router.replace(`/cards/${encodeURIComponent(card.id)}`);
    } catch (reason) {
      setError(message(reason));
      setSaving(undefined);
    }
  }

  return (
    <>
      <BackLink />
      <div className="new-card">
        <h1>Новая деталь</h1>
        <p>Загрузите чертёж и выберите исполнение. Для первого анализа сервис прочитает лист 1.</p>
        <div className="creation">
          <form className="panel" onSubmit={(event) => { event.preventDefault(); void create("plan"); }}>
            <fieldset disabled={!!saving} className="card-form">
              <h2>Чертёж детали</h2>
              <DrawingUpload onChange={changeDrawing} />
              {drawing && <>
                <CardFields key={drawing} version={drawing} analysis={analysis} value={details}
                  change={(next) => {
                    if (next.name !== details.name) setName(next.name);
                    if (next.execution !== details.execution || next.figure !== details.figure) {
                      setVariant({ execution: next.execution, figure: next.figure });
                    }
                    setError("");
                  }} />
                <div className="fields">
                  <BatchSize value={batch} change={setBatch} />
                  {snapshots.error ? <div className="snapshot-failure">
                    <Failure error="Склад недоступен. Можно продолжить без него." retry={snapshots.retry} />
                  </div> : (
                    <label>
                      Снимок склада инструмента
                      <select aria-label="Снимок складского перечня" value={snapshot}
                        onChange={(event) => setSelected(event.target.value)} disabled={!inventory.length}>
                        {inventory.map((item) => (
                          <option key={item.id} value={item.id}>Склад № 1 · {item.as_of.split("-").reverse().join(".")}</option>
                        ))}
                        <option value="">{snapshots.value ? "Без снимка склада" : "Загрузка…"}</option>
                      </select>
                    </label>
                  )}
                </div>
                <details className="baseline">
                  <summary>Сравнить с данными заказа</summary>
                  <p>Если в заказе есть свои значения, укажите их для поиска расхождений. Для анализа достаточно PDF.</p>
                  <div className="fields">
                    <label>Длина в заказе, мм
                      <input inputMode="decimal" maxLength={100} value={baseline.length}
                        onChange={(e) => setBaseline({ ...baseline, length: e.target.value })} />
                    </label>
                    <label>Материал в заказе
                      <input maxLength={100} value={baseline.material}
                        onChange={(e) => setBaseline({ ...baseline, material: e.target.value })} />
                    </label>
                  </div>
                </details>
              </>}
              <small>Загружайте только учебные чертежи. Файлы доступны всем участникам проекта.</small>
              {error && <p role="alert">{error}</p>}
              <div className="actions create-actions">
                <button className="link" type="button" disabled={!ready} onClick={() => void create("draft")}>
                  {saving === "draft" ? "Сохраняем…" : "Сохранить черновик"}
                </button>
                <button className="button" type="submit" disabled={!ready}>
                  {saving === "plan" ? "Запускаем анализ…" : "Подготовить маршрут"}
                  <Icon name={ready ? "arrow-right" : "arrow-right-disabled"} />
                </button>
              </div>
            </fieldset>
          </form>
          <aside className="panel guide">
            <h2>Что подготовит сервис</h2>
            <div><Tile icon="scan-search" /><div>
              <h3>Паспорт детали</h3>
              <p>Размеры, материал и требования со ссылками на фрагменты чертежа.</p>
            </div></div>
            <div><Tile /><div>
              <h3>Предварительный маршрут</h3>
              <p>Предложение по операциям для вала или корпуса. Технолог проверяет последовательность.</p>
            </div></div>
            <div><Tile icon="wrench" /><div>
              <h3>Оборудование и инструмент</h3>
              <p>Варианты из ведомости и складские позиции по резьбе. Спорные данные сервис отметит отдельно.</p>
            </div></div>
            <Link href="/sources" className="link"><Icon name="database1" />Открыть источники</Link>
          </aside>
        </div>
      </div>
    </>
  );
}
