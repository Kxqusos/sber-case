import Image from "next/image";
import { useEffect, useRef, useState, type KeyboardEvent, type PointerEvent } from "react";
import { contentUrl } from "@/lib/api";
import { getSheet, type PdfAddress } from "@/lib/review";
import { message } from "./requests";
import { EvidenceDialog } from "./evidence-dialog";
import { Failure, Icon } from "./ui";

type Box = PdfAddress["bbox"];
type Point = [number, number];
type Gesture = { id: number; start: Point; left: number; top: number };
type Sheet = { url: string; count: number; name: string };
type ViewerProps = {
  version: string;
  page: number;
  goTo: (page: number) => void;
  highlight?: PdfAddress;
  sourceId?: string;
  caption: string;
  verified: boolean;
  initialZoom?: number;
  onSelect?: (region?: PdfAddress) => void;
  selection?: PdfAddress;
};

const clamp = (n: number) => Math.min(1, Math.max(0, n));
function relative(e: PointerEvent<HTMLDivElement>): Point {
  const box = e.currentTarget.getBoundingClientRect();
  return [clamp((e.clientX - box.left) / box.width), clamp((e.clientY - box.top) / box.height)];
}

function rectangle([x, y]: Point, [x2, y2]: Point): Box {
  return [Math.min(x, x2), Math.min(y, y2), Math.abs(x - x2), Math.abs(y - y2)];
}

function Highlight({ box: [x, y, w, h] }: { box: Box }) {
  return <span className="drawing-highlight" aria-hidden="true" style={{
    left: x * 100 + "%", top: y * 100 + "%", width: w * 100 + "%", height: h * 100 + "%",
  }} />;
}

/** Only the visible sheet has a live blob URL. Bookmarks always use relative paper coordinates. */
export function DrawingViewer(props: ViewerProps) {
  const { version, page, goTo, caption, verified, highlight, selection, onSelect } = props;
  const [revision, retry] = useState(0);
  const [state, setState] = useState<{ page: number; revision: number; sheet?: Sheet; error?: string }>();
  const [zoom, setZoom] = useState(props.initialZoom ?? 100);
  const [selecting, setSelecting] = useState(false);
  const [rubberband, setRubberband] = useState<Box>();
  const [fragment, setFragment] = useState<string>();
  const gesture = useRef<Gesture | null>(null);
  const panel = useRef<HTMLElement>(null);
  const viewport = useRef<HTMLDivElement>(null);
  const paper = useRef<HTMLDivElement>(null);
  const result = state?.page === page && state.revision === revision ? state : undefined;
  const sheet = result?.sheet;
  const mark = selection ?? highlight;
  const target = mark?.page === page ? mark.bbox : undefined;

  useEffect(() => {
    const controller = new AbortController();
    let url: string | undefined;
    getSheet(version, page, controller.signal).then(({ blob, count, name }) => {
      if (!controller.signal.aborted) {
        url = URL.createObjectURL(blob);
        setState({ page, revision, sheet: { url, count, name } });
      }
    }).catch((e) => {
      if (!controller.signal.aborted) setState({ page, revision, error: message(e) });
    });
    return () => {
      controller.abort();
      if (url) URL.revokeObjectURL(url);
    };
  }, [page, version, revision]);

  function center(box?: Box) {
    const pane = viewport.current;
    const image = paper.current;
    if (!pane || !image) return;
    if (!box) return pane.scrollTo(0, 0);
    const [x, y, w, h] = box;
    pane.scrollTo(
      (x + w / 2) * image.offsetWidth + 16 - pane.clientWidth / 2,
      (y + h / 2) * image.offsetHeight + 16 - pane.clientHeight / 2,
    );
  }

  useEffect(() => {
    center(target);
  }, [target, zoom]);

  useEffect(() => {
    if (!target || !viewport.current) return;
    const observer = new ResizeObserver(() => center(target));
    observer.observe(viewport.current);
    return () => observer.disconnect();
  }, [target]);

  function begin(e: PointerEvent<HTMLDivElement>) {
    if (e.button !== 0 || !e.isPrimary || !viewport.current) return;
    e.currentTarget.setPointerCapture(e.pointerId);
    gesture.current = {
      id: e.pointerId, start: selecting ? relative(e) : [e.clientX, e.clientY],
      left: viewport.current.scrollLeft, top: viewport.current.scrollTop,
    };
  }

  function move(e: PointerEvent<HTMLDivElement>) {
    const drag = gesture.current;
    if (!drag || drag.id !== e.pointerId) return;
    if (selecting) setRubberband(rectangle(drag.start, relative(e)));
    else viewport.current?.scrollTo(drag.left + drag.start[0] - e.clientX, drag.top + drag.start[1] - e.clientY);
  }

  function finish(e: PointerEvent<HTMLDivElement>) {
    const drag = gesture.current;
    if (!drag || drag.id !== e.pointerId) return;
    gesture.current = null;
    setRubberband(undefined);
    if (!selecting && target && props.sourceId && !selection && e.type === "pointerup") {
      const [x, y] = relative(e);
      if (Math.hypot(e.clientX - drag.start[0], e.clientY - drag.start[1]) < 4 &&
          x >= target[0] && x <= target[0] + target[2] && y >= target[1] && y <= target[1] + target[3]) {
        setFragment(props.sourceId);
      }
    } else if (selecting && e.type === "pointerup") {
      const bbox = rectangle(drag.start, relative(e));
      if (bbox[2] >= .002 && bbox[3] >= .002) {
        onSelect?.({ type: "pdf", page, bbox });
        setSelecting(false);
      }
    }
  }

  function toggleSelection() {
    setSelecting(!selecting);
    setRubberband(selecting ? undefined : target ?? [.4, .4, .2, .2]);
    // Keep focus on the scroll container while the engineer positions a region.
    if (!selecting) viewport.current?.focus({ preventScroll: true });
  }

  function key(e: KeyboardEvent) {
    if (!selecting) return;
    const [x, y, w, h] = rubberband ?? target ?? [.4, .4, .2, .2];
    if (e.key === "Escape") toggleSelection();
    else if (e.key === "Enter") {
      onSelect?.({ type: "pdf", page, bbox: [x, y, w, h] });
      toggleSelection();
    } else if (e.key.startsWith("Arrow")) {
      const dx = (Number(e.key === "ArrowRight") - Number(e.key === "ArrowLeft")) * .01;
      const dy = (Number(e.key === "ArrowDown") - Number(e.key === "ArrowUp")) * .01;
      const next: Box = e.shiftKey
        ? [x, y, Math.min(1 - x, Math.max(.01, w + dx)), Math.min(1 - y, Math.max(.01, h + dy))]
        : [Math.min(1 - w, clamp(x + dx)), Math.min(1 - h, clamp(y + dy)), w, h];
      setRubberband(next);
      center(next);
    } else return;
    e.preventDefault();
  }

  const zoomToMark = () => {
    if (!target) return;
    setZoom(Math.min(600, Math.max(100, Math.round(70 / Math.max(target[2], target[3])))));
    center(target);
  };

  function nextPage(n: number) {
    setZoom(100);
    setSelecting(false);
    setRubberband(undefined);
    goTo(n);
  }

  return (
    <section className="panel drawing" ref={panel} aria-label="Просмотр чертежа">
      <div className="drawing-toolbar">
        <a href={contentUrl(version)} title="Скачать оригинал PDF" className="drawing-file">
          <Icon name="file-text1" /><span>{sheet?.name ?? "Чертёж детали"}</span><span className="badge">PDF</span>
        </a>
        <div className="drawing-buttons">
          {onSelect && <button className="region-toggle" aria-pressed={selecting} onClick={toggleSelection}
            disabled={!sheet} title="Выделить область на чертеже">
            <Icon name="crosshair1" />{selecting ? "Отмена" : "Выделить"}
          </button>}
          <button aria-label="Уменьшить" onClick={() => setZoom(Math.max(50, zoom - 25))} disabled={zoom <= 50}><Icon name="minus" /></button>
          <span>{zoom}%</span>
          <button aria-label="Увеличить" onClick={() => setZoom(Math.min(600, zoom + 25))} disabled={zoom >= 600}><Icon name="review-plus" /></button>
          <button aria-label="По ширине" title="По ширине" onClick={() => { setZoom(100); center(); }}><Icon name="scan" /></button>
          <button aria-label="Во весь экран" title="Во весь экран" onClick={() => {
            if (document.fullscreenElement) void document.exitFullscreen();
            else void panel.current?.requestFullscreen?.();
          }}><Icon name="maximize2" /></button>
        </div>
      </div>
      <div ref={viewport} className="drawing-viewport" tabIndex={0} role="group"
        aria-label="Чертёж" onKeyDown={key}>
        {result?.error ? <Failure error={result.error} retry={() => retry((n) => n + 1)} /> : sheet ? (
          <div className={`drawing-paper${selecting ? " selecting" : ""}`} ref={paper}
            style={{ width: zoom + "%" }}
            onPointerDown={begin} onPointerMove={move} onPointerUp={finish} onPointerCancel={finish}>
            <Image unoptimized draggable={false} src={sheet.url} width={1200} height={850}
              onLoad={() => center(target)} alt={`Чертёж, лист ${page}`} />
            {(rubberband || target) && <div className={verified && !selection ? "verified" : ""}>
              <Highlight box={(rubberband ?? target)!} />
            </div>}
          </div>
        ) : <p className="notice" role="status">Загружаем лист…</p>}
      </div>
      <footer className="drawing-caption">
        {selecting ? <small role="status">Обведите область или двигайте её стрелками. Shift меняет размер, Enter сохраняет.</small>
          : selection ? <button className="link" onClick={() => onSelect?.()}>Убрать выделение <Icon name="x" /></button>
          : target ? <button className="drawing-focus" title="Приблизить фрагмент" onClick={zoomToMark}>
            <Icon name={verified ? "review-crosshair" : "crosshair"} />{caption}
          </button> : <small>Рисунок можно перемещать мышью</small>}
        {!selecting && !selection && target && props.sourceId && (
          <button className="link" onClick={() => setFragment(props.sourceId)}>Увеличить фрагмент</button>
        )}
        {sheet && <span className="drawing-pages">
          {sheet.count > 1 && <button disabled={page === 1} aria-label="Предыдущий лист" onClick={() => nextPage(page - 1)}><Icon name="chevron-left" /></button>}
          Лист {page} из {sheet.count}
          {sheet.count > 1 && <button disabled={page === sheet.count} aria-label="Следующий лист" onClick={() => nextPage(page + 1)}><Icon name="chevron-right1" /></button>}
        </span>}
      </footer>
      {fragment && <EvidenceDialog id={fragment} close={() => setFragment(undefined)} />}
    </section>
  );
}
