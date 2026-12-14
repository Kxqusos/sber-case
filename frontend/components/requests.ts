import { useEffect, useRef, useState } from "react";
import { ApiError, sessionResumed } from "@/lib/api";

export function message(error: unknown) {
  return error instanceof ApiError ? error.message : "Нет связи с сервером. Проверьте подключение.";
}

type Result<T> = { value?: T; error?: string };

/** Pass a stable loader. Discard responses after a filter change or unmount. */
export function useRequest<T>(load: (signal: AbortSignal) => Promise<T>, delay = 0) {
  const [revision, retry] = useState(0);
  const [response, setResponse] = useState<Result<T> & { load: typeof load; revision: number }>();
  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    const timer = setTimeout(async () => {
      try {
        const value = await load(controller.signal);
        if (active) setResponse({ value, load, revision });
      } catch (error) {
        if (!active) return;
        // Only reload queries. Save commands need another explicit user action.
        if (error instanceof ApiError && error.status === 401) {
          window.addEventListener(sessionResumed, () => retry((n) => n + 1), {
            once: true, signal: controller.signal,
          });
        }
        setResponse({ error: message(error), load, revision });
      }
    }, delay);
    return () => { active = false; controller.abort(); clearTimeout(timer); };
  }, [load, revision, delay]);
  const result: Result<T> = response?.load === load && response.revision === revision ? response : {};
  return { ...result, retry: () => retry((n) => n + 1) };
}

/** A retry after a lost response must not create another resource. */
export function useCommandKey() {
  const last = useRef<{ payload: string; key: string } | null>(null);
  return (data: unknown) => {
    const payload = JSON.stringify(data);
    if (last.current?.payload !== payload) last.current = { payload, key: crypto.randomUUID() };
    return last.current.key;
  };
}
