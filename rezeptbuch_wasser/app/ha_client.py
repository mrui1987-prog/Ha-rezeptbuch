"""Home Assistant over the Supervisor REST API (standard library only).

Reads states and calls services. ``parse_ts`` turns HA timestamps into epoch
seconds; comparisons of "newer than" are always made between two HA
timestamps, never against the add-on's own clock.
"""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Any, Callable

log = logging.getLogger(__name__)

SUPERVISOR_API = "http://supervisor/core/api"
TOKEN_FILES = (
    "/run/s6/container_environment/SUPERVISOR_TOKEN",
    "/var/run/s6/container_environment/SUPERVISOR_TOKEN",
)
TIMEOUT_S = 10


class HAError(RuntimeError):
    pass


def read_token(environ: dict | None = None, files: tuple = TOKEN_FILES) -> str | None:
    env = os.environ if environ is None else environ
    token = env.get("SUPERVISOR_TOKEN")
    if token:
        return token.strip()
    for path in files:
        try:
            with open(path, encoding="utf-8") as handle:
                token = handle.read().strip()
        except OSError:
            continue
        if token:
            return token
    return None


def parse_ts(value) -> float | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def reported_ts(state: dict | None) -> float | None:
    """Time of the latest report, also when the value did not change."""
    if not state:
        return None
    return parse_ts(state.get("last_reported")) or parse_ts(state.get("last_updated"))


def changed_ts(state: dict | None) -> float | None:
    if not state:
        return None
    return parse_ts(state.get("last_changed")) or parse_ts(state.get("last_updated"))


def number(state: dict | None) -> float | None:
    if not state:
        return None
    try:
        value = float(state.get("state"))
    except (TypeError, ValueError):
        return None
    return value if value == value else None  # NaN


class HAClient:
    """Minimal REST client. ``opener`` is replaceable for tests."""

    def __init__(self, base: str = SUPERVISOR_API, token: str | None = None,
                 opener: Callable[..., Any] = urllib.request.urlopen):
        self.base = base.rstrip("/")
        self.token = token if token is not None else read_token()
        self.opener = opener

    def _request(self, method: str, path: str, body: dict | None = None):
        if not self.token:
            raise HAError("SUPERVISOR_TOKEN missing")
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method, headers={
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
        })
        try:
            with self.opener(req, timeout=TIMEOUT_S) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise HAError(f"HTTP {exc.code} {path}") from exc
        except (urllib.error.URLError, OSError) as exc:
            raise HAError(f"{path}: {exc}") from exc
        if not raw:
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError as exc:
            raise HAError(f"{path}: invalid JSON") from exc

    def get_state(self, entity_id: str) -> dict | None:
        return self._request("GET", "/states/" + urllib.parse.quote(entity_id, safe="._"))

    def states(self) -> list[dict]:
        data = self._request("GET", "/states")
        return data if isinstance(data, list) else []

    def entity_meta(self, domains: set[str]) -> dict[str, dict]:
        """Area and device per entity via one template (0.1.1, point 7).

        The REST API has no registry access; the template functions
        ``area_name``/``device_id``/``device_attr`` give the same information."""
        doms = sorted(d for d in domains if d.replace("_", "").isalpha())
        tpl = (
            "{%- set ns = namespace(out=[]) -%}"
            "{%- for s in states if s.domain in " + json.dumps(doms) + " -%}"
            "{%- set d = device_id(s.entity_id) -%}"
            "{%- set ns.out = ns.out + [[s.entity_id, area_name(s.entity_id) or '', d or '',"
            " (device_attr(d, 'name_by_user') or device_attr(d, 'name') or '') if d else '']] -%}"
            "{%- endfor -%}{{ ns.out | tojson }}"
        )
        data = self._request("POST", "/template", {"template": tpl})
        out: dict[str, dict] = {}
        if isinstance(data, list):
            for row in data:
                if isinstance(row, list) and len(row) == 4:
                    out[row[0]] = {"area": row[1], "device_id": row[2], "device": row[3]}
        return out

    def call_service(self, domain: str, service: str, data: dict) -> None:
        log.info("Dienst %s.%s %s", domain, service, json.dumps(data, ensure_ascii=False))
        self._request("POST", f"/services/{domain}/{service}", data)
