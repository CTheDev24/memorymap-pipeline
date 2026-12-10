"""Recover water queries without accepting incomplete barrier data."""

from __future__ import annotations

import logging
import re
from contextlib import contextmanager
from urllib.parse import urlparse

import requests

from .buildings import OVERPASS_ENDPOINTS

_LOGGER = logging.getLogger(__name__)
OVERPASS_TIMEOUT = 60


class WaterResponseError(RuntimeError):
    """A server response cannot establish complete water coverage."""


def _validate_water_response(response, *args, **kwargs):
    # Status and DNS lookups are GET requests, not Overpass query results.
    if response.request is None or response.request.method != "POST":
        return response
    response.raise_for_status()
    host = urlparse(response.url).hostname or "Map-data server"
    try:
        payload = response.json()
    except ValueError as exc:
        raise WaterResponseError(
            f"{host} returned a server error page or invalid JSON (HTTP {response.status_code})."
        ) from exc
    if (response.status_code != 200 or not isinstance(payload, dict)
            or not isinstance(payload.get("elements"), list) or "remark" in payload):
        raise WaterResponseError(f"{host} returned an incomplete Overpass response.")
    return response


@contextmanager
def _water_server(osmnx, endpoint):
    settings = osmnx.settings
    names = ("overpass_url", "overpass_endpoint", "requests_timeout",
             "requests_kwargs", "overpass_rate_limit")
    previous = {name: getattr(settings, name) for name in names if hasattr(settings, name)}
    base_url = endpoint.rstrip("/").removesuffix("/interpreter")
    if not any(name in previous for name in ("overpass_url", "overpass_endpoint")):
        raise RuntimeError("Installed OSMnx does not expose an Overpass server setting")
    try:
        for name in ("overpass_url", "overpass_endpoint"):
            if name in previous:
                setattr(settings, name, base_url)
        settings.requests_timeout = OVERPASS_TIMEOUT
        # Our bounded fallback handles 429/504 immediately. OSMnx otherwise
        # recursively retries a failing server and may wait on its status API.
        settings.overpass_rate_limit = False
        request_options = dict(getattr(settings, "requests_kwargs", {}) or {})
        hooks = dict(request_options.get("hooks") or {})
        callbacks = hooks.get("response") or []
        callbacks = [callbacks] if callable(callbacks) else list(callbacks)
        hooks["response"] = [*callbacks, _validate_water_response]
        request_options["hooks"] = hooks
        settings.requests_kwargs = request_options
        yield
    finally:
        for name in names:
            if name in previous:
                setattr(settings, name, previous[name])
            elif hasattr(settings, name):
                delattr(settings, name)


def _retryable(exc):
    if isinstance(exc, requests.HTTPError):
        status = getattr(exc.response, "status_code", None)
        return status != 400
    if isinstance(exc, (requests.RequestException, WaterResponseError)):
        return True
    # OSMnx wraps non-JSON responses, including HTTP 200 HTML error pages.
    if type(exc).__module__.startswith("osmnx.") and type(exc).__name__ in {
        "ResponseStatusCodeError", "InsufficientResponseError",
    }:
        return not re.search(r"responded:\s*400\b|No matching features", str(exc), re.IGNORECASE)
    return False


def _summary(exc):
    message = str(exc)
    if re.search(r"<!doctype|<html|<body", message, re.IGNORECASE):
        status = re.search(r"responded:\s*(\d{3})\b", message)
        suffix = f" (HTTP {status.group(1)})" if status else ""
        return "Server returned an HTML error page" + suffix
    return message.partition("\n")[0][:200] or type(exc).__name__


def query_water_with_fallback(osmnx, query):
    """Reuse native queries/cache, trying each configured server at most once."""
    errors = []
    for endpoint in OVERPASS_ENDPOINTS:
        try:
            with _water_server(osmnx, endpoint):
                return query()
        except Exception as exc:
            if not _retryable(exc):
                raise
            summary = _summary(exc)
            errors.append(summary)
            _LOGGER.warning("Water query failed via %s: %s", endpoint, summary)
    raise WaterResponseError(
        f"Water data could not be downloaded from {len(OVERPASS_ENDPOINTS)} map-data servers. "
        "Retry generation to reuse cached data. "
        f"Last error: {errors[-1]}"
    )
