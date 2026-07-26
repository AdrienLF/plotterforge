# Viewport geometry contract

The Python composition engine is authoritative for crop, scale, rotation and
layer occlusion. Export uses that geometry directly. The browser has to
recompute the same small model while a pointer is moving; waiting for a server
round trip would make dragging and mask editing lag behind the cursor.

`engine.composition.composition_scene_geometry` therefore generates committed
conformance cases for `frontend/src/lib/sceneGeometry.ts`. Both Python and
TypeScript tests fail when those fixtures drift. Add a case whenever a rendering
rule changes, regenerate it with:

```sh
uv run python tools/generate_scene_geometry_fixtures.py
```

Flat-nib preview is the one intentional visual divergence. The browser widens
centre lines to approximate the physical mark made by the nib. Export and plot
keep the original centre lines because the physical nib supplies that width;
the preview transformation never writes back to composition state.
