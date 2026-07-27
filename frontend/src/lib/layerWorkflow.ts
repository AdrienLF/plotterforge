import type { CompositionLayerT } from "./types";

export type LayerWorkflow = { name: string; status: string };
export type NamedItem = { id: string; name: string };

function lookup(items: NamedItem[], id: string) {
  return items.find((item) => item.id === id)?.name;
}

/**
 * The one-line description under a layer's name: which workflow made it, and
 * what state that workflow is in.
 *
 * `kind` says whether a layer owns and displays image bytes — not which
 * workflow produced its geometry. Path finding run on an imported photo leaves
 * the layer 'raster' (it still owns its pixels) while stamping the PFM onto
 * `source.pfm_id`, so keying off `kind` made those cards claim "no path
 * finding" over visible strokes and hid the clean/stale badge the manual tells
 * operators to read. Ask what the layer holds instead.
 */
export function describeLayerWorkflow(
  layer: CompositionLayerT,
  catalog: { pfms: NamedItem[]; generators: NamedItem[] },
): LayerWorkflow {
  if (layer.kind === "generate") {
    const generatorId = layer.source?.generator_id ?? "";
    return {
      name: `✦ ${lookup(catalog.generators, generatorId) || generatorId || "Generator"}`,
      // An empty generator layer is a real target with no artwork yet.
      status: layer.source?.generated === false ? "empty" : "",
    };
  }

  if (layer.kind === "raster" || layer.kind === "pathfinding") {
    const pfmId = layer.pathfinding_style?.pfm_id;
    // Both halves matter: the style records what is configured, the source what
    // was actually generated. A configured-but-never-run layer has no strokes.
    if (pfmId && layer.source?.pfm_id) {
      return {
        name: lookup(catalog.pfms, pfmId) ?? pfmId,
        status: layer.pathfinding_style?.status ?? "",
      };
    }
    return { name: "no path finding", status: "" };
  }

  if (layer.source?.bridge === "cavalry") {
    return { name: "Cavalry", status: "" };
  }
  return { name: "Vector artwork", status: "" };
}
