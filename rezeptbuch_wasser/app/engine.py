"""Run control: one state machine, one run at a time.

One *step* = one opening of the valve (konzept sections 4–6, 8):

1. remember the total counter (value + time of report) and the valve state,
2. send "open for t seconds" (device timer) – without a timer the engine
   closes itself at t,
3. wait for the close report until t + max(5 % of t, 10 s); otherwise
   emergency close via Home Assistant (repeated), notification, no calibration,
4. measuring pause: only a counter report *newer than the close report*
   counts; none until the time limit → "no reading"; counter unchanged →
   "no water", abort.

The flow is computed from the commanded time (WD-7). A dosing run is two-stage
(stage 1 ≈ 80 %, pause, flow anew, stage 2 with the rest), small amounts in one
stage; with hand switching warm runs first in one stage, the switch pause with
acknowledgement is the measuring pause, then cold in two stages (WD-4).

Clock, Home Assistant and the way runs are started are injectable, so the tests
run against a simulated Home Assistant without real service calls.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable

from . import i18n
from .device import Device
from .ha_client import HAError, number, reported_ts
from .learn import counter_suggestion, temperature_suggestions
from .mixing import effective_preflow, litres_for, msg, plan, seconds_for, warm_temperature

log = logging.getLogger(__name__)

MIN_REST_L = 0.05     # below this no second stage is opened
STOP_WAIT_S = 15.0   # 0.1.7: after STOPP wait at most this long for the counter
MIN_STEP_S = 1.0      # shortest commanded opening
NOTIFICATION_ID = "rezeptbuch_wasser"


class EngineError(Exception):
    def __init__(self, key: str, **params):
        super().__init__(key)
        self.key = key
        self.params = params


class _Abort(Exception):
    def __init__(self, status: str, key: str, **params):
        super().__init__(key)
        self.status = status
        self.key = key
        self.params = params


class RealClock:
    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


def _thread(fn: Callable[[], None]) -> None:
    threading.Thread(target=fn, name="wasser-run", daemon=True).start()


class Engine:
    def __init__(self, store, ha, clock=None, spawn: Callable | None = None,
                 lang: str = "de"):
        self.store = store
        self.ha = ha
        self.clock = clock or RealClock()
        self.spawn = spawn or _thread
        self.lang = lang
        self._lock = threading.Lock()
        self._busy = False
        self._stop = threading.Event()
        self._ack = threading.Event()
        self._decide = threading.Event()   # 0.1.7: answer after STOPP
        self._decision: str | None = None
        self._resumable = False            # 0.1.7: dosing runs may continue after STOPP
        self._status: dict = {"state": "idle"}
        self._last: dict | None = None

    # ---- public API ---------------------------------------------------------
    @property
    def busy(self) -> bool:
        return self._busy

    def status(self) -> dict:
        with self._lock:
            out = dict(self._status)
        out["busy"] = self._busy
        out["locked"] = self.store.locked()
        out["last"] = self._last
        if self._busy and out.get("run_id"):
            try:
                out["progress"] = self._progress(out)
            except Exception:  # display only – never break the status
                log.exception("Fortschritt nicht berechenbar")
        out.pop("t0_mono", None)
        return out

    def _progress(self, st: dict) -> dict | None:
        """0.1.4: litres per strand for the bars – measured steps plus an estimate
        for the open step (the counter reports only at the start and after closing)."""
        run = self.store.run(st["run_id"])
        if not run:
            return None
        strands = self.store.strands()
        done: dict[str, float] = {}
        for s in run["steps"]:
            cal = strands.get(s["strand"])
            got = s["litres"] if s["litres"] is not None else (litres_for(cal, s["cmd_s"]) if cal else 0.0)
            done[s["strand"]] = done.get(s["strand"], 0.0) + got
        target: dict[str, float] = {}
        plan_ = run.get("plan") or {}
        if run["kind"] == "probe":
            cal = strands.get(plan_.get("strand"))
            if cal:
                target[plan_["strand"]] = litres_for(cal, plan_.get("seconds") or 0)
        else:
            for part in plan_.get("parts") or []:
                target[part["strand"]] = part["litres"]
            if "cold" in target and "warm" in done and run.get("volume_l") and st.get("strand") == "cold":
                target["cold"] = max(0.0, run["volume_l"] - done["warm"])  # rest after the measured warm
        est = dict(done)
        cur = st.get("strand")
        stored = any(s["idx"] == st.get("step") for s in run["steps"])
        if cur in strands and not stored:
            if st.get("state") == "open" and st.get("t0_mono") is not None:
                elapsed = min(self.clock.monotonic() - st["t0_mono"], st.get("seconds") or 0)
            elif st.get("state") in ("pause", "need_ack", "stopped"):
                elapsed = st.get("seconds") or 0   # closed, counter value not yet in
            else:
                elapsed = 0
            est[cur] = est.get(cur, 0.0) + litres_for(strands[cur], elapsed)
        names = list(dict.fromkeys(list(target) + list(est)))
        out = {"kind": run["kind"], "volume": run.get("volume_l"), "target_c": run.get("target_c"),
               "strands": {n: {"target": round(target.get(n, 0.0), 3),
                               "done": round(done.get(n, 0.0), 3),
                               "est": round(est.get(n, 0.0), 3)} for n in names}}
        out["total"] = {"target": round(run.get("volume_l") or sum(target.values()), 3),
                        "done": round(sum(done.values()), 3), "est": round(sum(est.values()), 3)}
        return out

    def stop(self) -> bool:
        if not self._busy:
            return False
        with self._lock:
            asking = self._status.get("state") == "stopped"
        if asking:  # 0.1.7: STOPP again while asking = abort
            return self.decide("abort")
        self._stop.set()
        return True

    def decide(self, action: str) -> bool:
        """0.1.7 (Michael 07.12.): answer after STOPP – ``continue`` or ``abort``."""
        if action not in ("continue", "abort"):
            raise EngineError("action_invalid")
        with self._lock:
            st = self._status
            if st.get("state") != "stopped":
                return False
            if action == "continue" and not st.get("can_resume"):
                return False
            self._decision = action
        self._decide.set()
        return True

    def ack(self) -> bool:
        with self._lock:
            waiting = self._status.get("state") == "need_ack"
        if waiting:
            self._ack.set()
        return waiting

    def unlock(self) -> None:
        self.store.set_locked(False)

    def minutes_since_warm(self) -> float | None:
        """Minutes since the last opening, if it was warm; None = pipe cold (0.1.1)."""
        last = self.store.last_opening()
        if not last or last["strand"] != "warm":
            return None
        return max(0.0, (self.store.clock() - last["created_at"]) / 60.0)

    def _plan(self, cfg: dict, volume, target) -> dict:
        return plan(cfg, self.store.strands(), volume, target, self.store.measured_counts(),
                    self.minutes_since_warm())

    def preview(self, volume, target) -> dict:
        return self._plan(self.store.config(), volume, target)

    def start_dose(self, volume, target=None, confirm: bool = False,
                   on_created: Callable[[int], None] | None = None,
                   on_finish: Callable[[int, str, dict | None], None] | None = None) -> int:
        """Start a dosing run. 0.1.5: ``on_created(run_id)`` is called before the run
        starts, ``on_finish(run_id, status, result)`` after it ended (order queue)."""
        cfg = self.store.config()
        if cfg["mode"] == "calc_only":
            raise EngineError("mode_calc_only")
        p = self._plan(cfg, volume, target)
        if not p["ok"]:
            err = p["errors"][0]
            raise EngineError(err["key"], **err["params"])
        if p["needs_confirm"] and not confirm:
            raise EngineError("confirm_required")
        self._claim(cfg)
        try:
            run_id = self.store.create_run("dose", cfg["mode"], volume, target, p)
            if on_created:
                on_created(run_id)
        except Exception:
            with self._lock:
                self._busy = False
                self._status = {"state": "idle"}
            raise
        self.spawn(lambda: self._guard(run_id, lambda: self._dose(run_id, cfg, p), on_finish))
        return run_id

    def start_probe(self, strand: str, seconds) -> int:
        cfg = self.store.config()
        if cfg["mode"] == "calc_only":
            raise EngineError("mode_calc_only")
        allowed = ("fixed",) if cfg["mode"] == "fixed" else ("cold", "warm")
        if strand not in allowed:
            raise EngineError("strand_invalid", strand=strand)
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or seconds < MIN_STEP_S:
            raise EngineError("seconds_invalid", min=MIN_STEP_S)
        cal = self.store.strands()[strand]
        limit = cfg["limits"]["max_volume_l"]
        if litres_for(cal, seconds) > limit:
            raise EngineError("probe_too_long", max=limit,
                              seconds=round(seconds_for(cal, limit), 1))
        self._claim(cfg)
        strands = self.store.strands()
        minutes = self.minutes_since_warm()
        ctx = {"strand": strand, "seconds": seconds, "t_cold": cfg["temps"]["cold"],
               "minutes_since_warm": minutes}
        if strand == "warm":
            ctx["t_warm"] = warm_temperature(cfg, strands["warm"]["flow_lpm"])[0]
            ctx["preflow"] = round(effective_preflow(strands["warm"], minutes), 3)
        run_id = self.store.create_run("probe", cfg["mode"], None, None, ctx)
        self.spawn(lambda: self._guard(run_id, lambda: self._probe(run_id, cfg, strand, seconds)))
        return run_id

    def manual_calibration(self, strand: str, seconds, kg) -> int:
        """Hand value without valve ("Nur Berechnung"): tap open for ``seconds``, ``kg`` weighed."""
        cfg = self.store.config()
        if strand not in ("cold", "warm", "fixed"):
            raise EngineError("strand_invalid", strand=strand)
        for value in (seconds, kg):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
                raise EngineError("manual_invalid")
        cal = self.store.strands()[strand]
        run_id = self.store.create_run("manual", cfg["mode"], kg, None,
                                       {"strand": strand, "seconds": seconds})
        net = seconds - cal["dead_s"]
        flow = (kg + cal["offset_l"]) / net * 60.0 if net > 0.5 else None
        valid = int(flow is not None and kg >= cfg["limits"]["cup_hint_l"])
        self.store.add_step(run_id, idx=0, strand=strand, cmd_s=float(seconds), litres=float(kg),
                            manual_kg=float(kg), flow_lpm=flow, closure="manual",
                            flag=None if valid else "small", valid=valid)
        if valid:
            self.store.recalc_flow(strand, cfg["limits"]["avg_runs"])
        self.store.finish_run(run_id, "done", None, {"litres": kg, "flow_lpm": flow})
        return run_id

    def set_manual_value(self, step_id: int, kg) -> dict:
        """Hand value (scale) for a step; > outlier % deviation → not calibrated."""
        if isinstance(kg, bool) or not isinstance(kg, (int, float)) or kg <= 0:
            raise EngineError("manual_invalid")
        step = self.store.step(step_id)
        if not step:
            raise EngineError("step_unknown")
        cfg = self.store.config()
        changes = {"manual_kg": float(kg)}
        deviation = None
        if step["litres"] is not None and step["closure"] != "manual":
            deviation = (step["litres"] - kg) / kg * 100.0
            if abs(deviation) > cfg["limits"]["outlier_pct"]:
                changes["flag"] = "outlier"
                changes["valid"] = 0
            elif step["flag"] == "outlier":
                changes["flag"] = None
                changes["valid"] = int(step["closure"] == "timer"
                                       and step["litres"] >= cfg["limits"]["cup_hint_l"]
                                       and step["flow_lpm"] is not None)
        self.store.update_step(step_id, **changes)
        self.store.recalc_flow(step["strand"], cfg["limits"]["avg_runs"])
        return {"deviation_pct": deviation, "outlier": changes.get("flag") == "outlier"}

    def measure_run(self, run_id: int, kg=None, temp_c=None) -> dict:
        """Measurement after a run (0.1.1): scale kg and/or stirred bucket temperature.

        Stores both on the run, enters kg as hand value of a single opening and
        returns suggestions (factor/offset, preflow, temperatures) – nothing is
        applied without the user's confirmation."""
        for value in (kg, temp_c):
            if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))):
                raise EngineError("manual_invalid")
        if kg is None and temp_c is None:
            raise EngineError("manual_invalid")
        if kg is not None and kg <= 0:
            raise EngineError("manual_invalid")
        if temp_c is not None and not 0.0 <= temp_c <= 95.0:
            raise EngineError("temp_invalid")
        run = self.store.run(run_id)
        if not run:
            raise EngineError("step_unknown")
        if run["status"] == "running":
            raise EngineError("busy")
        cfg = self.store.config()
        strands = self.store.strands()
        self.store.set_run_measure(run_id, kg, temp_c)
        steps = [s for s in run["steps"] if s["closure"] != "manual"]
        out: dict = {"run_id": run_id, "suggestions": [], "deviation_l": None, "deviation_pct": None}
        delivered = sum(s["litres"] or 0.0 for s in run["steps"])
        if kg is not None and delivered > 0:
            out["deviation_l"] = round(delivered - kg, 3)
            out["deviation_pct"] = round((delivered - kg) / kg * 100.0, 1)
        if kg is not None and len(steps) == 1 and steps[0]["litres"] is not None:
            res = self.set_manual_value(steps[0]["id"], kg)
            out["outlier"] = res["outlier"]
            strand = steps[0]["strand"]
            sug = counter_suggestion(strand, strands[strand], self.store.weighed_points(strand))
            if sug:
                sug["params"]["strand"] = i18n.t("strand_" + strand, self.lang)
                out["suggestions"].append(sug)
        if temp_c is not None:
            ctx = dict(run["plan"] or {})
            total = kg if kg is not None else delivered
            if run["kind"] == "probe":
                warm = total if ctx.get("strand") == "warm" else None
            else:
                by = (run["result"] or {}).get("by_strand") or {}
                ratio = (kg / delivered) if (kg is not None and delivered > 0) else 1.0
                warm = by.get("warm", 0.0) * ratio if "warm" in by else None
                ctx.setdefault("strand", "fixed" if run["mode"] == "fixed" else None)
            out["suggestions"] += temperature_suggestions(run["kind"], ctx, cfg, strands,
                                                          total or 0.0, warm, float(temp_c))
            if ctx.get("t_expected") is not None:
                out["t_expected"] = round(ctx["t_expected"], 1)
            res = run["result"] or {}
            if res.get("t_estimated") is not None:
                out["t_expected"] = res["t_estimated"]
            if out.get("t_expected") is not None:
                out["t_deviation"] = round(temp_c - out["t_expected"], 1)
        return out

    # ---- internals: claim / guard -------------------------------------------
    def _claim(self, cfg: dict) -> None:
        with self._lock:
            if self._busy:
                raise EngineError("busy")
            self._busy = True
            self._status = {"state": "starting"}
        try:
            self._precheck(cfg)  # outside the lock: HA calls may take a while
        except Exception:
            with self._lock:
                self._busy = False
                self._status = {"state": "idle"}
            raise
        self._stop.clear()
        self._ack.clear()

    def _precheck(self, cfg: dict) -> None:
        if self.store.locked():
            raise EngineError("locked")
        dev = cfg["device"]
        try:
            if dev["connection"]:
                st = self.ha.get_state(dev["connection"])
                if not st or st.get("state") != "on":
                    raise EngineError("device_unreachable")
            if dev["duty_cycle"]:
                st = self.ha.get_state(dev["duty_cycle"])
                if st and st.get("state") == "on":
                    raise EngineError("duty_cycle")
            if number(self.ha.get_state(dev["counter"])) is None:
                raise EngineError("counter_unavailable")
            state, _ = Device(self.ha, dev).state()
        except HAError as exc:
            raise EngineError("ha_error", detail=str(exc)) from exc
        if state == "open":
            raise EngineError("valve_open")
        if state == "unknown":
            raise EngineError("valve_unknown")

    def _guard(self, run_id: int, fn: Callable[[], dict],
               on_finish: Callable[[int, str, dict | None], None] | None = None) -> None:
        try:
            result = fn() or {}
            self.store.finish_run(run_id, "done", None, result)
            self._last = {"run_id": run_id, "status": "done", "message": None, "result": result}
        except _Abort as exc:
            self.store.finish_run(run_id, exc.status, exc.key, getattr(exc, "result", None))
            self._last = {"run_id": run_id, "status": exc.status,
                          "message": msg(exc.key, **exc.params),
                          "result": getattr(exc, "result", None)}
        except Exception:  # noqa: BLE001 – never leave a valve open on a bug
            log.exception("Lauf %s abgebrochen", run_id)
            try:
                Device(self.ha, self.store.config()["device"]).close()
            except Exception:  # noqa: BLE001
                log.exception("Schließen nach Fehler fehlgeschlagen")
            self.store.finish_run(run_id, "error", "internal_error")
            self._last = {"run_id": run_id, "status": "error", "message": msg("internal_error")}
        finally:
            with self._lock:
                self._status = {"state": "idle"}
                self._busy = False
                self._stop.clear()
                self._ack.clear()
                self._decide.clear()
                self._decision = None
                self._resumable = False
            if on_finish:
                last = self._last or {}
                try:
                    on_finish(run_id, last.get("status", "error"), last.get("result"))
                except Exception:  # noqa: BLE001 – the queue must never break a run
                    log.exception("Auftrag zu Lauf %s nicht abschließbar", run_id)

    def _set(self, **status) -> None:
        with self._lock:
            self._status = status

    def _notify(self, key: str, **params) -> None:
        try:
            self.ha.call_service("persistent_notification", "create", {
                "notification_id": NOTIFICATION_ID,
                "title": i18n.t("notify_title", self.lang),
                "message": i18n.t(key, self.lang, **params),
            })
        except HAError:
            log.exception("Benachrichtigung fehlgeschlagen")

    # ---- one step -----------------------------------------------------------
    def _step(self, run_id: int, idx: int, strand: str, seconds: float, cfg: dict,
              pause_min: float = 0.0, wait_ack: bool = False) -> dict:
        """Open once, close (timer, own close or emergency), measure. Returns the step."""
        limits = cfg["limits"]
        dev = Device(self.ha, cfg["device"])
        cal = self.store.strands()[strand]
        if self._stop.is_set():
            raise _Abort("stopped", "stopped")
        if self.store.locked():
            raise _Abort("locked", "locked")
        cmd = round(max(seconds, MIN_STEP_S), 1)
        poll = limits["poll_s"]
        try:
            counter0 = self.ha.get_state(cfg["device"]["counter"])
            valve_state, valve_ts0 = dev.state()
        except HAError as exc:
            raise _Abort("error", "ha_error", detail=str(exc)) from exc
        z0 = number(counter0)
        z0_ts = reported_ts(counter0)
        if z0 is None:
            raise _Abort("error", "counter_unavailable")
        if valve_state == "open":
            raise _Abort("error", "valve_open")

        self._set(state="open", run_id=run_id, step=idx, strand=strand, seconds=cmd,
                  t0=time.time(), t0_mono=self.clock.monotonic())
        try:
            dev.open_for(cmd)
        except HAError as exc:
            log.error("Öffnen fehlgeschlagen: %s", exc)
            self._force_close(dev, limits)
            self._notify("notify_open_failed")
            raise _Abort("error", "ha_error", detail=str(exc)) from exc
        start = self.clock.monotonic()
        deadline = start + cmd + max(cmd * limits["buffer_pct"] / 100.0, limits["buffer_min_s"])
        closure = "timer"
        close_failed = False
        own_close_sent = False
        open_ts = close_ts = None
        open_s = None
        while True:
            now = self.clock.monotonic()
            if self._stop.is_set():
                closure = "stop"
                open_s = now - start
                ok, close_ts = self._force_close(dev, limits)
                if not ok:
                    close_failed = True
                    self._notify("notify_close_failed")
                    closure = "emergency"
                break
            if not dev.has_timer and not own_close_sent and now - start >= cmd:
                own_close_sent = True
                try:
                    dev.close()
                except HAError:
                    log.exception("Schließen zur Sollzeit fehlgeschlagen")
            try:
                state, ts = dev.state()
            except HAError:
                state, ts = "unknown", None
            if state == "open" and ts is not None and (valve_ts0 is None or ts > valve_ts0):
                open_ts = open_ts or ts
            if state == "closed" and ts is not None and (valve_ts0 is None or ts > valve_ts0):
                close_ts = ts
                break
            if now >= deadline:
                closure = "emergency"
                log.warning("Keine Schließmeldung bis %.1f s – Notschluss", deadline - start)
                ok, close_ts = self._force_close(dev, limits)
                close_failed = not ok
                self._notify("notify_emergency" if ok else "notify_close_failed",
                             seconds=cmd)
                break
            self.clock.sleep(poll)

        # measuring pause
        if closure == "stop":  # 0.1.7: ask at once (answer is read after the counter value)
            self._ask_state(run_id, idx, strand, open_s or 0.0, measuring=True,
                            can_resume=self._resumable)
        else:
            self._set(state="need_ack" if wait_ack else "pause", run_id=run_id, step=idx, strand=strand,
                      seconds=cmd, message=msg("switch_to_cold") if wait_ack else None)
        ref_ts = close_ts if close_ts is not None else z0_ts
        pause_start = self.clock.monotonic()
        z1 = z1_ts = None
        reopened = close_failed  # already reported, do not repeat every poll
        while True:
            now = self.clock.monotonic()
            elapsed = now - pause_start
            if z1 is None and elapsed <= limits["pause_timeout_s"]:
                try:
                    st = self.ha.get_state(cfg["device"]["counter"])
                except HAError:
                    st = None
                ts = reported_ts(st)
                if ts is not None and ref_ts is not None and ts > ref_ts and number(st) is not None:
                    z1, z1_ts = number(st), ts
            try:
                vstate, _ = dev.state()
            except HAError:
                vstate = "unknown"
            if vstate == "open" and not reopened:  # valve open again – close at once
                reopened = True
                log.error("Ventil in der Messpause offen – Notschluss")
                closure = "emergency"
                ok, _ = self._force_close(dev, limits)
                self._notify("notify_reopened" if ok else "notify_close_failed", seconds=cmd)
            stopping = self._stop.is_set() or closure == "stop"
            wait_s = min(limits["pause_timeout_s"], STOP_WAIT_S) if stopping else limits["pause_timeout_s"]
            have_value = z1 is not None or elapsed >= wait_s
            if stopping and have_value:
                break
            if have_value and elapsed >= pause_min and (not wait_ack or self._ack.is_set()):
                break
            self.clock.sleep(poll)
        self._ack.clear()

        # classify
        flag = None
        litres_raw = litres = flow = None
        if z1 is None:
            flag = "no_reading"
        elif z1 < z0:
            flag = "counter_reset"
        elif z1 - z0 < 1e-6:
            flag = "no_water"
            litres_raw = litres = 0.0
        else:
            litres_raw = round(z1 - z0, 4)
            gross = litres_raw * cal["factor"]
            litres = max(0.0, gross - cal["offset_l"])  # scale litres (0.1.1: offset)
            net = cmd - cal["dead_s"]
            flow = gross / net * 60.0 if net > 0.5 else None
        valid = closure == "timer" and flag is None and flow is not None
        if valid and litres < limits["cup_hint_l"]:
            valid = False
            flag = "small"
        status_s = (close_ts - open_ts) if (open_ts is not None and close_ts is not None) else None
        step_id = self.store.add_step(run_id, idx=idx, strand=strand, cmd_s=cmd, status_s=status_s,
                                      z0=z0, z1=z1, litres_raw=litres_raw, litres=litres,
                                      flow_lpm=flow, closure=closure, flag=flag, valid=int(valid))
        flow_dev = None
        if valid and cal["flow_lpm"] and cal["flow_lpm"] > 0:
            flow_dev = abs(flow - cal["flow_lpm"]) / cal["flow_lpm"] * 100.0
            warn = limits["flow_warn_pct"]
            if warn > 0 and flow_dev >= warn:  # 0.1.3: tap moved or pressure changed
                self._notify("notify_flow_dev", strand=strand, pct=round(flow_dev, 1),
                             flow=round(flow, 2), stored=round(cal["flow_lpm"], 2))
        if valid:
            self.store.recalc_flow(strand, limits["avg_runs"])
        if flag in ("no_reading", "counter_reset"):
            streak = self.store.no_reading_streak() + 1
            self.store.set_no_reading_streak(streak)
            if streak >= limits["lock_after"]:
                self.store.set_locked(True)
                self.store.set_no_reading_streak(streak)
                self._notify("notify_locked", n=streak)
        elif z1 is not None:
            self.store.set_no_reading_streak(0)
        return {"step_id": step_id, "strand": strand, "cmd_s": cmd, "litres": litres,
                "flow_lpm": flow, "flag": flag, "closure": closure, "valid": valid,
                "flow_dev_pct": flow_dev, "open_s": open_s,
                "stop_req": closure != "stop" and self._stop.is_set()}

    def _force_close(self, dev: Device, limits: dict) -> tuple[bool, float | None]:
        for attempt in range(int(limits["close_retries"])):
            try:
                dev.close()
            except HAError:
                log.exception("Schließbefehl %s fehlgeschlagen", attempt + 1)
            self.clock.sleep(limits["close_retry_s"])
            try:
                state, ts = dev.state()
            except HAError:
                continue
            if state == "closed":
                return True, ts
        return False, None

    # ---- 0.1.7: STOPP – ask, then abort or continue ---------------------------
    def _ask_state(self, run_id: int, idx: int, strand: str, seconds: float,
                   measuring: bool = False, can_resume: bool = True) -> None:
        with self._lock:
            self._status = {"state": "stopped", "run_id": run_id, "step": idx, "strand": strand,
                            "seconds": seconds, "measuring": measuring, "can_resume": can_resume,
                            "message": msg("stopped_ask")}

    def _after_stop(self, run_id: int, idx: int, strand: str, seconds: float,
                    can_resume: bool, limits: dict) -> None:
        """Valve is closed. Ask (if not yet asked) and wait for the answer; abort raises."""
        self._stop.clear()
        if not can_resume:
            raise _Abort("stopped", "stopped")
        with self._lock:
            asked = self._status.get("state") == "stopped"
            if asked:
                self._status["measuring"] = False
        if not asked:
            self._ask_state(run_id, idx, strand, seconds)
        while not self._decide.is_set():
            self.clock.sleep(limits["poll_s"])
        decision = self._decision
        self._decide.clear()
        self._decision = None
        self._ack.clear()
        if decision != "continue":
            raise _Abort("stopped", "stopped")

    def _go(self, run_id: int, idx: int, strand: str, want: float, seconds: float, cfg: dict,
            steps: list, pause_min: float = 0.0, wait_ack: bool = False) -> tuple[float, bool, int]:
        """One planned opening of ``want`` litres; after STOPP and „Weitermachen“ the
        rest of it runs (0.1.7). Returns (delivered, all measured, next idx)."""
        limits = cfg["limits"]
        got, ok, cmd = 0.0, True, seconds
        while True:
            cal = self.store.strands()[strand]
            s = self._step(run_id, idx, strand, cmd, cfg, pause_min=pause_min, wait_ack=wait_ack)
            steps.append(s)
            idx += 1
            if s["closure"] == "stop" or s.get("stop_req"):
                if s["litres"] is not None:
                    lit = s["litres"]
                else:
                    lit = litres_for(cal, s["open_s"] if s["closure"] == "stop" else s["cmd_s"])
                    ok = False
                got += lit
                self._after_stop(run_id, idx - 1, strand, s.get("open_s") or s["cmd_s"], True, limits)
                rest = want - got
                if s.get("stop_req") or rest < MIN_REST_L:   # opening was complete
                    if wait_ack:
                        self._await_ack(run_id, idx - 1, strand, s["cmd_s"], limits)
                    return got, ok, idx
                cal = self.store.strands()[strand]
                cmd = cal["dead_s"] + (rest + cal["offset_l"]) / cal["flow_lpm"] * 60.0
                cmd = min(cmd, seconds_for(cal, limits["max_volume_l"]))
                if wait_ack:
                    pause_min = limits["pause_min_s"]
                continue
            self._check(s)
            lit = s["litres"] if s["litres"] is not None else litres_for(cal, s["cmd_s"])
            return got + lit, ok and s["litres"] is not None, idx

    @staticmethod
    def _check(step: dict) -> None:
        """Abort the run after a step that must not be followed by another one."""
        if step["closure"] == "stop":
            raise _Abort("stopped", "stopped")
        if step["closure"] == "emergency":
            raise _Abort("emergency", "emergency")
        if step["flag"] == "no_water":
            raise _Abort("no_water", "no_water")

    # ---- runs ---------------------------------------------------------------
    def _part(self, run_id: int, idx: int, strand: str, litres: float, two_stage: bool,
              cfg: dict, wait_ack: bool = False, steps: list | None = None,
              allow_trim: bool = True) -> tuple[float, bool, int]:
        """Deliver ``litres`` on a strand. Returns (delivered, all measured, next idx).

        0.1.9: when the measured amount falls short by at least ``trim_min_l`` the part is
        topped up once with a short opening (flow of the last step, or the calibrated one
        after short/resumed steps). The switch acknowledgement follows the top-up."""
        limits = cfg["limits"]
        trim_min = limits.get("trim_min_l", 0.0)
        if not allow_trim or trim_min <= 0:
            return self._part_core(run_id, idx, strand, litres, two_stage, cfg, wait_ack, steps)
        steps = steps if steps is not None else []
        n0 = len(steps)
        got, ok, idx = self._part_core(run_id, idx, strand, litres, two_stage, cfg, False, steps,
                                       hold=wait_ack)
        missing = litres - got
        if ok and missing >= max(trim_min, MIN_REST_L):
            cal = self.store.strands()[strand]
            last = steps[-1]
            clean = len(steps) - n0 == 1 and not last.get("flag")
            flow = (last["flow_lpm"] if (clean and last["flow_lpm"]) else None) or cal["flow_lpm"]
            t = cal["dead_s"] + (missing + cal["offset_l"]) / flow * 60.0
            t = min(t, seconds_for(cal, limits["max_volume_l"]))
            got2, ok2, idx = self._go(run_id, idx, strand, missing, t, cfg, steps,
                                      pause_min=limits["pause_min_s"] if wait_ack else 0.0,
                                      wait_ack=wait_ack)
            return got + got2, ok and ok2, idx
        if wait_ack:
            self._await_ack(run_id, idx - 1, strand, steps[-1]["cmd_s"],
                            {**limits, "pause_min_s": 0.0})   # first opening paused long enough
        return got, ok, idx

    def _part_core(self, run_id: int, idx: int, strand: str, litres: float, two_stage: bool,
                   cfg: dict, wait_ack: bool = False, steps: list | None = None,
                   hold: bool = False) -> tuple[float, bool, int]:
        limits = cfg["limits"]
        cal = self.store.strands()[strand]
        total_s = seconds_for(cal, litres)
        steps = steps if steps is not None else []
        if not two_stage:
            return self._go(run_id, idx, strand, litres, total_s, cfg, steps,
                            pause_min=limits["pause_min_s"] if (wait_ack or hold) else 0.0, wait_ack=wait_ack)
        t1 = total_s * limits["stage1_share"]
        n0 = len(steps)
        got1, ok1, idx = self._go(run_id, idx, strand, litres_for(cal, t1), t1, cfg, steps,
                                  pause_min=limits["pause_min_s"])
        cal = self.store.strands()[strand]
        last = steps[-1]
        resumed = len(steps) - n0 > 1
        flow = (last["flow_lpm"] if (ok1 and not resumed and last["flow_lpm"]) else None) or cal["flow_lpm"]
        rest = litres - got1
        if rest < MIN_REST_L:
            return got1, ok1, idx
        t2 = cal["dead_s"] + (rest + cal["offset_l"]) / flow * 60.0
        t2 = min(t2, seconds_for(cal, limits["max_volume_l"]))
        got2, ok2, idx = self._go(run_id, idx, strand, rest, t2, cfg, steps,
                                  pause_min=0.0, wait_ack=wait_ack)
        return got1 + got2, ok1 and ok2, idx

    def _await_ack(self, run_id: int, idx: int, strand: str, seconds: float, limits: dict) -> None:
        """Switch pause after a warm run that needed no re-run: wait for the acknowledgement."""
        self._set(state="need_ack", run_id=run_id, step=idx, strand=strand, seconds=seconds,
                  message=msg("switch_to_cold"))
        start = self.clock.monotonic()
        while True:
            if self._stop.is_set():  # 0.1.7: valve is closed – ask
                self._after_stop(run_id, idx, strand, seconds, True, limits)
                self._set(state="need_ack", run_id=run_id, step=idx, strand=strand, seconds=seconds,
                          message=msg("switch_to_cold"))
                start = self.clock.monotonic()
                continue
            if self._ack.is_set() and self.clock.monotonic() - start >= limits["pause_min_s"]:
                break
            self.clock.sleep(limits["poll_s"])
        self._ack.clear()

    def _dose(self, run_id: int, cfg: dict, p: dict) -> dict:
        self._resumable = True
        volume = p["volume"]
        parts = p["parts"]
        steps: list = []
        delivered: dict[str, float] = {}
        measured = True
        idx = 0
        try:
            if cfg["mode"] == "fixed":
                got, ok, idx = self._part(run_id, idx, "fixed", parts[0]["litres"],
                                          parts[0]["two_stage"], cfg, steps=steps)
                delivered["fixed"] = got
                measured &= ok
            else:  # mixed_same_valve: warm first in one go, acknowledge, then cold
                warm = next((x for x in parts if x["strand"] == "warm"), None)
                cold_planned = next((x for x in parts if x["strand"] == "cold"), None)
                if warm and cold_planned is not None and cfg["limits"]["warm_first_pct"] < 100.0:
                    # 0.1.3 (Michael 30.11.): run warm short of the target, measure at once,
                    # re-run the shortfall with the fresh flow only when it is needed
                    lim = cfg["limits"]
                    got, ok, idx = self._part(run_id, idx, "warm",
                                              warm["litres"] * lim["warm_first_pct"] / 100.0,
                                              False, cfg, steps=steps, allow_trim=False)
                    measured &= ok
                    missing = warm["litres"] - got
                    if ok and missing >= lim["warm_trim_min_l"]:
                        cal = self.store.strands()["warm"]
                        flow = steps[-1]["flow_lpm"] or cal["flow_lpm"]
                        t2 = cal["dead_s"] + (missing + cal["offset_l"]) / flow * 60.0
                        t2 = min(t2, seconds_for(cal, lim["max_volume_l"]))
                        got2, ok2, idx = self._go(run_id, idx, "warm", missing, t2, cfg, steps,
                                                  pause_min=lim["pause_min_s"], wait_ack=True)
                        got += got2
                        measured &= ok2
                    else:
                        self._await_ack(run_id, idx - 1, "warm", steps[-1]["cmd_s"], lim)
                    delivered["warm"] = got
                elif warm:
                    got, ok, idx = self._part(run_id, idx, "warm", warm["litres"], False, cfg,
                                              wait_ack=cold_planned is not None, steps=steps)
                    delivered["warm"] = got
                    measured &= ok
                if cold_planned:
                    rest = volume - delivered.get("warm", 0.0)
                    if rest >= MIN_REST_L:
                        two = rest >= cfg["limits"]["two_stage_min_l"]
                        got, ok, idx = self._part(run_id, idx, "cold", rest, two, cfg, steps=steps)
                        delivered["cold"] = got
                        measured &= ok
        except _Abort as exc:
            exc.result = self._result(cfg, p, delivered, steps, measured)
            raise
        return self._result(cfg, p, delivered, steps, measured)

    def _result(self, cfg: dict, p: dict, delivered: dict, steps: list, measured: bool) -> dict:
        total = sum(delivered.values())
        out = {"delivered": round(total, 3), "by_strand": {k: round(v, 3) for k, v in delivered.items()},
               "measured": measured, "target_volume": p["volume"], "target": p["target"],
               "deviation_l": round(total - p["volume"], 3),
               "steps": [{k: s[k] for k in ("step_id", "strand", "cmd_s", "litres", "flag", "closure")}
                         for s in steps]}
        if cfg["mode"] == "mixed_same_valve" and p.get("t_warm") is not None and total > 0:
            preflow = p.get("preflow")
            if preflow is None:
                preflow = self.store.strands()["warm"]["preflow_l"]
            hot = max(0.0, delivered.get("warm", 0.0) - preflow)
            t = (hot * p["t_warm"] + (total - hot) * p["t_cold"]) / total
            out["t_estimated"] = round(t, 1)
            if p["target"] is not None:
                out["t_deviation"] = round(t - p["target"], 1)
        return out

    def _probe(self, run_id: int, cfg: dict, strand: str, seconds: float) -> dict:
        self._resumable = False
        s = self._step(run_id, 0, strand, seconds, cfg)
        result = {"strand": strand, "cmd_s": s["cmd_s"], "litres": s["litres"],
                  "flow_lpm": s["flow_lpm"], "flag": s["flag"], "closure": s["closure"],
                  "step_id": s["step_id"]}
        try:
            self._check(s)
        except _Abort as exc:
            exc.result = result
            raise
        return result
