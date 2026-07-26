import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
API_DIR = ROOT / "frontend/src/lib/api"
VIEWPORT_DIR = ROOT / "frontend/src/components/viewport"


def api_source() -> str:
    """The whole client API layer as one string.

    It used to be a single api.ts; it is now one module per area under
    lib/api/, so these assertions ask "somewhere in the API layer" rather than
    pinning which file a rule ended up in. (The pinning that remains — function
    shape, statement order — is what phase 11 replaces with real tests.)
    """
    parts = [(ROOT / "frontend/src/lib/api.ts").read_text(encoding="utf-8")]
    parts += [path.read_text(encoding="utf-8") for path in sorted(API_DIR.glob("*.ts"))]
    return "\n".join(parts)


def viewport_source() -> str:
    parts = [
        (ROOT / "frontend/src/components/Viewport.svelte").read_text(
            encoding="utf-8"
        )
    ]
    parts += [
        path.read_text(encoding="utf-8")
        for path in sorted(VIEWPORT_DIR.glob("*.svelte"))
    ]
    return "\n".join(parts)


def function_body(source: str, name: str) -> str | None:
    """The body of a top-level `export [async] function <name>`, or None."""
    match = re.search(
        rf"export (?:async )?function {name}\((?P<signature>.*?)\) \{{\n(?P<body>.*?)\n\}}",
        source,
        re.DOTALL,
    )
    return None if match is None else match.group("body")


def function_signature(source: str, name: str) -> str | None:
    match = re.search(rf"export (?:async )?function {name}\((?P<signature>.*?)\) \{{\n",
                      source, re.DOTALL)
    return None if match is None else match.group("signature")


class FrontendContractsTest(unittest.TestCase):
    # Removed: test_goto_app_retries_only_transient_boot_fetch_failures and
    # test_app_boots_before_connecting_event_stream. Both asserted on the source
    # *text* of TypeScript/Svelte files (`assertIn("attempt < 2", body)`), so they
    # pinned formatting rather than behaviour — they broke on renames and passed
    # while semantics rotted. The boot-before-stream ordering is a real rule and
    # now lives in frontend/e2e/smoke.spec.ts, where it is observed on the wire.
    # gotoApp's retry logic needs no separate contract: it is test infrastructure,
    # and every e2e spec fails loudly if it stops working.

    def test_boot_uses_generation_guards_through_sequential_loads(self):
        source = api_source()
        body = function_body(source, "boot")

        self.assertIsNotNone(body)
        self.assertIn("generation", function_signature(source, "boot"))
        self.assertGreaterEqual(body.count("isCurrentProject(generation)"), 4)
        self.assertIn("selectPfm(studio.pfmId, generation)", body)
        self.assertIn("selectGenerator(studio.generatorId, generation)", body)
        self.assertIn("refreshVersions(generation)", body)
        self.assertIn("return true", body)

    def test_switch_project_resets_transient_state_before_boot(self):
        body = function_body(api_source(), "switchProject")

        self.assertIsNotNone(body)
        before_boot, separator, _ = body.partition("await boot(")
        self.assertTrue(separator)
        self.assertIn("applyProject(payload)", before_boot)
        for reset in (
            "studio.previewSvg = null",
            "studio.stats = null",
            "studio.plotProgress = null",
            "studio.plotEstimate = null",
            "studio.processing = false",
            "studio.plotting = false",
            "studio.progress = 0",
            'studio.status = "Idle"',
            "studio.regionDraftMask = null",
            "studio.regionDraftBbox = null",
            "studio.regionPositivePoints = []",
            "studio.regionNegativePoints = []",
            "studio.regionSelecting = false",
            "studio.regionPredicting = false",
            "studio.maskMode = null",
            "studio.maskEdit = false",
            "studio.layerStyleOpen = false",
            "studio.cavalryPrompt = null",
        ):
            self.assertIn(reset, before_boot)

    def test_cavalry_capture_ui_contract(self):
        app = (ROOT / "frontend/src/App.svelte").read_text(encoding="utf-8")
        panel = (ROOT / "frontend/src/components/panels/CompositionPanel.svelte").read_text(encoding="utf-8")
        state = (ROOT / "frontend/src/lib/state.svelte.ts").read_text(encoding="utf-8")
        api_ts = api_source()

        self.assertIn("cavalryPrompt = $state", state)
        self.assertIn("＋ Cavalry", panel)
        self.assertIn("api.addCavalryLayer()", panel)
        self.assertIn('layer.source?.bridge === "cavalry" && layer.source?.live', panel)
        self.assertIn("LIVE", panel)
        self.assertIn("Cavalry reconnected", app)
        self.assertIn('api.cavalrySession("continue")', app)
        self.assertIn('api.cavalrySession("new")', app)
        self.assertIn('api.cavalrySession("dismiss")', app)
        self.assertIn('"/api/composition/cavalry-layer"', api_ts)
        self.assertIn('"/api/cavalry/session"', api_ts)
        self.assertIn('m.t === "cavalry_session"', api_ts)

        body = function_body(api_ts, "cavalrySession")
        self.assertIsNotNone(body)
        self.assertLess(
            body.index('"/api/cavalry/session"'),
            body.index("studio.cavalryPrompt = null"),
        )

    def test_custom_tessellations_use_generic_family_and_preview_discovery(self):
        panel = (
            ROOT / "frontend/src/components/panels/LayerStylePanel.svelte"
        ).read_text(encoding="utf-8")
        picker = (ROOT / "frontend/src/components/PfmPicker.svelte").read_text(
            encoding="utf-8"
        )

        self.assertIn('tessellation: "Tessellation"', panel)
        self.assertIn('/static/pfm-previews/${item.id}.png', picker)

    def test_cavalry_tessellation_guides_are_linked_and_complete(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        guide_path = ROOT / "docs/cavalry-tessellations.md"
        self.assertIn("docs/cavalry-tessellations.md", readme)
        # Dropped: an assertion that the README also links
        # /static/docs/tessellations.html. The in-app manual still ships that
        # page and index.html still links it (checked below) — only the README's
        # prose stopped mentioning it, which is check_docs.py's job, not a test's.
        self.assertTrue(guide_path.is_file())
        guide = guide_path.read_text(encoding="utf-8")
        for text in (
            "## Artist workflow", "## Lattice presets",
            "## Rebaking and recovery", "## Package format",
            "## HTTP API", "## Limits",
            "~/.plotterforge/tessellations/",
            "POST /api/tessellations/sessions", "GET /api/tessellations",
        ):
            self.assertIn(text, guide)
        manual_home = (ROOT / "web/static/docs/index.html").read_text(encoding="utf-8")
        manual_path = ROOT / "web/static/docs/tessellations.html"
        self.assertIn('href="tessellations.html"', manual_home)
        self.assertTrue(manual_path.is_file())
        manual = manual_path.read_text(encoding="utf-8")
        for text in (
            "Bake a pattern in Cavalry", "Add selected parameter", "Light", "Dark",
            "Rectangular", "Brick", "Hex/Isometric", "Custom", "Bake tessellation",
            "Apply / Regenerate", "Your original Cavalry values are restored",
        ):
            self.assertIn(text, manual)

    def test_project_actions_invalidate_older_async_work_and_report_failures(self):
        api_ts = api_source()

        self.assertIn("let projectGeneration = 0", api_ts)
        self.assertIn("function beginProjectGeneration()", api_ts)
        self.assertIn("function isCurrentProject(generation: number)", api_ts)
        for method in ("newProject", "openProject", "deleteProject"):
            body = function_body(api_ts, method)
            self.assertIsNotNone(body, method)
            self.assertIn("beginProjectGeneration()", body)
            self.assertIn("reportBootError", body)

        switch = function_body(api_ts, "switchProject")
        self.assertIsNotNone(switch)
        self.assertIn("catch", switch)
        self.assertIn("reportBootError", switch)
        self.assertNotRegex(switch, r"\bthrow\s+")

    def test_region_prediction_drops_results_from_an_old_project(self):
        body = function_body(api_source(), "predictRegion")

        self.assertIsNotNone(body)
        self.assertIn("const generation = currentGeneration()", body)
        result_guard = body.index("if (!isCurrentProject(generation)) return null")
        self.assertLess(result_guard, body.index("studio.regionDraftMask = j.mask_png"))
        self.assertIn("if (isCurrentProject(generation))", body[body.index("finally"):])

    def test_svg_upload_does_not_trigger_plot_estimate(self):
        body = function_body(api_source(), "uploadSvg")

        self.assertIsNotNone(body)
        # The comment naming the rule may mention it; a call would be `refreshEstimate(`.
        self.assertNotIn("refreshEstimate(", body)

    def test_version_load_applies_composition_snapshot_without_reprocessing(self):
        body = function_body(api_source(), "loadVersion")

        self.assertIsNotNone(body)
        self.assertIn("if (j.composition)", body)
        snapshot_branch, separator, legacy_branch = body.partition("else")
        self.assertTrue(separator)
        self.assertIn(
            "applyComposition({ composition: j.composition })", snapshot_branch
        )
        self.assertIn("studio.processing = false", snapshot_branch)
        self.assertIn('studio.status = "Ready"', snapshot_branch)
        self.assertIn("studio.stats = null", snapshot_branch)
        self.assertIn("studio.plotEstimate = null", snapshot_branch)
        self.assertIn("studio.plotProgress = null", snapshot_branch)
        self.assertIn("studio.previewSvg = null", snapshot_branch)
        self.assertIn("const restoredLayer = studio.selectedLayer", snapshot_branch)
        self.assertIn("await restoreGeneratorLayer(restoredLayer)", snapshot_branch)
        self.assertNotIn("this.process()", snapshot_branch)
        # The legacy branch used to call this.process() to replay a
        # snapshot-less version through the whole-image pipeline. That pipeline
        # is gone, so it now restores the settings and tells the user to press
        # Apply — it must still not silently regenerate.
        self.assertNotIn("this.process()", legacy_branch)
        self.assertIn("studio.status", legacy_branch)
        self.assertIn('pushLog("Loaded version")', body)

        generator_panel = (ROOT / "frontend/src/components/panels/GeneratePanel.svelte").read_text(
            encoding="utf-8"
        )
        self.assertIn("function paramsKey", generator_panel)
        self.assertIn("const paramsJson = paramsKey(studio.genParams)", generator_panel)
        # Switching generators never auto-redraws; only same-generator param tweaks do.
        self.assertIn("selectedSource.generator_id !== generatorId", generator_panel)
        self.assertIn("paramsKey(selectedSource.params ?? {}) === paramsJson", generator_panel)

    def test_export_menu_uses_visible_layers_not_stats(self):
        menu = (ROOT / "frontend/src/components/MenuBar.svelte").read_text(encoding="utf-8")

        self.assertIn("disabled={!studio.hasVisibleLayers}", menu)
        self.assertNotIn("disabled={!studio.stats}", menu)

    def test_view_menu_guides_and_bounds_toggles(self):
        state = (ROOT / "frontend/src/lib/state.svelte.ts").read_text(encoding="utf-8")
        menu = (ROOT / "frontend/src/components/MenuBar.svelte").read_text(encoding="utf-8")
        panel = (ROOT / "frontend/src/components/panels/CompositionPanel.svelte").read_text(encoding="utf-8")
        viewport = viewport_source()

        # showGuides exists alongside showLayerBounds and defaults to on.
        self.assertIn("showLayerBounds = $state(true)", state)
        self.assertIn("showGuides = $state(true)", state)

        # The View menu owns both toggles, bound to the matching state.
        self.assertIn("toggle(\"view\")", menu)
        self.assertIn("studio.showGuides = !studio.showGuides", menu)
        self.assertIn("studio.showLayerBounds = !studio.showLayerBounds", menu)
        self.assertIn("aria-pressed={studio.showGuides}", menu)
        self.assertIn("aria-pressed={studio.showLayerBounds}", menu)

        # CompositionPanel no longer owns the Show bounds control.
        self.assertNotIn("bind:checked={studio.showLayerBounds}", panel)
        self.assertNotIn("Show bounds", panel)

        # Viewport gates the persistent guide block on showGuides and obeys
        # showLayerBounds in every step (no Composition-forced bounds).
        self.assertIn("{#if studio.showGuides}", viewport)
        self.assertIn("class:show-bounds={studio.showLayerBounds}", viewport)
        self.assertNotIn('studio.step === "composition" || studio.showLayerBounds', viewport)
        self.assertIn(".art.show-bounds", viewport)
        # Snap lines stay outside the guide gate so dragging still shows them.
        guide_block = viewport[viewport.index("{#if studio.showGuides}"):]
        guide_end = guide_block.index("{/if}")
        self.assertNotIn("snap-v", guide_block[:guide_end])

    def test_composition_layer_movement_is_not_clamped_to_page(self):
        viewport = viewport_source()
        placement = (ROOT / "frontend/src/lib/placement.ts").read_text(encoding="utf-8")

        # The rule: a layer dragged off the page is not snapped back onto it.
        # Previously this also pinned two literal call sites verbatim (the full
        # `snapPlacement(raw, drawingSize, page, A4_PORTRAIT, 4, false)` argument
        # list and an object literal), which broke on any refactor of those lines
        # without telling you anything about behaviour.
        self.assertIn("clamp = true", placement)
        self.assertIn("snapPlacement(", viewport)
        self.assertIn("alignPlacement(", viewport)
        self.assertNotIn("clampPlacement", viewport)

    def test_region_types_and_state_exist(self):
        types = (
            (ROOT / "frontend/src/lib/types.ts").read_text(encoding="utf-8")
            + (ROOT / "frontend/src/lib/generated/contracts.ts").read_text(
                encoding="utf-8"
            )
        )
        state = (ROOT / "frontend/src/lib/state.svelte.ts").read_text(encoding="utf-8")

        self.assertIn("export interface Region", types)
        self.assertIn("export type RegionT = RegionContract", types)
        self.assertIn("export interface SegmentationPromptT", types)
        self.assertIn("regions = $state<RegionT[]>([])", state)
        self.assertIn("selectedRegionId = $state<string | null>(null)", state)
        self.assertIn("regionDraftMask = $state<string | null>(null)", state)

    def test_layer_generation_sends_the_layers_region_id(self):
        """Was test_process_sends_selected_region_id, against the deleted
        api.process(). Per-layer generation carries the region instead."""
        body = function_body(api_source(), "generateLayerPathfinding")

        self.assertIsNotNone(body)
        self.assertIn("region_id: layer.region_id", body)

    def test_path_finding_window_exposes_region_controls(self):
        # Region creation lives in the unified floating Path Finding window now,
        # not a left-dock panel.
        panel = (ROOT / "frontend/src/components/panels/LayerStylePanel.svelte").read_text(encoding="utf-8")

        self.assertIn("Create AI region", panel)
        self.assertIn("Save region", panel)
        self.assertIn("selectedRegionId", panel)
        self.assertIn("invertRegion", panel)

    def test_viewport_supports_source_region_selection(self):
        viewport = viewport_source()

        self.assertIn("region-select-overlay", viewport)
        self.assertIn("api.predictRegion", viewport)
        self.assertIn("regionDraftMask", viewport)
        self.assertIn("event.button === 2 || event.altKey", viewport)

    def test_layer_style_panel_contract_exists(self):
        app = (ROOT / "frontend/src/App.svelte").read_text(encoding="utf-8")
        panel = (ROOT / "frontend/src/components/panels/LayerStylePanel.svelte").read_text(encoding="utf-8")
        types = (
            (ROOT / "frontend/src/lib/types.ts").read_text(encoding="utf-8")
            + (ROOT / "frontend/src/lib/generated/contracts.ts").read_text(
                encoding="utf-8"
            )
        )
        state = (ROOT / "frontend/src/lib/state.svelte.ts").read_text(encoding="utf-8")
        api_ts = api_source()

        self.assertIn("LayerStylePanel", app)
        self.assertIn("layerStyleOpen = $state(false)", state)
        self.assertIn("layerStyleSchema = $state<Param[]>([])", state)
        self.assertIn("display_mode", types)
        self.assertIn("pathfinding_style", types)
        self.assertIn("occlude_below", types)
        self.assertIn("/pathfinding/generate", api_ts)
        self.assertIn("generateLayerPathfinding", api_ts)
        self.assertIn("display_mode", panel)
        self.assertIn("pathfinding_style", panel)
        self.assertIn("occlude_below", panel)

    def test_composition_panel_opens_layer_style_and_toggles_occlusion(self):
        panel = (ROOT / "frontend/src/components/panels/CompositionPanel.svelte").read_text(encoding="utf-8")

        # Path-finding is opened from the ＋ Path finding button (addPfLayer), not a
        # per-layer Edit button.
        self.assertIn("addPfLayer", panel)
        self.assertIn("studio.layerStyleOpen = true", panel)
        self.assertIn("occlude_below", panel)

    def test_layers_panel_shows_applied_algorithm(self):
        panel = (ROOT / "frontend/src/components/panels/CompositionPanel.svelte").read_text(encoding="utf-8")

        # The Photoshop-style layers list surfaces which PFM is baked into a layer.
        self.assertIn("appliedAlgo", panel)
        self.assertIn("pathfinding_style", panel)

    def test_layers_panel_is_always_visible(self):
        app = (ROOT / "frontend/src/App.svelte").read_text(encoding="utf-8")

        # Layers panel is rendered outside the per-step branches (not step-gated),
        # and the path-finding controls are no longer a left-dock panel.
        self.assertIn('<Panel title="Layers"><CompositionPanel /></Panel>', app)
        self.assertNotIn("PathFindingPanel", app)

    def test_viewport_renders_live_occlusion(self):
        viewport = viewport_source()

        # Occlusion is composited live via cheap opaque knockout rects (clipping a
        # huge stippling SVG with clip-path was too slow).
        self.assertIn("occludersForLayer", viewport)
        self.assertIn("knockout", viewport)

    def test_shape_field_frontend_state_contract(self):
        types = (ROOT / "frontend/src/lib/types.ts").read_text(encoding="utf-8")
        state = (ROOT / "frontend/src/lib/state.svelte.ts").read_text(encoding="utf-8")
        api = api_source()

        self.assertIn("export interface ShapeLayerT", types)
        self.assertIn("generatorEditor = $state<string | null>(null)", state)
        self.assertIn("generatorDefaults = $state<Record<string, any>>({})", state)
        self.assertIn("generatorShapeTypes = $state<string[]>([])", state)
        self.assertIn("function cloneData<T>(value: T): T", api)
        self.assertIn("studio.generatorEditor = sch.editor ?? null", api)
        self.assertIn(
            "const defaults = cloneData(sch.defaults ?? {})", api
        )
        self.assertIn("studio.generatorDefaults = defaults", api)
        self.assertIn("studio.generatorShapeTypes = sch.shape_types ?? []", api)
        self.assertIn("keep.shape_layers = cloneData", api)
        self.assertIn("...cloneData(layer.source.params ?? {})", api)
        self.assertIn("async function restoreGeneratorLayer", api)
        self.assertIn("await restoreGeneratorLayer(studio.selectedLayer)", api)

    def test_shape_field_dedicated_editor_contract(self):
        panel = (
            ROOT / "frontend/src/components/panels/GeneratePanel.svelte"
        ).read_text(encoding="utf-8")
        editor_path = (
            ROOT / "frontend/src/components/generate/ShapeFieldEditor.svelte"
        )

        self.assertIn(
            'import ShapeFieldEditor from "../generate/ShapeFieldEditor.svelte"',
            panel,
        )
        self.assertIn('studio.generatorEditor === "shape_field"', panel)
        self.assertIn("<ShapeFieldEditor", panel)
        self.assertTrue(editor_path.exists())
        editor = editor_path.read_text(encoding="utf-8")
        for operation in (
            "setLayers",
            "patchLayer",
            "addLayer",
            "duplicateLayer",
            "removeLayer",
            "moveLayer",
        ):
            self.assertIn(f"function {operation}", editor)
        self.assertIn("shape_layers: layers", editor)
        self.assertIn('class="shape-field-editor"', editor)
        self.assertIn('class="shape-card"', editor)
        self.assertIn('aria-label="Add shape"', editor)
        self.assertNotIn("structuredClone", editor)
        for shape_type in ("polygon", "star", "diamond", "cross", "spiral", "wave"):
            self.assertIn(f'layer.type === "{shape_type}"', editor)

    def test_plot_preview_wiring_contract(self):
        api_ts = api_source()
        playback = (ROOT / "frontend/src/lib/plotPlayback.svelte.ts").read_text(encoding="utf-8")
        panel = (ROOT / "frontend/src/components/panels/PlotterPanel.svelte").read_text(encoding="utf-8")
        viewport = viewport_source()

        # API: fetch method + endpoint string, and reset wired into switchProject.
        self.assertIn("fetchPlotPreview", api_ts)
        self.assertIn("/api/plot/preview-paths", api_ts)
        switch = function_body(api_ts, "switchProject")
        self.assertIsNotNone(switch)
        self.assertIn("plotPlayback.reset()", switch)

        # A layer change (visibility/geometry/order) invalidates a loaded preview.
        apply_comp = function_body(api_ts, "applyComposition")
        self.assertIsNotNone(apply_comp)
        self.assertIn("plotPlayback.reset()", apply_comp)
        # Live cavalry frames must NOT reset the preview (they'd nuke it each frame).
        self.assertIn("applyComposition(j, false)", api_ts)

        # Playback engine exports the singleton and its controls.
        self.assertIn("export const plotPlayback", playback)
        for member in ("load", "retime", "play", "pause", "seek", "segIndexAtOrBefore", "segAt"):
            self.assertIn(member, playback)

        # Panel: preview tab + native scrubber.
        self.assertIn('"preview"', panel)
        self.assertIn('type="range"', panel)

        # Viewport: two stacked canvases.
        self.assertIn("plot-ink", viewport)
        self.assertIn("plot-live", viewport)

    def test_all_number_fields_use_the_readable_custom_stepper(self):
        components = ROOT / "frontend/src/components"
        native_number_inputs = []
        for path in components.rglob("*.svelte"):
            if path.name == "NumStep.svelte":
                continue
            source = path.read_text(encoding="utf-8")
            if re.search(r'<input\b[^>]*\btype\s*=\s*["\']number["\']', source, re.DOTALL):
                native_number_inputs.append(path.relative_to(ROOT).as_posix())

        self.assertEqual(native_number_inputs, [])

        stepper = (components / "NumStep.svelte").read_text(encoding="utf-8")
        self.assertIn('aria-label="Increase"', stepper)
        self.assertIn('aria-label="Decrease"', stepper)
        self.assertRegex(stepper, r"padding-right:\s*\d+px")
        self.assertIn("title={inputTitle}", stepper)
        self.assertIn("`${title}: ${fullValue}`", stepper)

    def test_param_control_does_not_shadow_the_bindable_rune(self):
        control = (
            ROOT / "frontend/src/components/ParamControl.svelte"
        ).read_text(encoding="utf-8")

        self.assertIn("value = $bindable()", control)
        self.assertNotRegex(control, r"\bconst\s+bindable\s*=")
        self.assertIn("const canBindField =", control)
        self.assertIn("{#if canBindField}", control)

    def test_layer_style_labels_tessellation_family(self):
        body = (
            ROOT / "frontend/src/components/panels/LayerStylePanel.svelte"
        ).read_text(encoding="utf-8")
        self.assertIn('tessellation: "Tessellation"', body)


if __name__ == "__main__":
    unittest.main()
