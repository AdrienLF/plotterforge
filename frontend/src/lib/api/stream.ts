// The event stream: one EventSource carrying process, plot, export and Cavalry
// events. This is the only channel that can say anything while a synchronous
// generate or plot holds its HTTP request open.

import { studio, pushLog, reportError } from "../state.svelte";
import type { ProcEvent, SseEvent } from "../generated/contracts";
import { refreshComposition } from "./composition";
import { refreshEstimate, refreshPlotJob } from "./plotting";

// ── Cavalry liveness: badge is green only while frames keep arriving ─────────────
// ponytail: Cavalry posts only on scene change (no heartbeat), so an idle-but-open
// Cavalry greys out after the timeout and re-greens on the next edit. Add a
// heartbeat ping to plotter-bridge.js if idle-grey proves annoying.
const CAVALRY_TIMEOUT_MS = 10_000;
const cavalrySeenAt = new Map<string, number>();

function markCavalrySeen(session: string) {
  cavalrySeenAt.set(session, Date.now());
  if (!studio.cavalryConnectedSessions.has(session)) {
    studio.cavalryConnectedSessions = new Set([...studio.cavalryConnectedSessions, session]);
  }
}

function sweepCavalryConnections() {
  const now = Date.now();
  const live = new Set<string>();
  for (const [s, t] of cavalrySeenAt) {
    if (now - t < CAVALRY_TIMEOUT_MS) live.add(s);
    else cavalrySeenAt.delete(s);
  }
  const cur = studio.cavalryConnectedSessions;
  if (live.size !== cur.size || [...live].some((s) => !cur.has(s))) {
    studio.cavalryConnectedSessions = live;
  }
}
setInterval(sweepCavalryConnections, 2000);

// ── Server-Sent Events: live process + plot progress ────────────────────────────
export function connectStream() {
  const es = new EventSource("/api/stream");
  es.onmessage = (ev) => {
    let m: SseEvent;
    try {
      m = JSON.parse(ev.data) as SseEvent;
    } catch {
      return;
    }
    if (m.t === "ping") return;
    if (m.t === "proc") handleProc(m);
    else if (m.t === "log") pushLog(m.msg);
    else if (m.t === "cavalry") {
      if (studio.cavalryAwaitingSync) {
        studio.cavalryAwaitingSync = false;
        studio.status = "Cavalry live — synced";
      }
      if (m.session) markCavalrySeen(m.session);
      void refreshComposition();
    }
    else if (m.t === "cavalry_session")
      studio.cavalryPrompt = { session: m.session, layer_id: m.layer_id ?? null, layer_name: m.layer_name ?? null };
    else if (m.t === "state") {
      studio.plotting =
        m.state === "plotting" ||
        m.state === "homing" ||
        m.state === "parsing" ||
        m.state === "pen_change";
      if (m.state === "pen_change") {
        studio.status = "Change pen";
        studio.penChange = {
          name: m.name ?? "Pen",
          colour: m.colour ?? "#000000",
          pen_index: m.pen_index ?? 0,
          pen_total: m.pen_total ?? 0,
          copy_index: m.copy_index ?? 0,
          copies: m.copies ?? 1,
          reason: m.reason ?? "swap",
        };
        return;
      }
      studio.status = cap(m.state);
      studio.penChange = null;
      if (m.state === "plotting") {
        studio.plotProgress = {
          done: m.done ?? 0,
          total: m.total ?? 0,
          segments_remaining: Math.max(0, (m.total ?? 0) - (m.done ?? 0)),
          shapes_done: m.shapes_done ?? 0,
          shapes_total: m.shapes_total ?? 0,
          shapes_remaining: Math.max(0, (m.shapes_total ?? 0) - (m.shapes_done ?? 0)),
          elapsed_seconds: 0,
          remaining_seconds: m.estimated_seconds ?? null,
          progress_fraction: 0,
        };
      } else if (m.state === "done" || m.state === "idle" || m.state === "error") {
        void refreshPlotJob();
      }
    } else if (m.t === "progress") {
      if (m.phase === "plotting") {
        studio.plotProgress = {
          done: m.done ?? 0,
          total: m.total ?? 0,
          segments_remaining: m.segments_remaining ?? 0,
          shapes_done: m.shapes_done ?? 0,
          shapes_total: m.shapes_total ?? 0,
          shapes_remaining: m.shapes_remaining ?? 0,
          elapsed_seconds: m.elapsed_seconds ?? 0,
          remaining_seconds: m.remaining_seconds ?? null,
          progress_fraction: m.progress_fraction ?? 0,
        };
        studio.progress = studio.plotProgress.progress_fraction;
      } else if (m.phase === "pathfinding") {
        // generateLayerPathfinding blocks on one long request, so these events
        // are the only sign of life until it returns. It owns the terminal
        // "Ready"/progress = 1; this only fills the gap in between.
        studio.progress = m.frac ?? 0;
        if (m.stage && m.stage !== "done") studio.status = "Generating · " + m.stage;
      } else if (m.total) {
        studio.progress = (m.done ?? 0) / m.total;
      }
    } else if (m.t === "error") {
      reportError("Plotter error", m.msg);
    }
  };
  es.onerror = () => {
    /* browser auto-reconnects */
  };
  return es;
}

function handleProc(m: ProcEvent) {
  if (m.state === "running") {
    studio.processing = true;
    studio.status = "Processing";
  } else if (m.state === "progress") {
    studio.progress = m.frac ?? 0;
    studio.status = "Processing · " + (m.stage ?? "");
  } else if (m.state === "done") {
    studio.processing = false;
    studio.progress = 1;
    studio.status = "Ready";
    studio.previewSvg = m.svg;
    if (m.composition) {
      studio.composition = m.composition;
    } else {
      void refreshComposition();
    }
    studio.stats = {
      total: m.total,
      length_mm: m.length_mm,
      backend: m.backend,
      per_pen: m.per_pen,
    };
    pushLog(`Generated ${m.total} shapes · ${m.length_mm} mm · ${m.backend}`);
    void refreshEstimate(true);
  } else if (m.state === "error") {
    studio.processing = false;
    reportError("Process error", m.msg);
  }
}

function cap(s: string) {
  return s ? s[0].toUpperCase() + s.slice(1) : s;
}
