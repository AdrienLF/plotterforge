import { filterProjects, formatRelativeTime, sortProjects } from "./projectBrowser.js";

function assertEqual(actual: unknown, expected: unknown, label: string) {
  if (actual !== expected) {
    throw new Error(`${label}: expected ${String(expected)}, got ${String(actual)}`);
  }
}

const NOW = 1_753_500_000; // epoch seconds

const projects = [
  { id: "aaa", name: "Dunes", mtime: NOW - 3600 },
  { id: "bbb", name: "grid study", mtime: NOW - 86_400 },
  { id: "ccc", name: "Sphere", mtime: NOW - 60 },
];

// ── filtering ────────────────────────────────────────────────────────────────

assertEqual(filterProjects(projects, "").length, 3, "empty query keeps everything");
assertEqual(filterProjects(projects, "   ").length, 3, "blank query keeps everything");
assertEqual(filterProjects(projects, "du")[0].id, "aaa", "matches a name prefix");
assertEqual(filterProjects(projects, "STUDY")[0].id, "bbb", "match ignores case");
assertEqual(filterProjects(projects, "her")[0].id, "ccc", "matches mid-name");
assertEqual(filterProjects(projects, "zzz").length, 0, "no match yields nothing");

// ── sorting ──────────────────────────────────────────────────────────────────

assertEqual(
  sortProjects(projects, "recent").map((p) => p.id).join(","),
  "ccc,aaa,bbb",
  "recent sorts newest first",
);
assertEqual(
  sortProjects(projects, "name").map((p) => p.id).join(","),
  "aaa,bbb,ccc",
  "name sorts alphabetically, ignoring case",
);
assertEqual(projects[0].id, "aaa", "sorting does not mutate the input");

const tied = [
  { id: "zzz", name: "Untitled", mtime: NOW },
  { id: "aaa", name: "Untitled", mtime: NOW },
];
assertEqual(
  sortProjects(tied, "recent").map((p) => p.id).join(","),
  "aaa,zzz",
  "equal mtimes break the tie on id",
);
assertEqual(
  sortProjects(tied, "name").map((p) => p.id).join(","),
  "aaa,zzz",
  "equal names break the tie on id",
);

// ── relative dates ───────────────────────────────────────────────────────────

assertEqual(formatRelativeTime(NOW - 5, NOW), "just now", "seconds ago");
assertEqual(formatRelativeTime(NOW + 120, NOW), "just now", "clock skew is not the future");
assertEqual(formatRelativeTime(NOW - 300, NOW), "5m ago", "minutes ago");
assertEqual(formatRelativeTime(NOW - 7200, NOW), "2h ago", "hours ago");
assertEqual(formatRelativeTime(NOW - 100_000, NOW), "yesterday", "one day ago");
assertEqual(formatRelativeTime(NOW - 3 * 86_400, NOW), "3d ago", "a few days ago");
assertEqual(formatRelativeTime(0, NOW), "—", "a missing mtime has no date");

const old = formatRelativeTime(NOW - 40 * 86_400, NOW);
if (/ago|yesterday|just now/.test(old)) {
  throw new Error(`old projects show a calendar date, got ${old}`);
}
