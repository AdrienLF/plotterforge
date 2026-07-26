// Filtering, ordering and date formatting for the project browser grid.
//
// Kept out of the component so the rules are covered by a unit test rather than
// only by driving a browser: "Recent" and "Name" have to stay stable orders,
// and the relative dates are the only thing distinguishing a wall of
// identically named "Untitled" projects.

import type { ProjectSummary } from "./generated/contracts";

export type SortMode = "recent" | "name";

/** Case-insensitive substring match on the project name. */
export function filterProjects<T extends { name: string }>(
  projects: T[],
  query: string,
): T[] {
  const needle = query.trim().toLowerCase();
  if (!needle) return projects;
  return projects.filter((project) => project.name.toLowerCase().includes(needle));
}

/**
 * Sort a copy of the list. Both modes break ties on id so the grid never
 * reshuffles two projects saved in the same second, or two called "Untitled".
 */
export function sortProjects<T extends ProjectSummary>(
  projects: T[],
  mode: SortMode,
): T[] {
  return [...projects].sort((a, b) => {
    if (mode === "name") {
      const byName = a.name.localeCompare(b.name, undefined, { sensitivity: "base" });
      if (byName !== 0) return byName;
    } else if (a.mtime !== b.mtime) {
      return b.mtime - a.mtime;
    }
    return a.id.localeCompare(b.id);
  });
}

const MINUTE = 60;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

/**
 * A short "when was this touched" label. `mtime` and `now` are epoch seconds —
 * the manifest mtime the backend reports in ProjectSummary.
 */
export function formatRelativeTime(mtime: number, now: number): string {
  if (!Number.isFinite(mtime) || mtime <= 0) return "—";
  const elapsed = now - mtime;
  // Clock skew between the server's mtime and the browser reads as the future;
  // "just now" is closer to the truth than "in -3 minutes".
  if (elapsed < MINUTE) return "just now";
  if (elapsed < HOUR) return `${Math.floor(elapsed / MINUTE)}m ago`;
  if (elapsed < DAY) return `${Math.floor(elapsed / HOUR)}h ago`;
  if (elapsed < 2 * DAY) return "yesterday";
  if (elapsed < 7 * DAY) return `${Math.floor(elapsed / DAY)}d ago`;
  return new Date(mtime * 1000).toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
  });
}
