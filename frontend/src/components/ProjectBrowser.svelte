<script lang="ts">
  // Full-screen grid of every project on disk, with its rendered page as the
  // tile. Replaces a flat list of names in a dropdown: with a workspace that
  // accumulates projects, a name is not enough to recognise your own work.
  //
  // Rename and delete live here, on the card they act on, rather than as
  // "…current" menu items driven by window.prompt / window.confirm.
  import { studio } from "../lib/state.svelte";
  import { api } from "../lib/api";
  import {
    filterProjects,
    formatRelativeTime,
    sortProjects,
    type SortMode,
  } from "../lib/projectBrowser";
  import type { ProjectSummary } from "../lib/generated/contracts";

  let {
    startCreating = false,
    onClose,
  }: { startCreating?: boolean; onClose: () => void } = $props();

  let query = $state("");
  let sort = $state<SortMode>("recent");
  let error = $state<string | null>(null);
  let busy = $state(false);
  // One card at a time is being renamed or is asking to confirm a delete.
  let renaming = $state<string | null>(null);
  let draftName = $state("");
  let confirmingDelete = $state<string | null>(null);
  // svelte-ignore state_referenced_locally -- the initial value is the point:
  // "New project…" opens the browser already asking for a name, and nothing
  // reopens it without remounting.
  let creating = $state(startCreating);
  let newName = $state("");
  // Cards without a rendered page (204) fall back to a placeholder tile.
  let blank = $state(new Set<string>());

  const now = Date.now() / 1000;
  const shown = $derived(sortProjects(filterProjects(studio.projects, query), sort));

  function thumbUrl(project: ProjectSummary) {
    return `/api/projects/${project.id}/thumbnail?v=${project.mtime}`;
  }

  // Every action funnels through here: one busy flag, one error strip, and the
  // list is re-read afterwards so mtimes and ordering stay honest.
  async function act(run: () => Promise<string | null | void>) {
    if (busy) return;
    busy = true;
    error = null;
    try {
      error = (await run()) ?? null;
    } catch (failure) {
      error = failure instanceof Error ? failure.message : String(failure);
    } finally {
      busy = false;
    }
    try {
      await api.refreshProjects();
    } catch {
      // A failed refresh leaves the previous list on screen, which is better
      // than emptying the grid over a transient fetch error.
    }
  }

  function open(project: ProjectSummary) {
    if (project.id === studio.currentProject?.id) {
      onClose();
      return;
    }
    void act(async () => {
      const failure = await api.openProject(project.id);
      if (!failure) onClose();
      return failure;
    });
  }

  function startRename(project: ProjectSummary) {
    confirmingDelete = null;
    renaming = project.id;
    draftName = project.name;
  }

  function commitRename(project: ProjectSummary) {
    // Escape clears `renaming`, which removes the input and fires its blur.
    // Without this guard that blur would commit the edit the user just abandoned.
    if (renaming !== project.id) return;
    const name = draftName.trim();
    renaming = null;
    if (!name || name === project.name) return;
    void act(() => api.renameProject(project.id, name));
  }

  function commitDelete(project: ProjectSummary) {
    confirmingDelete = null;
    void act(() => api.deleteProject(project.id));
  }

  function commitCreate() {
    if (!creating) return; // same blur-after-Escape guard as commitRename
    const name = newName.trim() || "Untitled";
    creating = false;
    newName = "";
    void act(async () => {
      const failure = await api.newProject(name);
      if (!failure) onClose();
      return failure;
    });
  }

  function markBlank(id: string) {
    blank = new Set(blank).add(id);
  }

  function onKeydown(event: KeyboardEvent) {
    if (event.key !== "Escape") return;
    // Escape backs out of the innermost thing first, so it never throws away
    // an in-progress rename along with the browser.
    if (renaming || confirmingDelete || creating) {
      renaming = null;
      confirmingDelete = null;
      creating = false;
      return;
    }
    onClose();
  }
</script>

<svelte:window onkeydown={onKeydown} />

<div class="project-browser" role="dialog" aria-modal="true" aria-label="Projects">
  <header>
    <strong>Projects</strong>
    {#if creating}
      <!-- svelte-ignore a11y_autofocus -->
      <input
        class="name-input"
        autofocus
        aria-label="New project name"
        placeholder="Untitled"
        bind:value={newName}
        onkeydown={(e) => e.key === "Enter" && commitCreate()}
        onblur={commitCreate}
      />
    {:else}
      <button class="primary" disabled={busy} onclick={() => (creating = true)}>
        ＋ New project
      </button>
    {/if}
    <span class="spacer"></span>
    <input
      class="search"
      type="search"
      aria-label="Search projects"
      placeholder="Search…"
      bind:value={query}
    />
    <div class="sort" role="group" aria-label="Sort projects">
      <button class:active={sort === "recent"} onclick={() => (sort = "recent")}>Recent</button>
      <button class:active={sort === "name"} onclick={() => (sort = "name")}>Name</button>
    </div>
    <button class="icon" aria-label="Close" onclick={onClose}>✕</button>
  </header>

  {#if error}
    <p class="error" role="alert">{error}</p>
  {/if}

  <div class="body scroll">
    {#if !shown.length}
      <p class="empty">
        {query ? `No project matches “${query}”.` : "No projects yet."}
      </p>
    {:else}
      <div class="grid">
        {#each shown as project (project.id)}
          {@const current = project.id === studio.currentProject?.id}
          <div class="card" class:current data-project-id={project.id}>
            <button
              class="tile"
              title={current ? `${project.name} (open)` : `Open ${project.name}`}
              disabled={busy}
              onclick={() => open(project)}
            >
              {#if blank.has(project.id)}
                <span class="placeholder" aria-hidden="true"></span>
              {:else}
                <img
                  src={thumbUrl(project)}
                  alt=""
                  loading="lazy"
                  onerror={() => markBlank(project.id)}
                  onload={(e) => {
                    // A 204 arrives as a load with no image data.
                    if (!(e.currentTarget as HTMLImageElement).naturalWidth) {
                      markBlank(project.id);
                    }
                  }}
                />
              {/if}
            </button>

            <div class="meta">
              {#if renaming === project.id}
                <!-- svelte-ignore a11y_autofocus -->
                <input
                  class="name-input"
                  autofocus
                  aria-label="Project name"
                  bind:value={draftName}
                  onkeydown={(e) => {
                    if (e.key === "Enter") commitRename(project);
                  }}
                  onblur={() => commitRename(project)}
                />
              {:else}
                <span class="name" title={project.name}>
                  {#if current}<span class="dot" aria-hidden="true">●</span>{/if}{project.name}
                </span>
              {/if}
              <span class="date">{formatRelativeTime(project.mtime, now)}</span>
            </div>

            {#if confirmingDelete === project.id}
              <div class="confirm">
                <span>Delete “{project.name}”?</span>
                <button class="danger" disabled={busy} onclick={() => commitDelete(project)}>
                  Delete
                </button>
                <button onclick={() => (confirmingDelete = null)}>Cancel</button>
              </div>
            {:else}
              <div class="actions">
                <button
                  class="icon"
                  aria-label={`Rename ${project.name}`}
                  disabled={busy}
                  onclick={() => startRename(project)}>🖊</button
                >
                <button
                  class="icon"
                  aria-label={`Delete ${project.name}`}
                  disabled={busy}
                  onclick={() => {
                    renaming = null;
                    confirmingDelete = project.id;
                  }}>✕</button
                >
              </div>
            {/if}
          </div>
        {/each}
      </div>
    {/if}
  </div>
</div>

<style>
  .project-browser {
    position: fixed;
    inset: 0;
    z-index: 70;
    display: flex;
    flex-direction: column;
    background: var(--bg);
  }
  header {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 10px 12px;
    border-bottom: 1px solid var(--line);
    background: var(--panel);
  }
  header strong {
    font-size: 14px;
  }
  .search {
    width: 200px;
  }
  .sort {
    display: flex;
  }
  .sort button {
    border-radius: 0;
    font-size: 11px;
  }
  .sort button:first-child {
    border-radius: 4px 0 0 4px;
  }
  .sort button:last-child {
    border-radius: 0 4px 4px 0;
    border-left: none;
  }
  .sort button.active {
    background: var(--accent-dim);
    border-color: var(--accent);
  }
  .error {
    margin: 0;
    padding: 8px 12px;
    border-bottom: 1px solid var(--line);
    background: var(--panel-2);
    color: var(--danger);
    font-size: 12px;
  }
  .body {
    flex: 1;
    padding: 16px;
  }
  .empty {
    color: var(--text-dim);
    text-align: center;
    margin-top: 15vh;
  }
  .grid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(170px, 1fr));
    gap: 16px;
  }
  .card {
    display: flex;
    flex-direction: column;
    gap: 5px;
    padding: 7px;
    border: 1px solid var(--line);
    border-radius: 6px;
    background: var(--panel);
  }
  .card:hover {
    border-color: var(--accent);
  }
  .card.current {
    border-color: var(--accent);
    box-shadow: 0 0 0 1px var(--accent);
  }
  .tile {
    padding: 0;
    border: 1px solid var(--line);
    border-radius: 4px;
    background: #fff;
    aspect-ratio: 297 / 420;
    overflow: hidden;
  }
  .tile img,
  .placeholder {
    display: block;
    width: 100%;
    height: 100%;
    object-fit: contain;
  }
  .placeholder {
    background-color: #f5f6f7;
    background-image: conic-gradient(
      rgb(17 24 39 / 6%) 25%,
      transparent 0 50%,
      rgb(17 24 39 / 6%) 0 75%,
      transparent 0
    );
    background-size: 12px 12px;
  }
  .meta {
    display: flex;
    flex-direction: column;
    gap: 1px;
    min-width: 0;
  }
  .name {
    font-size: 12px;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .dot {
    color: var(--accent);
    margin-right: 3px;
  }
  .date {
    font-size: 10px;
    color: var(--text-dim);
  }
  .name-input {
    font-size: 12px;
    width: 100%;
  }
  /* The per-card controls stay out of the way until the card is hovered or
     something inside it has focus, so the grid reads as artwork first. */
  .actions {
    display: flex;
    gap: 4px;
    justify-content: flex-end;
    opacity: 0;
  }
  .card:hover .actions,
  .card:focus-within .actions {
    opacity: 1;
  }
  .actions button {
    padding: 2px 6px;
    min-width: 0;
    font-size: 11px;
  }
  .confirm {
    display: flex;
    flex-direction: column;
    gap: 4px;
    font-size: 11px;
  }
  .confirm button {
    padding: 3px;
    font-size: 11px;
  }
</style>
