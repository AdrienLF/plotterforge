<script lang="ts">
  // Floating toolbar shown while painting a field mask on the Viewport canvas.
  //
  // Mounted at the top level next to the other floating panels, not inside the
  // viewport: the pan/zoom transform on .stage creates a stacking context, and
  // a bar rendered under it could neither be fixed to the window nor stack
  // above the Path Finding panel — it ended up unreachable behind it.
  // SourceOverlay publishes the canvas on the store so the two still meet.
  import { api } from "../lib/api";
  import { studio } from "../lib/state.svelte";

  const NEUTRAL = "#808080";

  function fill(canvas: HTMLCanvasElement) {
    const context = canvas.getContext("2d")!;
    context.fillStyle = NEUTRAL;
    context.fillRect(0, 0, canvas.width, canvas.height);
  }

  function onClear() {
    if (studio.fieldPaintCanvas) fill(studio.fieldPaintCanvas);
  }

  async function onSave() {
    const canvas = studio.fieldPaintCanvas;
    if (!canvas || !studio.fieldPaint) return;
    const name = studio.fieldPaint.name.trim() || "Field mask";
    await api.createFieldMask(name, canvas.toDataURL("image/png"));
    studio.fieldPaint = null;
  }

  function onCancel() {
    studio.fieldPaint = null;
  }
</script>

{#if studio.fieldPaint}
  <div class="field-paint-bar" role="toolbar" aria-label="Field mask painting">
    <strong>Paint field mask</strong>
    <label>
      brush
      <input type="range" min="5" max="200" step="1" bind:value={studio.fieldPaint.brush} />
    </label>
    <label>
      value
      <input
        type="range"
        min="0"
        max="1"
        step="0.05"
        bind:value={studio.fieldPaint.value}
        title="Black (low) to white (high)"
      />
      <span class="swatch" style:background={`rgb(${Math.round(studio.fieldPaint.value * 255)},${Math.round(studio.fieldPaint.value * 255)},${Math.round(studio.fieldPaint.value * 255)})`}></span>
    </label>
    <input class="name" type="text" bind:value={studio.fieldPaint.name} placeholder="Mask name" />
    <button type="button" onclick={onClear}>Clear</button>
    <button type="button" onclick={onCancel}>Cancel</button>
    <button type="button" class="primary" onclick={() => void onSave()}>Save</button>
  </div>
{/if}

<style>
  .field-paint-bar {
    position: fixed;
    left: 50%;
    bottom: 24px;
    transform: translateX(-50%);
    z-index: 45;
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 8px 14px;
    border: 1px solid var(--line);
    background: var(--panel);
    box-shadow: 0 12px 40px rgba(0, 0, 0, 0.45);
    font-size: 11px;
    white-space: nowrap;
  }
  label {
    display: inline-flex;
    align-items: center;
    gap: 6px;
  }
  input[type="range"] {
    width: 90px;
  }
  .swatch {
    width: 14px;
    height: 14px;
    border: 1px solid var(--line);
    display: inline-block;
  }
  .name {
    width: 110px;
  }
</style>
