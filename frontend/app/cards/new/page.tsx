"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { createCard, listSnapshots, type CardCreate } from "@/lib/api";
import { CardFields, clean } from "@/components/card-fields";
import { DrawingUpload } from "@/components/drawing-upload";
import { message, useCommandKey, useRequest } from "@/components/requests";
import { BackLink, Failure, Icon, Tile } from "@/components/ui";

// Unverified source values from the teaching exercise in docs/spec/api.md.
const exercise: CardCreate["fields"] = [
  { field: "length", raw_value: "199,6", unit: "mm" },
  { field: "contact_patch", raw_value: null, unit: "%" },
  { field: "material", raw_value: "38Х2МЮА", unit: null },
];

export default function NewCard() {
  const router = useRouter();
  const snapshots = useRequest(listSnapshots);
  const inventory = snapshots.value?.filter((s) => s.kind === "inventory" && s.status === "published") ?? [];
  const [selected, setSelected] = useState<string>();
  const [details, setDetails] = useState({ name: "", execution: "", figure: "" });
  const [drawing, setDrawing] = useState("");
  const [training, setTraining] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const commandKey = useCommandKey();
  const snapshot = selected ?? (inventory.length === 1 ? inventory[0].id : "");
  const inputs = clean(details);
  const canTrain = /^вал 1$/i.test(inputs.name) && inputs.execution === "00" && inputs.figure === "1";
  const ready = !!drawing && Object.values(inputs).every(Boolean) && !saving;

  async function create(event: React.FormEvent) {
    event.preventDefault();
    if (!ready) return;
    setSaving(true);
    setError("");
    const data: CardCreate = {
      ...inputs, drawing_version_id: drawing, catalog_snapshot_id: snapshot || null,
      fields: canTrain && training ? exercise : [],
    };
    try {
      const card = await createCard(data, commandKey(data));
      router.replace(`/cards/${encodeURIComponent(card.id)}`);
    } catch (reason) {
      setError(message(reason));
      setSaving(false);
    }
  }

  return (
    <>
      <BackLink />
      <div className="new-card">
        <h1>Новая проверка</h1>
        <p>Выберите чертёж и укажите, какое исполнение нужно проверить.</p>
        <div className="creation">
          <form className="panel" onSubmit={create}>
            <fieldset disabled={saving} className="card-form">
              <h2>Чертёж детали</h2>
              <DrawingUpload onChange={(id) => { setDrawing(id); if (!id) setTraining(false); }} />
              <CardFields value={details} change={(next) => { setDetails(next); setTraining(false); }} />
              {snapshots.error ? <Failure error={snapshots.error} retry={snapshots.retry} /> : (
                <label>
                  Снимок складского перечня
                  <select aria-label="Снимок складского перечня" value={snapshot} onChange={(event) => setSelected(event.target.value)} disabled={!inventory.length}>
                    {inventory.map((item) => (
                      <option key={item.id} value={item.id}>Склад № 1 · {item.as_of.split("-").reverse().join(".")}</option>
                    ))}
                    <option value="">{snapshots.value ? "Без снимка склада" : "Загрузка…"}</option>
                  </select>
                </label>
              )}
              {canTrain ? (
                <label className="training">
                  <input type="checkbox" aria-label="Открыть учебный черновик" checked={training} onChange={(event) => setTraining(event.target.checked)} />
                  <span>Открыть учебный черновик
                    <small>Заполнить карточку тестовыми значениями для сверки.</small>
                  </span>
                </label>
              ) : (
                <small>Используйте только тестовые чертежи. Для учебного черновика укажите «Вал 1», исполнение 00 и рисунок 1.</small>
              )}
              {error && <p role="alert">{error}</p>}
              <div className="actions">
                <Link href="/" className="cancel">Отмена</Link>
                <button className="button" type="submit" disabled={!ready}>
                  {saving ? "Сохраняем…" : "Создать черновик"}
                  <Icon name={ready ? "arrow-right" : "arrow-right-disabled"} />
                </button>
              </div>
            </fieldset>
          </form>
          <aside className="panel guide">
            <h2>Что будет в карточке</h2>
            <div><Tile icon="scan-search" /><div>
              <h3>Данные чертежа</h3>
              <p>Обозначение детали, исполнение и номер рисунка.</p>
            </div></div>
            <div><Tile icon="wrench" /><div>
              <h3>Инструмент на складе</h3>
              <p>Ссылка на выбранный снимок складского перечня.</p>
            </div></div>
            <div><Tile /><div>
              <h3>Оригинал PDF</h3>
              <p>Предпросмотр первого листа и ссылка на исходный файл.</p>
            </div></div>
            <Link href="/sources" className="link"><Icon name="database1" />Открыть источники</Link>
          </aside>
        </div>
      </div>
    </>
  );
}
