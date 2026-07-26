"""Host and browser-origin validation for the local PlotterForge server."""

from __future__ import annotations

import ipaddress
import os
import re
from collections.abc import Iterable
from typing import Any
from urllib.parse import SplitResult, urlsplit

from flask import Flask, abort, request


_DEFAULT_TRUSTED_HOSTS = ("localhost", "127.0.0.1", "::1")
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_DNS_NAME = re.compile(
    r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)(?:\."
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*"
)


def _split_csv(value: str | None) -> list[str]:
    return [part.strip() for part in (value or "").split(",") if part.strip()]


def _valid_hostname(value: str) -> str | None:
    hostname = value.lower().rstrip(".")
    if not hostname:
        return None
    try:
        return ipaddress.ip_address(hostname).compressed
    except ValueError:
        pass
    if len(hostname) > 253 or _DNS_NAME.fullmatch(hostname) is None:
        return None
    return hostname


def _parse_authority(value: str) -> tuple[str, int | None] | None:
    """Return a normalized hostname and optional port from an HTTP authority."""
    if not value or value != value.strip() or any(char.isspace() for char in value):
        return None
    try:
        parsed = urlsplit(f"//{value}")
        port = parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme
        or parsed.path
        or parsed.query
        or parsed.fragment
        or parsed.username is not None
        or parsed.password is not None
        or parsed.hostname is None
    ):
        return None
    hostname = _valid_hostname(parsed.hostname)
    return (hostname, port) if hostname is not None else None


def _parse_trusted_host(value: str) -> str | None:
    direct = _valid_hostname(value.strip().strip("[]"))
    if direct is not None:
        return direct
    parsed = _parse_authority(value.strip())
    return parsed[0] if parsed is not None else None


def _canonical_origin(value: str) -> str | None:
    try:
        parsed: SplitResult = urlsplit(value.strip())
        port = parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
        or parsed.username is not None
        or parsed.password is not None
        or parsed.hostname is None
    ):
        return None
    hostname = _valid_hostname(parsed.hostname)
    if hostname is None:
        return None
    default_port = 80 if parsed.scheme == "http" else 443
    port = port or default_port
    rendered_host = f"[{hostname}]" if ":" in hostname else hostname
    suffix = "" if port == default_port else f":{port}"
    return f"{parsed.scheme}://{rendered_host}{suffix}"


def _configured_values(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        return _split_csv(value)
    return value or ()


def request_security_defaults() -> dict[str, tuple[str, ...]]:
    trusted = set(_DEFAULT_TRUSTED_HOSTS)
    for value in _split_csv(os.environ.get("PLOTTER_TRUSTED_HOSTS")):
        if hostname := _parse_trusted_host(value):
            trusted.add(hostname)

    bind_host = os.environ.get("PLOTTER_HOST", "").strip()
    if bind_host not in {"", "0.0.0.0", "::", "[::]"}:
        if hostname := _parse_trusted_host(bind_host):
            trusted.add(hostname)

    allowed_origins = {
        origin
        for value in _split_csv(os.environ.get("PLOTTER_ALLOWED_ORIGINS"))
        if (origin := _canonical_origin(value)) is not None
    }
    return {
        "PLOTTER_TRUSTED_HOSTS": tuple(sorted(trusted)),
        "PLOTTER_ALLOWED_ORIGINS": tuple(sorted(allowed_origins)),
    }


def install_request_security(app: Flask) -> None:
    """Reject untrusted authorities and cross-origin browser mutations."""

    @app.before_request
    def validate_request_source():
        authority = _parse_authority(request.headers.get("Host", ""))
        trusted_hosts = {
            hostname
            for value in _configured_values(app.config["PLOTTER_TRUSTED_HOSTS"])
            if (hostname := _parse_trusted_host(value)) is not None
        }
        if authority is None or authority[0] not in trusted_hosts:
            abort(400, description="Untrusted Host header")

        if request.method in _SAFE_METHODS:
            return None

        supplied_origin = request.headers.get("Origin")
        if supplied_origin is None:
            # Cavalry, the CLI, and other non-browser integrations do not send
            # Origin. Browsers do for cross-origin state-changing requests.
            if request.headers.get("Sec-Fetch-Site", "").lower() == "cross-site":
                abort(403, description="Cross-origin request rejected")
            return None

        origin = _canonical_origin(supplied_origin)
        request_scheme = request.environ.get("wsgi.url_scheme", "http")
        request_port = authority[1] or (443 if request_scheme == "https" else 80)
        rendered_host = f"[{authority[0]}]" if ":" in authority[0] else authority[0]
        default_port = 443 if request_scheme == "https" else 80
        suffix = "" if request_port == default_port else f":{request_port}"
        request_origin = f"{request_scheme}://{rendered_host}{suffix}"
        allowed_origins = {
            normalized
            for value in _configured_values(app.config["PLOTTER_ALLOWED_ORIGINS"])
            if (normalized := _canonical_origin(value)) is not None
        }
        if origin != request_origin and origin not in allowed_origins:
            abort(403, description="Cross-origin request rejected")

        return None
