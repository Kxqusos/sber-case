import { useCallback } from "react";
import { json, projectPath, type Schema } from "./api";
import { useRequest } from "@/components/requests";

export type DrawingLayout = Schema["DrawingLayout"];
export type Variant = DrawingLayout["variants"][number];

/** Only trust the layout of the current immutable drawing version. */
export function useDrawingLayout(version: string, page = 1) {
  const load = useCallback(async () => {
    if (!version) return;
    return json<DrawingLayout>(projectPath + "/document-versions/" + encodeURIComponent(version) + "/layout?page=" + page);
  }, [version, page]);
  const { value, error, retry } = useRequest(load);
  return { layout: value, loading: !!version && !value && !error, error, retry };
}
