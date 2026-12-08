"""HTTP interface behind Home Assistant Ingress (standard library only).

Only the Ingress gateway (172.30.32.2) and the container itself may connect;
the add-on has no open port. All answers are JSON except the page itself.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import __version__, i18n
from .config import (STRANDS, SECONDS_PLACEHOLDER, ConfigError, export_document,
                     parse_import)
from .engine import EngineError
from .ha_client import HAError
from .orders import OrderError

log = logging.getLogger(__name__)

PORT = 8101
INGRESS_PEERS = {"172.30.32.2", "127.0.0.1", "::1"}
# 0.1.5: the recipe server (add-on 1) calls the order API over the internal
# Home Assistant network (hostname ebca0349-rezeptbuch-wasser, port 8101).
ADDON_NET = ipaddress.ip_network("172.30.32.0/23")
ORDER_PATHS = re.compile(r"/api/(lieferbereich|auftrag|auftraege|auftrag/[^/]+(/weiter|/verwerfen)?)")
STATIC = Path(__file__).resolve().parent / "static"
STATIC_FILES = {"app.js": "text/javascript; charset=utf-8",
                "style.css": "text/css; charset=utf-8"}
MAX_BODY = 1_000_000
HCU_PATH = "/hmip/device/control/setWateringSwitchStateWithTime"
ENTITY_DOMAINS = {"valve", "switch", "sensor", "binary_sensor"}


class HttpError(Exception):
    def __init__(self, status: int, key: str, **params):
        super().__init__(key)
        self.status = status
        self.key = key
        self.params = params


def hcu_timer_for(state: dict | None) -> dict | None:
    """Timer command for a HmIP watering actuator from the valve's attributes."""
    attrs = (state or {}).get("attributes") or {}
    device_id, channel = attrs.get("device_id"), attrs.get("channel_index")
    if not isinstance(device_id, str) or not device_id or not isinstance(channel, int):
        return None
    return {"service": "hcu_integration.send_api_command",
            "data": {"path": HCU_PATH,
                     "body": {"deviceId": device_id, "channelIndex": channel,
                              "wateringActive": True, "wateringTime": SECONDS_PLACEHOLDER}}}


class App:
    def __init__(self, store, engine, ha, lang: str = "de", peers: set | None = INGRESS_PEERS,
                 orders=None, addon_net=ADDON_NET):
        self.store = store
        self.engine = engine
        self.ha = ha
        self.orders = orders
        self.addon_net = addon_net
        self.lang = lang if lang in i18n.LANGS else "de"
        self.peers = peers

    # ---- routes -------------------------------------------------------------
    def handle(self, method: str, path: str, query: dict, body) -> tuple[int, object]:
        if method == "GET" and path == "/api/info":
            cfg = self.store.config()
            return 200, {"version": __version__, "lang": self.lang,
                         "configured": self.store.configured(), "mode": cfg["mode"]}
        if method == "GET" and path == "/api/i18n":
            return 200, i18n.table(self.lang)
        if method == "GET" and path == "/api/status":
            return 200, self.engine.status()
        if method == "GET" and path == "/api/config":
            return 200, {"config": self.store.config(), "strands": self.store.strands(),
                         "configured": self.store.configured(),
                         "measured": self.store.measured_counts()}
        if method == "PUT" and path == "/api/config":
            self._idle()
            cfg = self.store.save_config(self._obj(body).get("config"))
            return 200, {"config": cfg}
        m = re.fullmatch(r"/api/strands/(\w+)", path)
        if m and method == "PUT":
            self._idle()
            name = self._strand(m.group(1))
            return 200, {"strand": self.store.save_strand(name, self._obj(body))}
        if method == "PUT" and path == "/api/temps":
            # 0.1.1: temperatures can be corrected at any time (also during a run:
            # a running run keeps the values it was planned with)
            b = self._obj(body)
            values = {k: b[k] for k in ("cold", "fixed", "warm_measured") if k in b}
            cfg = self.store.save_temps(values)
            return 200, {"config": cfg}
        m = re.fullmatch(r"/api/runs/(\d+)/measure", path)
        if m and method == "POST":
            b = self._obj(body)
            return 200, self.engine.measure_run(int(m.group(1)), b.get("kg"), b.get("temp_c"))
        m = re.fullmatch(r"/api/strands/(\w+)/reset", path)
        if m and method == "POST":
            self._idle()
            self.store.reset_calibration(self._strand(m.group(1)))
            return 200, {"strands": self.store.strands()}
        if method == "GET" and path == "/api/config/export":
            strands = self.store.strands()
            return 200, export_document(self.store.config(), strands)
        if method == "POST" and path == "/api/config/import":
            self._idle()
            cfg, strands = parse_import(body)
            self.store.save_config(cfg)
            for name, values in strands.items():
                self.store.save_strand(name, values)
            return 200, {"config": cfg, "strands": self.store.strands()}
        if method == "GET" and path == "/api/entities":
            return 200, {"entities": self._entities(query)}
        if method == "GET" and path == "/api/hcu_timer":
            valve = (query.get("valve") or [""])[0]
            timer = hcu_timer_for(self.ha.get_state(valve)) if valve else None
            if not timer:
                raise HttpError(404, "timer_hcu_missing")
            return 200, {"timer": timer}
        if method == "POST" and path == "/api/plan":
            b = self._obj(body)
            return 200, self.engine.preview(b.get("volume"), b.get("target"))
        if method == "POST" and path == "/api/run":
            b = self._obj(body)
            run_id = self.engine.start_dose(b.get("volume"), b.get("target"),
                                            confirm=b.get("confirm") is True)
            return 202, {"run_id": run_id}
        if method == "POST" and path == "/api/probe":
            b = self._obj(body)
            return 202, {"run_id": self.engine.start_probe(b.get("strand"), b.get("seconds"))}
        if method == "POST" and path == "/api/stop":
            return 200, {"stopping": self.engine.stop()}
        if method == "POST" and path == "/api/ack":
            return 200, {"acknowledged": self.engine.ack()}
        if method == "POST" and path == "/api/decide":  # 0.1.7: after STOPP
            b = self._obj(body)
            return 200, {"accepted": self.engine.decide(b.get("action"))}
        if method == "POST" and path == "/api/unlock":
            self.engine.unlock()
            return 200, {"locked": False}
        if method == "GET" and path == "/api/runs":
            try:
                limit = max(1, min(500, int((query.get("limit") or ["50"])[0])))
            except ValueError:
                limit = 50
            return 200, {"runs": self.store.runs(limit)}
        m = re.fullmatch(r"/api/steps/(\d+)/manual", path)
        if m and method == "POST":
            return 200, self.engine.set_manual_value(int(m.group(1)), self._obj(body).get("kg"))
        if method == "POST" and path == "/api/manual":
            b = self._obj(body)
            run_id = self.engine.manual_calibration(b.get("strand"), b.get("seconds"), b.get("kg"))
            return 200, {"run_id": run_id, "strands": self.store.strands()}
        if self.orders is not None and path.startswith("/api/") and ORDER_PATHS.fullmatch(path):
            return self._order_route(method, path, query, body)
        raise HttpError(404, "not_found")

    def peer_allowed(self, ip: str, path: str) -> bool:
        """Ingress for everything; the add-on network only for the order API (0.1.5)."""
        if self.peers is None or ip in self.peers:
            return True
        if self.addon_net is None or not ORDER_PATHS.fullmatch(path):
            return False
        try:
            return ipaddress.ip_address(ip) in self.addon_net
        except ValueError:
            return False

    # ---- 0.1.5: water orders from the recipe server ------------------------
    def _order_route(self, method: str, path: str, query: dict, body) -> tuple[int, object]:
        if method == "GET" and path == "/api/lieferbereich":
            raw = (query.get("menge_l") or [""])[0]
            try:
                volume = float(raw.replace(",", ".")) if raw else None
            except ValueError:
                raise HttpError(400, "order_invalid", field="menge_l")
            return 200, self.orders.supply_range(volume)
        if method == "GET" and path == "/api/auftraege":
            return 200, {"auftraege": self.orders.queue()}
        if method == "POST" and path == "/api/auftrag":
            new, order = self.orders.submit(self._obj(body))
            return (201 if new else 200), order
        m = re.fullmatch(r"/api/auftrag/([^/]+)(/weiter|/verwerfen)?", path)
        if m and method == "GET" and not m.group(2):
            return 200, self.orders.get(m.group(1))
        if m and method == "POST" and m.group(2) == "/weiter":
            return 200, self.orders.step(m.group(1), self._obj(body).get("schritt"))
        if m and method == "POST" and m.group(2) == "/verwerfen":
            return 200, self.orders.discard(m.group(1))
        raise HttpError(404, "not_found")

    def _idle(self) -> None:
        if self.engine.busy:
            raise HttpError(409, "busy")

    @staticmethod
    def _obj(body) -> dict:
        if not isinstance(body, dict):
            raise HttpError(400, "bad_request")
        return body

    @staticmethod
    def _strand(name: str) -> str:
        if name not in STRANDS:
            raise HttpError(404, "config_strand", field=name)
        return name

    def _entities(self, query: dict) -> list[dict]:
        wanted = {d for d in ",".join(query.get("domain") or []).split(",") if d} or ENTITY_DOMAINS
        wanted &= ENTITY_DOMAINS
        try:
            meta = self.ha.entity_meta(wanted)
        except (HAError, AttributeError):
            meta = {}
        out = []
        for st in self.ha.states():
            eid = st.get("entity_id", "")
            if eid.split(".", 1)[0] not in wanted:
                continue
            attrs = st.get("attributes") or {}
            out.append({"entity_id": eid, "name": attrs.get("friendly_name") or eid,
                        "state": st.get("state"), "unit": attrs.get("unit_of_measurement"),
                        "area": (meta.get(eid) or {}).get("area") or "",
                        "device": (meta.get(eid) or {}).get("device") or "",
                        "device_id": (meta.get(eid) or {}).get("device_id") or "",
                        "hcu": hcu_timer_for(st) is not None
                        and attrs.get("functional_channel_type") == "WATERING_ACTUATOR_CHANNEL"})
        return sorted(out, key=lambda e: e["entity_id"])


class Handler(BaseHTTPRequestHandler):
    server_version = "rezeptbuch_wasser/" + __version__
    app: App  # set by make_server

    def log_message(self, fmt, *args):  # route to logging, debug level
        log.debug("%s %s", self.address_string(), fmt % args)

    def _send(self, status: int, payload, content_type="application/json; charset=utf-8",
              extra: dict | None = None):
        data = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _error(self, status: int, key: str, **params):
        self._send(status, {"error": {"key": key, "params": params,
                                      "text": i18n.t(key, self.app.lang, **params)}})

    def _dispatch(self, method: str):
        url = urlsplit(self.path)
        path = url.path
        if not self.app.peer_allowed(self.client_address[0], path):
            self._error(403, "bad_request")
            return
        if method == "GET" and path in ("/", "/index.html"):
            self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
            return
        if method == "GET" and path.startswith("/static/"):
            name = path[len("/static/"):]
            if name not in STATIC_FILES:
                self._error(404, "not_found")
                return
            self._send(200, (STATIC / name).read_bytes(), STATIC_FILES[name])
            return
        body = None
        if method in ("POST", "PUT"):
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if length < 0 or length > MAX_BODY:
                self._error(413 if length > 0 else 400, "bad_request")
                return
            raw = self.rfile.read(length) if length else b""
            try:
                body = json.loads(raw.decode("utf-8")) if raw else {}
            except (UnicodeDecodeError, ValueError):
                self._error(400, "bad_request")
                return
        try:
            status, payload = self.app.handle(method, path, parse_qs(url.query), body)
        except (HttpError, OrderError) as exc:
            self._error(exc.status, exc.key, **exc.params)
            return
        except EngineError as exc:
            self._error(409 if exc.key in ("busy", "locked") else 400, exc.key, **exc.params)
            return
        except ConfigError as exc:
            self._error(400, exc.key, field=exc.field)
            return
        except Exception:  # noqa: BLE001
            log.exception("Fehler bei %s %s", method, path)
            self._error(500, "internal_error")
            return
        extra = None
        if path == "/api/config/export":
            extra = {"Content-Disposition": 'attachment; filename="wasserdosierung-konfiguration.json"'}
        self._send(status, payload, extra=extra)

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")


def make_server(app: App, host: str = "0.0.0.0", port: int = PORT) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"app": app})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server
