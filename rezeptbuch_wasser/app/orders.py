"""Water orders from the recipe server: a queue like a printer's (0.1.5, W-B).

The recipe server (add-on 1) computes volume and temperature when a dough is
started and sends one order per dough. Orders wait in order of arrival; only
the first one can be started. Starting runs an ordinary dosing run with the
plan computed at that moment (current cold temperature, flow, preflow); the
switch acknowledgement and STOP work as in hand operation. When the run ends
the order is finished and the next one moves up.

States towards the recipe server (``zustand``):
  wartet       queued behind others
  bereit       first in the queue, can be started (``strang`` = first strand)
  laeuft       run in progress (``strang`` = current strand)
  bereit_kalt  warm done, waiting for "switched to cold"
  fertig | gestoppt | fehler | verworfen   finished (kept for a while)
"""

from __future__ import annotations

import re
import threading

from .engine import EngineError
from .mixing import effective_preflow, mix_temperature, warm_temperature

ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,64}")
KEEP_FINISHED_S = 7 * 24 * 3600
RUN_TO_ORDER = {"done": "fertig", "stopped": "gestoppt"}


class OrderError(Exception):
    def __init__(self, status: int, key: str, **params):
        super().__init__(key)
        self.status = status
        self.key = key
        self.params = params


def _text(value, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > 80:
        raise OrderError(400, "order_invalid", field=field)
    return value.strip() or None


def _number(value, field: str, optional: bool = False) -> float | None:
    if value is None and optional:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise OrderError(400, "order_invalid", field=field)
    return float(value)


class Orders:
    def __init__(self, store, engine):
        self.store = store
        self.engine = engine
        self._lock = threading.RLock()

    # ---- range of the device ------------------------------------------------
    def supply_range(self, volume=None) -> dict:
        """What the device can deliver: coldest and warmest water (°C)."""
        cfg = self.store.config()
        mode = cfg["mode"]
        t_cold = cfg["temps"]["cold"]
        out = {"mode": mode, "dosing": mode != "calc_only", "t_min": t_cold, "t_max": t_cold,
               "t_fixed": None, "locked": self.store.locked(), "busy": self.engine.busy,
               "queue": len(self.store.active_orders())}
        if mode == "fixed":
            out["t_min"] = out["t_max"] = out["t_fixed"] = cfg["temps"]["fixed"]
            return out
        strands = self.store.strands()
        t_warm, _ = warm_temperature(cfg, strands["warm"]["flow_lpm"])
        v = volume if isinstance(volume, (int, float)) and not isinstance(volume, bool) and volume > 0 else None
        if v is None:
            out["t_max"] = round(t_warm, 1)
        else:  # all warm: the preflow still arrives cold
            preflow = effective_preflow(strands["warm"], self.engine.minutes_since_warm())
            out["t_max"] = round(mix_temperature(v, v - preflow, t_warm, t_cold), 1)
        return out

    # ---- orders -------------------------------------------------------------
    def submit(self, body: dict) -> tuple[bool, dict]:
        """Put an order at the end of the queue. Same id again = no duplicate."""
        order_id = body.get("id")
        if not isinstance(order_id, str) or not ID_RE.fullmatch(order_id):
            raise OrderError(400, "order_invalid", field="id")
        dough = _text(body.get("teig"), "teig")
        station = _text(body.get("station"), "station")
        volume = _number(body.get("menge_l"), "menge_l")
        target = _number(body.get("temp_c"), "temp_c", optional=True)
        with self._lock:
            existing = self.store.order(order_id)
            if existing:
                return False, self.view(existing)
            cfg = self.store.config()
            if cfg["mode"] == "calc_only":
                raise EngineError("mode_calc_only")
            p = self.engine.preview(volume, None if cfg["mode"] == "fixed" else target)
            if not p["ok"]:
                err = p["errors"][0]
                raise EngineError(err["key"], **err["params"])
            self.store.purge_orders(KEEP_FINISHED_S)
            order = self.store.add_order(order_id, dough, station, volume, target)
        out = self.view(order)
        out["plan"] = p
        return True, out

    def get(self, order_id: str) -> dict:
        order = self.store.order(order_id)
        if not order:
            raise OrderError(404, "order_unknown")
        return self.view(order)

    def queue(self) -> list[dict]:
        return [self.view(o, i + 1) for i, o in enumerate(self.store.active_orders())]

    def step(self, order_id: str, step) -> dict:
        """Button press at the station: ``start`` (first strand) or ``kalt`` (switched)."""
        with self._lock:
            order = self.store.order(order_id)
            if not order:
                raise OrderError(404, "order_unknown")
            view = self.view(order)
            if step == "start":
                if view["zustand"] != "bereit":
                    raise OrderError(409, "order_not_first" if view["zustand"] == "wartet" else "order_state",
                                     state=view["zustand"])
                cfg = self.store.config()
                target = None if cfg["mode"] == "fixed" else order["target_c"]
                # the recipe server has already checked the range, so no question here
                self.engine.start_dose(
                    order["volume_l"], target, confirm=True,
                    on_created=lambda run_id: self.store.update_order(order_id, status="laeuft",
                                                                      run_id=run_id),
                    on_finish=self._finished)
            elif step == "kalt":
                if view["zustand"] != "bereit_kalt" or not self.engine.ack():
                    raise OrderError(409, "order_state", state=view["zustand"])
            else:
                raise OrderError(400, "order_invalid", field="schritt")
        return self.get(order_id)

    def discard(self, order_id: str) -> dict:
        with self._lock:
            order = self.store.order(order_id)
            if not order:
                raise OrderError(404, "order_unknown")
            if order["status"] == "laeuft":
                raise OrderError(409, "order_running")
            if order["status"] == "wartet":
                self.store.update_order(order_id, status="verworfen",
                                        finished_at=self.store.clock())
        return self.get(order_id)

    def _finished(self, run_id: int, status: str, result: dict | None) -> None:
        order = self.store.order_by_run(run_id)
        if not order:
            return
        run = self.store.run(run_id) or {}
        r = result or {}
        summary = {"ist_l": r.get("delivered"), "by_strand": r.get("by_strand"),
                   "t_estimated": r.get("t_estimated"), "measured": r.get("measured"),
                   "deviation_l": r.get("deviation_l"), "run_status": status}
        if status == "stopped":  # 0.1.7 (Michael 07.12.): aborted water does not go into the dough log
            summary["intern_l"] = summary["ist_l"]
            summary["ist_l"] = None
        self.store.update_order(order["id"], status=RUN_TO_ORDER.get(status, "fehler"),
                                message=run.get("message"), result=summary,
                                finished_at=self.store.clock())

    # ---- view ---------------------------------------------------------------
    def view(self, order: dict, place: int | None = None) -> dict:
        status = order["status"]
        out = {"id": order["id"], "teig": order["dough"], "station": order["station"],
               "menge_l": order["volume_l"], "temp_c": order["target_c"], "platz": None,
               "zustand": status, "strang": None, "run_id": order["run_id"],
               "message": order["message"], "progress": None}
        if status == "wartet":
            if place is None:
                ids = [o["id"] for o in self.store.active_orders()]
                place = ids.index(order["id"]) + 1 if order["id"] in ids else None
            out["platz"] = place
            if place == 1:
                out["zustand"] = "bereit"
                out["blockiert"] = self.engine.busy  # hand run in progress
                try:
                    cfg = self.store.config()
                    p = self.engine.preview(order["volume_l"],
                                            None if cfg["mode"] == "fixed" else order["target_c"])
                    out["strang"] = p["parts"][0]["strand"] if p["ok"] and p["parts"] else None
                except Exception:  # noqa: BLE001 – display only
                    out["strang"] = None
        elif status == "laeuft":
            out["platz"] = 1
            st = self.engine.status()
            if st.get("run_id") == order["run_id"]:
                out["zustand"] = "bereit_kalt" if st.get("state") == "need_ack" else "laeuft"
                out["strang"] = st.get("strand")
                out["progress"] = st.get("progress")
        else:
            res = order["result"] or {}
            out["ist_l"] = res.get("ist_l")
            out["result"] = res
        return out
