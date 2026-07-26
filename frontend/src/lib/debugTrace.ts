export interface DebugLayerState {
  id: string;
  kind: string;
  visible: boolean;
  display_mode: string;
  generator_id?: string;
  pfm_id?: string;
  bridge?: string;
}

export interface DebugState {
  step: string;
  status: string;
  processing: boolean;
  plotting: boolean;
  exporting: boolean;
  project_id: string | null;
  image_loaded: boolean;
  selected_layer_id: string | null;
  layers: DebugLayerState[];
  region_selecting: boolean;
  field_painting: boolean;
}

interface DebugConfig {
  enabled: boolean;
  session_id: string | null;
  file: string | null;
}

type TraceEvent = Record<string, unknown> & {
  kind: string;
  client_ts: string;
};

const FLUSH_MS = 400;
const STATE_POLL_MS = 250;
const MAX_QUEUE = 500;
const NAVIGATION_KEYS = new Set([
  "Backspace",
  "Delete",
  "Enter",
  "Escape",
  "Tab",
  "ArrowDown",
  "ArrowLeft",
  "ArrowRight",
  "ArrowUp",
  "Home",
  "End",
  "PageDown",
  "PageUp",
]);

function now() {
  return new Date().toISOString();
}

function cleanLabel(value: string | null | undefined) {
  return (value ?? "").replace(/\s+/g, " ").trim().slice(0, 120);
}

/** Reduce free-form status copy to a content-free debugging phase. */
export function debugStatus(status: string) {
  const value = cleanLabel(status);
  if (!value) return "";
  if (/^idle$/i.test(value)) return "Idle";
  if (/^ready$/i.test(value)) return "Ready";
  if (/^loading\b/i.test(value)) return "Loading";
  if (/generat/i.test(value)) return "Generating";
  if (/process/i.test(value)) return "Processing";
  if (/export/i.test(value)) return "Exporting";
  if (/plot/i.test(value)) return "Plotting";
  if (/error|fail/i.test(value)) return "Error";
  if (/cavalry/i.test(value)) return "Cavalry";
  return "Active";
}

function meaningfulTarget(target: EventTarget | null): Element | null {
  if (!(target instanceof Element)) return null;
  return (
    target.closest(
      "button,input,select,textarea,a,[role],[aria-label],[title],canvas,.art,.page,.viewport",
    ) ?? target
  );
}

function targetDescriptor(target: EventTarget | null) {
  const element = meaningfulTarget(target);
  if (!element) return null;
  const html = element as HTMLElement;
  const labelledBy = html.getAttribute("aria-labelledby");
  const externalLabel = labelledBy
    ? cleanLabel(
        labelledBy
          .split(/\s+/)
          .map((id) => document.getElementById(id)?.textContent ?? "")
          .join(" "),
      )
    : "";
  let ownLabel =
    html.getAttribute("aria-label") ||
    html.getAttribute("title") ||
    externalLabel ||
    (html instanceof HTMLButtonElement || html instanceof HTMLAnchorElement
      ? html.textContent
      : "");
  if (element.closest(".layer")) {
    if (element.matches(".pick")) {
      ownLabel = "Select layer";
    } else if (
      element instanceof HTMLInputElement &&
      element.type === "checkbox"
    ) {
      ownLabel = "Toggle layer visibility";
    } else if (element.matches("input.name")) {
      ownLabel = "Rename layer";
    } else if (element instanceof HTMLButtonElement) {
      ownLabel = html.getAttribute("title") || "Layer action";
    } else if (element.matches("label.occlusion")) {
      ownLabel = "Layer occlusion";
    }
  }
  if (element.matches(".art")) ownLabel = "Canvas layer";
  return {
    tag: element.tagName.toLowerCase(),
    id: html.id || undefined,
    role: html.getAttribute("role") || undefined,
    label: cleanLabel(ownLabel) || undefined,
    classes: Array.from(element.classList).slice(0, 4),
  };
}

function changeDescriptor(target: EventTarget | null) {
  if (target instanceof HTMLInputElement) {
    if (target.type === "file") {
      return {
        kind: "file",
        files: Array.from(target.files ?? []).map((file) => ({
          media_type: file.type || "unknown",
          bytes: file.size,
          suffix: file.name.includes(".")
            ? `.${file.name.split(".").at(-1)?.toLowerCase()}`
            : "",
        })),
      };
    }
    if (target.type === "checkbox" || target.type === "radio") {
      return { kind: target.type, checked: target.checked };
    }
    if (target.type === "number" || target.type === "range") {
      return {
        kind: target.type,
        numeric: Number.isFinite(target.valueAsNumber)
          ? target.valueAsNumber
          : null,
      };
    }
    if (target.type === "color") {
      return { kind: "color", selection: target.value };
    }
    return {
      kind: target.type || "text",
      text_input: true,
      length: target.value.length,
    };
  }
  if (target instanceof HTMLTextAreaElement) {
    return { kind: "textarea", text_input: true, length: target.value.length };
  }
  if (target instanceof HTMLSelectElement) {
    return {
      kind: "select",
      selection: Array.from(target.selectedOptions)
        .map((option) => option.value)
        .slice(0, 20),
    };
  }
  return { kind: "unknown" };
}

function safeError(error: unknown) {
  const name = error instanceof Error ? error.name : typeof error;
  const raw = error instanceof Error ? error.message : String(error ?? "");
  return {
    name,
    message: raw
      .replace(/data:[^\s]+/gi, "[data-url]")
      .replace(/blob:[^\s]+/gi, "[blob-url]")
      .replace(/\s+/g, " ")
      .slice(0, 500),
  };
}

function apiRequest(input: RequestInfo | URL, init?: RequestInit) {
  const request = input instanceof Request ? input : null;
  const rawUrl =
    input instanceof Request
      ? input.url
      : input instanceof URL
        ? input.toString()
        : input;
  const url = new URL(rawUrl, window.location.href);
  return {
    url,
    method: (init?.method || request?.method || "GET").toUpperCase(),
  };
}

/**
 * Enable an LLM-readable browser trace when the server launcher opted in.
 *
 * No request/response bodies, SVG/image bytes, file names, or text-control
 * values are collected. The returned function removes listeners and restores
 * the original fetch implementation.
 */
export async function startDebugTrace(
  snapshot: () => DebugState,
): Promise<() => void> {
  const originalFetch = window.fetch;
  const nativeFetch = originalFetch.bind(window);
  let config: DebugConfig;
  try {
    const response = await nativeFetch("/api/debug/config", {
      headers: { Accept: "application/json" },
      cache: "no-store",
    });
    if (!response.ok) return () => {};
    config = (await response.json()) as DebugConfig;
  } catch {
    return () => {};
  }
  if (!config.enabled) return () => {};

  let stopped = false;
  let flushing = false;
  let queue: TraceEvent[] = [];
  let stateSignature = "";
  let wheelAt = 0;
  let pointerStart:
    | {
        target: ReturnType<typeof targetDescriptor>;
        x: number;
        y: number;
        pointer_type: string;
      }
    | undefined;

  const enqueue = (event: Record<string, unknown> & { kind: string }) => {
    if (stopped) return;
    queue.push({ ...event, client_ts: now() });
    if (queue.length > MAX_QUEUE) queue = queue.slice(-MAX_QUEUE);
  };

  const flush = async () => {
    if (flushing || queue.length === 0) return;
    flushing = true;
    const events = queue.splice(0, 50);
    try {
      const response = await nativeFetch("/api/debug/actions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ events }),
        keepalive: true,
      });
      if (!response.ok) queue = [...events, ...queue].slice(0, MAX_QUEUE);
    } catch {
      queue = [...events, ...queue].slice(0, MAX_QUEUE);
    } finally {
      flushing = false;
    }
  };

  const tracedFetch: typeof window.fetch = async (input, init) => {
    const { url, method } = apiRequest(input, init);
    if (
      url.origin !== window.location.origin ||
      !url.pathname.startsWith("/api/") ||
      url.pathname === "/api/debug/actions"
    ) {
      return nativeFetch(input, init);
    }
    const started = performance.now();
    enqueue({ kind: "api.request", method, path: url.pathname });
    try {
      const response = await nativeFetch(input, init);
      enqueue({
        kind: "api.response",
        method,
        path: url.pathname,
        status: response.status,
        ok: response.ok,
        duration_ms: Math.round((performance.now() - started) * 10) / 10,
        request_id: response.headers.get("X-Request-Id") || undefined,
      });
      return response;
    } catch (error) {
      enqueue({
        kind: "api.error",
        method,
        path: url.pathname,
        duration_ms: Math.round((performance.now() - started) * 10) / 10,
        error: safeError(error),
      });
      throw error;
    }
  };
  window.fetch = tracedFetch;

  const onClick = (event: MouseEvent) => {
    enqueue({
      kind: "ui.click",
      target: targetDescriptor(event.target),
      button: event.button,
    });
  };
  const onChange = (event: Event) => {
    enqueue({
      kind: "ui.change",
      target: targetDescriptor(event.target),
      change: changeDescriptor(event.target),
    });
  };
  const onKeydown = (event: KeyboardEvent) => {
    if (
      !event.metaKey &&
      !event.ctrlKey &&
      !event.altKey &&
      !NAVIGATION_KEYS.has(event.key)
    ) {
      return;
    }
    enqueue({
      kind: "ui.key",
      target: targetDescriptor(event.target),
      key: event.key.length === 1 ? "character" : event.key,
      alt: event.altKey,
      ctrl: event.ctrlKey,
      meta: event.metaKey,
      shift: event.shiftKey,
    });
  };
  const onPointerDown = (event: PointerEvent) => {
    const element = meaningfulTarget(event.target);
    if (!element?.closest("canvas,.art,.page,.viewport")) return;
    pointerStart = {
      target: targetDescriptor(event.target),
      x: Math.round(event.clientX),
      y: Math.round(event.clientY),
      pointer_type: event.pointerType,
    };
  };
  const onPointerUp = (event: PointerEvent) => {
    if (!pointerStart) return;
    enqueue({
      kind: "ui.pointer",
      target: pointerStart.target,
      pointer_type: pointerStart.pointer_type,
      from: { x: pointerStart.x, y: pointerStart.y },
      to: { x: Math.round(event.clientX), y: Math.round(event.clientY) },
    });
    pointerStart = undefined;
  };
  const onWheel = (event: WheelEvent) => {
    const element = meaningfulTarget(event.target);
    const at = Date.now();
    if (!element?.closest(".page,.viewport") || at - wheelAt < 250) return;
    wheelAt = at;
    enqueue({
      kind: "ui.wheel",
      target: targetDescriptor(event.target),
      delta_x: Math.round(event.deltaX),
      delta_y: Math.round(event.deltaY),
      ctrl: event.ctrlKey,
      meta: event.metaKey,
    });
  };
  const onError = (event: ErrorEvent) => {
    enqueue({ kind: "browser.error", error: safeError(event.error ?? event.message) });
  };
  const onRejection = (event: PromiseRejectionEvent) => {
    enqueue({ kind: "browser.rejection", error: safeError(event.reason) });
  };

  document.addEventListener("click", onClick, true);
  document.addEventListener("change", onChange, true);
  document.addEventListener("keydown", onKeydown, true);
  document.addEventListener("pointerdown", onPointerDown, true);
  document.addEventListener("pointerup", onPointerUp, true);
  document.addEventListener("wheel", onWheel, { capture: true, passive: true });
  window.addEventListener("error", onError);
  window.addEventListener("unhandledrejection", onRejection);

  const recordState = () => {
    try {
      const state = snapshot();
      const signature = JSON.stringify(state);
      if (signature === stateSignature) return;
      stateSignature = signature;
      enqueue({ kind: "state.changed", state });
    } catch (error) {
      enqueue({ kind: "trace.snapshot_error", error: safeError(error) });
    }
  };
  enqueue({
    kind: "page.trace_started",
    debug_session_id: config.session_id,
  });
  recordState();
  const stateTimer = window.setInterval(recordState, STATE_POLL_MS);
  const flushTimer = window.setInterval(() => void flush(), FLUSH_MS);

  const onPageHide = () => {
    recordState();
    if (queue.length === 0) return;
    const events = queue.splice(0, 100);
    const body = new Blob([JSON.stringify({ events })], {
      type: "application/json",
    });
    navigator.sendBeacon("/api/debug/actions", body);
  };
  window.addEventListener("pagehide", onPageHide);

  return () => {
    if (stopped) return;
    recordState();
    stopped = true;
    window.clearInterval(stateTimer);
    window.clearInterval(flushTimer);
    document.removeEventListener("click", onClick, true);
    document.removeEventListener("change", onChange, true);
    document.removeEventListener("keydown", onKeydown, true);
    document.removeEventListener("pointerdown", onPointerDown, true);
    document.removeEventListener("pointerup", onPointerUp, true);
    document.removeEventListener("wheel", onWheel, true);
    window.removeEventListener("error", onError);
    window.removeEventListener("unhandledrejection", onRejection);
    window.removeEventListener("pagehide", onPageHide);
    if (window.fetch === tracedFetch) window.fetch = originalFetch;
    void flush();
  };
}
