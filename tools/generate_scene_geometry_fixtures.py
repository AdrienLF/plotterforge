#!/usr/bin/env python3
"""Generate browser geometry fixtures from the Python composition engine."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.composition import (  # noqa: E402
    Composition,
    CompositionLayer,
    composition_scene_geometry,
)


OUTPUT = ROOT / "frontend/src/lib/fixtures/scene-geometry.json"


def _layer(
    layer_id: str,
    *,
    x: float = 0,
    y: float = 0,
    width: float = 100,
    height: float = 80,
    **values,
) -> CompositionLayer:
    layer = CompositionLayer(
        id=layer_id,
        name=layer_id.replace("-", " ").title(),
        kind="svg",
        x=x,
        y=y,
        width=width,
        height=height,
        svg=(
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}mm" '
            f'height="{height}mm"><path d="M0 0 L{width} {height}"/></svg>'
        ),
        pathfinding_style={
            "enabled": False,
            "pfm_id": "",
            "params": {},
            "status": "clean",
        },
    )
    for field, value in values.items():
        setattr(layer, field, value)
    return layer


def _case(name: str, layers: list[CompositionLayer]) -> dict:
    composition = Composition(layers=layers)
    return {
        "name": name,
        "composition": composition.to_dict(include_svg=True),
        "expected": composition_scene_geometry(composition),
    }


def fixture_data() -> dict:
    return {
        "version": 1,
        "cases": [
            _case(
                "plain placement",
                [_layer("plain", x=12.5, y=7.25, width=80, height=40)],
            ),
            _case(
                "crop scale mask and rotation",
                [
                    _layer(
                        "transformed",
                        x=-12,
                        y=30,
                        width=120,
                        height=90,
                        scale=1.75,
                        rotation=37,
                        crop={"x": 10, "y": 5, "width": 70, "height": 45},
                        mask={
                            "type": "ellipse",
                            "cx": 52,
                            "cy": 38,
                            "rx": 30,
                            "ry": 20,
                        },
                    )
                ],
            ),
            _case(
                "visible upper masks occlude lower layers",
                [
                    _layer(
                        "bottom",
                        x=5,
                        y=10,
                        width=100,
                        height=80,
                        scale=1.6,
                        rotation=15,
                    ),
                    _layer(
                        "hidden-rect",
                        visible=False,
                        x=500,
                        y=500,
                        occlude_below=True,
                        occlusion_mask={
                            "type": "rect",
                            "x": 0,
                            "y": 0,
                            "width": 50,
                            "height": 50,
                        },
                    ),
                    _layer(
                        "rect-occluder",
                        x=35,
                        y=30,
                        scale=0.75,
                        occlude_below=True,
                        occlusion_mask={
                            "type": "rect",
                            "x": 4,
                            "y": 6,
                            "width": 28,
                            "height": 18,
                        },
                    ),
                    _layer(
                        "disabled-rect",
                        x=60,
                        y=60,
                        occlude_below=False,
                        occlusion_mask={
                            "type": "rect",
                            "x": 1,
                            "y": 2,
                            "width": 30,
                            "height": 20,
                        },
                    ),
                    _layer(
                        "ellipse-occluder",
                        x=20,
                        y=25,
                        occlude_below=True,
                        occlusion_mask={
                            "type": "ellipse",
                            "cx": 20,
                            "cy": 15,
                            "rx": 10,
                            "ry": 8,
                        },
                    ),
                    _layer(
                        "path-occluder",
                        x=-2,
                        y=15,
                        scale=1.2,
                        occlude_below=True,
                        occlusion_mask={
                            "type": "path",
                            "d": "M 0 0 L 10.12345 0 L 10.12345 8 Z",
                        },
                    ),
                ],
            ),
        ],
    }


def render() -> str:
    return json.dumps(fixture_data(), indent=2, ensure_ascii=False) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--check",
        action="store_true",
        help="fail when the committed fixture does not match Python geometry",
    )
    args = parser.parse_args()
    generated = render()
    if args.check:
        current = OUTPUT.read_text(encoding="utf-8") if OUTPUT.exists() else ""
        if current != generated:
            print(
                "Scene geometry fixtures are stale; run "
                "`uv run python tools/generate_scene_geometry_fixtures.py`."
            )
            return 1
        return 0
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(generated, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
