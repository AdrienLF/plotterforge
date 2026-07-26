"""Project lifecycle HTTP routes.

Only the dependencies this route family needs are injected. That keeps this
module independent of the large compatibility surface in ``web.server`` and
provides the pattern for extracting composition and plotter routes next.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from flask import Blueprint, jsonify, request

from web.contracts import CurrentProject, ProjectPayload


@dataclass(frozen=True)
class ProjectRouteDeps:
    session: Any
    project_store: Any
    project_public: Callable[[Any], CurrentProject]
    transition_blocked: Callable[[], Any]
    switch_project: Callable[[str], Any]


def create_project_routes(deps: ProjectRouteDeps) -> Blueprint:
    routes = Blueprint("projects", __name__)
    session = deps.session
    store = deps.project_store

    def payload() -> ProjectPayload:
        return {
            "current": deps.project_public(session.project),
            "projects": store.list_projects(),
        }

    @routes.get("/api/projects")
    def list_projects():
        return jsonify(**payload())

    @routes.post("/api/projects")
    def create_project():
        with session.lock:
            blocked = deps.transition_blocked()
            if blocked:
                return blocked
            name = (request.json or {}).get("name") or "Untitled"
            project = store.create_project(name)
            deps.switch_project(project.id)
            return jsonify(ok=True, **payload())

    @routes.post("/api/projects/<pid>/open")
    def open_project(pid):
        with session.lock:
            if not (store.PROJECTS_DIR / pid / "project.json").exists():
                return jsonify(error="Unknown project"), 404
            blocked = deps.transition_blocked()
            if blocked:
                return blocked
            deps.switch_project(pid)
            return jsonify(ok=True, **payload())

    @routes.patch("/api/projects/<pid>")
    def rename_project(pid):
        name = str((request.json or {}).get("name") or "").strip() or "Untitled"
        if pid == session.project.id:
            session.project.name = name
            session.project.save()
        elif (store.PROJECTS_DIR / pid / "project.json").exists():
            project = store.Project.load(pid)
            project.name = name
            project.save()
        else:
            return jsonify(error="Unknown project"), 404
        return jsonify(ok=True, **payload())

    @routes.delete("/api/projects/<pid>")
    def delete_project(pid):
        with session.lock:
            if pid == session.project.id:
                blocked = deps.transition_blocked()
                if blocked:
                    return blocked
            store.delete_project(pid)
            if pid == session.project.id:
                remaining = store.list_projects()
                next_id = (
                    remaining[0]["id"]
                    if remaining
                    else store.create_project("Untitled").id
                )
                deps.switch_project(next_id)
            return jsonify(ok=True, **payload())

    return routes
