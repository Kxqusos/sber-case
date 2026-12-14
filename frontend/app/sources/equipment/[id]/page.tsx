"use client";

import Image from "next/image";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useState } from "react";
import { EvidenceDialog } from "@/components/evidence-dialog";
import { MachineChoice } from "@/components/machine-choice";
import { useRequest } from "@/components/requests";
import { Failure, Icon } from "@/components/ui";
import { contentUrl, json, projectPath, type Schema } from "@/lib/api";
import "@fontsource/ibm-plex-mono/600.css";
import "@/styles/equipment.css";

type Machine = Schema["MachineMatch"];
type Review = Schema["EquipmentReview"];

function groupRows(rows: Machine[]) {
  const groups = new Map<string, Machine[]>();
  for (const row of rows) {
    const key = JSON.stringify([row.table, row.model?.toLowerCase()]);
    const group = groups.get(key) ?? [];
    group.push(row);
    groups.set(key, group);
  }
  return Array.from(groups.values());
}

function millimeters(value: string | null) {
  if (!value) return "Не указано";
  const [whole, fraction] = value.split(".");
  return [whole.replace(/\B(?=(\d{3})+(?!\d))/g, " "), fraction].filter(Boolean).join(",") + " мм";
}

function heading(row: Machine) {
  if (!row.model) return row.machine;
  const brand = row.machine.split(/\s+/).find((token) => /^[A-Z]{2,}$/.test(token));
  return brand && !row.model.includes(brand) ? brand + " " + row.model : row.model;
}

function Original({ row, open }: { row: Machine; open: () => void }) {
  const [failed, setFailed] = useState(false);
  return (
    <button className="equipment-image" onClick={open} aria-label={"Открыть фрагмент, строка " + row.row_number}>
      {failed ? row.spec : <Image unoptimized width={1200} height={140} alt={row.spec}
        src={projectPath + "/evidence/" + encodeURIComponent(row.evidence_id) + "/image"}
        onError={() => setFailed(true)} />}
    </button>
  );
}

function Comparison({ rows, source }: { rows: Machine[]; source: Review["source"] }) {
  const [visible, show] = useState<string>();
  const first = rows[0];
  const pages = Array.from(new Set(rows.map((r) => r.page)));
  const lengths = new Set(rows.map((r) => r.max_length_mm).filter(Boolean));
  const diameters = new Set(rows.map((r) => r.diameter_mm).filter(Boolean));
  const diameter = diameters.size > 1;
  const length = lengths.size > 1;
  const sameDiameter = first.diameter_mm && rows.every((r) => r.diameter_mm === first.diameter_mm);
  const title = length && !diameter ? "Предельные длины различаются" :
    diameter && !length ? "Предельные диаметры различаются" : "Характеристики различаются";
  return (
    <div className="review-grid equipment-comparison">
      <section className="panel equipment-original">
        <div className="review-between">
          <h2>{heading(first)}</h2>
          <span className="badge review">Расхождение</span>
        </div>
        <div className="equipment-scan">
          {rows.map((row) => <Original key={row.evidence_id} row={row} open={() => show(row.evidence_id)} />)}
        </div>
        <a className="equipment-reference" href={contentUrl(source.id)} title="Скачать оригинал PDF">
          {source.filename}　/　{pages.length === 1 ? "Страница " : "Страницы "}{pages.join(", ")}
          {first.table && "　/　Таблица " + first.table}
        </a>
        <div className="equipment-values">
          {rows.map((row) => (
            <button key={row.evidence_id} onClick={() => show(row.evidence_id)}>
              <span>{row.row_number ? "Строка " + row.row_number : "Лист " + row.page}　·　{
                diameter && length ? "Длина и диаметр" : diameter ? "Диаметр обработки" : "Длина обработки"
              }</span>
              {(!diameter || length) && <strong>{millimeters(row.max_length_mm)}</strong>}
              {diameter && <strong>{millimeters(row.diameter_mm)}</strong>}
            </button>
          ))}
        </div>
        <p>{sameDiameter && "Указан одинаковый диаметр обработки Ø" + millimeters(first.diameter_mm) + ". "}
          {rows.length === 2 ? "Обе исходные записи сохранены." : "Все исходные записи сохранены."}</p>
      </section>
      <aside className="panel equipment-action">
        <h2>Выбор для операции</h2>
        <div>
          <Icon name="triangle-alert" />
          <div><strong>{title}</strong>
            <p>Сравните ограничения с размерами детали. Подтвердите выбранную строку по паспорту станка и укажите основание в редакторе.</p>
          </div>
        </div>
        <MachineChoice rows={rows} register={source.id} />
        <small>Выбор действует в одной операции. Оригинал ведомости не изменится.</small>
        <Link href="/sources" className="equipment-back"><Icon name="arrow-left1" />К источникам</Link>
      </aside>
      {visible && <EvidenceDialog id={visible} close={() => show(undefined)} />}
    </div>
  );
}

export default function EquipmentPage() {
  const { id } = useParams<{ id: string }>();
  const load = useCallback(() => json<Review>(projectPath + "/document-versions/" +
    encodeURIComponent(id) + "/equipment-review"), [id]);
  const { value, error, retry } = useRequest(load);
  return (
    <>
      <Link href="/sources" className="back"><Icon name="sources-back" />Все источники</Link>
      <h1 className="equipment-heading">Сверка оборудования</h1>
      {error ? <Failure error={error} retry={retry} /> :
        !value ? <p className="panel notice" role="status">Открываем ведомость…</p> :
          !value.source.ready ? <section className="panel notice">
            <p>Индекс ведомости пока недоступен. Повторите сверку после индексации.</p>
            <button className="link" onClick={retry}>Обновить</button>
          </section> : !value.conflicts.length ? <section className="panel notice">
            <p>В распознанных строках одной таблицы не найдено разных пределов длины или диаметра для одной модели.</p>
            <a className="link" href={contentUrl(value.source.id)}>Скачать ведомость для сверки</a>
          </section> : groupRows(value.conflicts).map((rows) =>
            <Comparison key={rows[0].evidence_id} rows={rows} source={value.source} />)}
    </>
  );
}
