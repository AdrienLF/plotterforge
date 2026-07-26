"""Flask application construction.

The route surface still lives in ``web.server`` while it is being decomposed,
but Flask ownership does not: WSGI tools, tests, and future entry points can
build an application without relying on a module-level ``Flask`` constructor.

Importing the route blueprint lazily avoids a cycle because ``web.server`` also
uses this factory to provide its backwards-compatible ``server.app`` object.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Callable

from flask import Blueprint, Flask

from web.debug_trace import action_trace_defaults, install_action_trace
from web.request_security import install_request_security, request_security_defaults


@dataclass(frozen=True)
class AppComponents:
    """Route and request-hook bundle supplied by the compatibility module."""

    blueprints: tuple[Blueprint, ...]
    before_request: Callable
    after_request: Callable
    teardown_request: Callable


def create_app(
    config: Mapping[str, Any] | None = None,
    *,
    components: AppComponents | None = None,
) -> Flask:
    """Build and configure one PlotterForge Flask application."""
    if components is None:
        # Lazy for WSGI callers. ``web.server`` passes its already-built bundle
        # explicitly, which prevents ``python -m web.server`` (where the module
        # is named __main__) from importing and initializing a second copy.
        from web.server import app_components

        components = app_components

    app = Flask(__name__)
    app.config.from_mapping(
        JSON_SORT_KEYS=False,
        **action_trace_defaults(),
        **request_security_defaults(),
    )
    if config:
        app.config.update(config)
    app.before_request(components.before_request)
    install_request_security(app)
    app.after_request(components.after_request)
    app.teardown_request(components.teardown_request)
    install_action_trace(app)
    for blueprint in components.blueprints:
        app.register_blueprint(blueprint)
    return app
