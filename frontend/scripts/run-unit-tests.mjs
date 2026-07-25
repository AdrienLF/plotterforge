// Runs every src/**/*.test.ts through tsx.
//
// These files are plain executable assertion scripts: they throw on failure and
// log a line on success, so importing one either succeeds or blows up. The
// directory is globbed rather than listed so a newly added *.test.ts is picked
// up automatically — the previous setup had no runner at all, and three test
// files sat unexecuted for months because nothing referenced them.
import { readdirSync } from "node:fs";
import { join, relative } from "node:path";
import { pathToFileURL } from "node:url";

const ROOT = new URL("..", import.meta.url).pathname;
const SEARCH_DIRS = ["src/lib", "src/components"];

function findTests(dir) {
  let out = [];
  let entries;
  try {
    entries = readdirSync(join(ROOT, dir), { withFileTypes: true });
  } catch {
    return out; // directory may not exist yet
  }
  for (const e of entries.sort((a, b) => a.name.localeCompare(b.name))) {
    const rel = join(dir, e.name);
    if (e.isDirectory()) out = out.concat(findTests(rel));
    else if (e.name.endsWith(".test.ts")) out.push(rel);
  }
  return out;
}

const files = SEARCH_DIRS.flatMap(findTests);
if (files.length === 0) {
  console.error("No *.test.ts files found — did the runner's search paths drift?");
  process.exit(1);
}

let failed = 0;
for (const file of files) {
  try {
    await import(pathToFileURL(join(ROOT, file)).href);
  } catch (err) {
    failed += 1;
    console.error(`\n✗ ${relative(".", file)}\n  ${err?.message ?? err}`);
  }
}

if (failed > 0) {
  console.error(`\n${failed} of ${files.length} unit test files failed`);
  process.exit(1);
}
console.log(`\n${files.length} unit test files passed`);
