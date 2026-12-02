"""HTTP zum Wasser-Add-on (Add-on 4, Schnittstelle 0.1.5, docs/konzept-wasser-anbindung.md 5).

Adresse: Option ``water_url`` oder aus dem eigenen Rechnernamen (``…-rezeptbuch`` → ``…-rezeptbuch-wasser``),
Port 8101, nur im internen HA-Netz. Add-on 1 hängt nicht vom Wasser-Add-on ab: antwortet es nicht, wird das
Wasser von Hand gewogen (Michael 01.12.2026, 14:05).
"""

from __future__ import annotations

import json
import os
import socket
import urllib.error
import urllib.parse
import urllib.request

from ..settings import load_options

PORT = 8101
TIMEOUT_S = 2.5


class WaterUnavailable(Exception):
    """Keine Antwort (Netz, Zeitüberschreitung, Serverfehler)."""


class WaterRefused(Exception):
    """Das Add-on lehnt ab (400, 404, 409) – mit Schlüssel und Text aus ``{"error": {…}}``."""

    def __init__(self, status: int, key: str | None, text: str | None):
        super().__init__(text or key or str(status))
        self.status = status
        self.key = key
        self.text = text


def water_url() -> str:
    url = (load_options().get("water_url") or os.environ.get("REZEPTBUCH_WATER_URL") or "").strip()
    if url:
        return url.rstrip("/")
    return f"http://{socket.gethostname()}-wasser:{PORT}"


def panel_path() -> str:
    """Pfad der Wasserstation in der HA-Oberfläche (Ingress-Panel), z. B. ``/hassio/ingress/ebca0349_rezeptbuch_wasser``."""
    path = (load_options().get("water_panel") or os.environ.get("REZEPTBUCH_WATER_PANEL") or "").strip()
    if path:
        return path
    host = socket.gethostname()                     # z. B. ebca0349-rezeptbuch
    prefix = host[:-len("-rezeptbuch")] if host.endswith("-rezeptbuch") else host.split("-", 1)[0]
    return f"/hassio/ingress/{prefix}_rezeptbuch_wasser"


class WaterClient:
    """Dünne Hülle um die Auftrags-API; in Tests durch eine Attrappe mit denselben Methoden ersetzt."""

    def __init__(self, base: str | None = None, timeout: float = TIMEOUT_S) -> None:
        self._base = base
        self.timeout = timeout

    @property
    def base(self) -> str:
        return self._base or water_url()

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"} if data else {})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as res:  # noqa: S310 – internes Add-on-Netz
                return json.loads(res.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as exc:
            if exc.code >= 500:
                raise WaterUnavailable(f"HTTP {exc.code}") from None
            try:
                err = (json.loads(exc.read().decode("utf-8")) or {}).get("error") or {}
            except (ValueError, OSError):
                err = {}
            raise WaterRefused(exc.code, err.get("key"), err.get("text")) from None
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise WaterUnavailable(str(exc)[:200]) from None

    def supply_range(self, volume_l: float) -> dict:
        return self._call("GET", "/api/lieferbereich?menge_l=" + urllib.parse.quote(f"{volume_l:.2f}"))

    def submit(self, order: dict) -> dict:
        return self._call("POST", "/api/auftrag", order)

    def get(self, order_id: str) -> dict:
        return self._call("GET", "/api/auftrag/" + urllib.parse.quote(order_id))

    def step(self, order_id: str, step: str) -> dict:
        return self._call("POST", f"/api/auftrag/{urllib.parse.quote(order_id)}/weiter", {"schritt": step})

    def discard(self, order_id: str) -> dict:
        return self._call("POST", f"/api/auftrag/{urllib.parse.quote(order_id)}/verwerfen", {})
