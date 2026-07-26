// Opening a project starts a new generation. Every async chain that could
// outlive the project it was started for carries the generation it began under
// and drops its result if it is no longer current — otherwise a slow response
// for the old project lands in the new one's state.

import { studio, reportError } from "../state.svelte";

let projectGeneration = 0;

export function beginProjectGeneration() {
  projectGeneration += 1;
  return projectGeneration;
}

export function isCurrentProject(generation: number) {
  return generation === projectGeneration;
}

/** The current generation, for callers that only need to compare later. */
export function currentGeneration() {
  return projectGeneration;
}

export function reportBootError(error: unknown) {
  studio.processing = false;
  reportError("Boot error", error);
  console.error(error);
}
