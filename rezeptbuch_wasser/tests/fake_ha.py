"""Simulated Home Assistant with a simulated HmIP watering actuator.

Nothing here talks to a real Home Assistant. Time only moves through
``FakeClock.sleep``; the actuator reacts to the clock like the real one did in
the tests of 28./29.11. (timer closes the valve, close report a little later,
final counter value about 1–1.5 s after the close report).
"""

from __future__ import annotations

import copy
from datetime import datetime, timezone

START = 1_764_400_000.0
VALVE = "valve.backstube_bewasserungsaktor"
COUNTER = "sensor.backstube_bewasserungsaktor_wassermenge"
CONNECTION = "binary_sensor.backstube_bewasserungsaktor_verbindung"
DUTY = "binary_sensor.backstube_bewasserungsaktor_duty_cycle_grenze"
DEVICE_ID = "3014F711A00052E3C0002E48"
HCU_TIMER = {
    "service": "hcu_integration.send_api_command",
    "data": {"path": "/hmip/device/control/setWateringSwitchStateWithTime",
             "body": {"deviceId": DEVICE_ID, "channelIndex": 1,
                      "wateringActive": True, "wateringTime": "{seconds}"}},
}


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


class FakeClock:
    def __init__(self, ha: "FakeHA | None" = None, start: float = START):
        self.now = start
        self.ha = ha

    def monotonic(self) -> float:
        return self.now

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        end = self.now + seconds
        while self.now < end - 1e-9:
            self.now = min(end, round(self.now + 0.1, 6))
            if self.ha:
                self.ha.tick(self.now)


class FakeHA:
    def __init__(self, clock: FakeClock | None = None, flow_lpm: float = 20.6,
                 counter: float = 5357.2):
        self.clock = clock or FakeClock()
        self.clock.ha = self
        self.flow_lpm = flow_lpm          # actuator litres per minute
        self.open_delay = 0.5             # radio delay until the valve opens
        self.close_report_delay = 2.0     # close report after the physical close
        self.counter_delay = 1.2          # counter report after the close report
        self.no_water = False             # tap closed: counter reports the old value
        self.counter_silent = False       # counter sends nothing
        self.ignore_timer = False         # valve does not close by itself
        self.close_fails = False          # close_valve has no effect
        self.fail_services: set[str] = set()
        self.calls: list[tuple[str, str, dict]] = []
        self.call_times: list[float] = []
        self.intermediate = False         # rough counter reports every 10 s while open
        self._base: float | None = None
        self.events: list[tuple[float, int, object]] = []
        self._seq = 0
        self.physical_open_since: float | None = None
        self.delivered = 0.0              # actuator litres that really flowed
        self.entities: dict[str, dict] = {}
        self.meta: dict[str, dict] = {}    # area/device per entity (template in real HA)
        now = self.clock.now - 3600
        self.set(VALVE, "closed", {"device_id": DEVICE_ID, "channel_index": 1,
                                   "functional_channel_type": "WATERING_ACTUATOR_CHANNEL",
                                   "friendly_name": "Bewässerungsaktor"}, ts=now)
        self.set(COUNTER, str(counter), {"unit_of_measurement": "L",
                                          "friendly_name": "Bewässerungsaktor Wassermenge"}, ts=now)
        self.set(CONNECTION, "on", {}, ts=now)
        self.set(DUTY, "off", {}, ts=now)

    # ---- state ------------------------------------------------------------
    def set(self, entity_id: str, state: str, attributes: dict | None = None, ts: float | None = None):
        ts = self.clock.now if ts is None else ts
        old = self.entities.get(entity_id)
        changed = old is None or old["state"] != state
        self.entities[entity_id] = {
            "entity_id": entity_id, "state": state,
            "attributes": attributes if attributes is not None else (old or {}).get("attributes", {}),
            "last_changed": ts if changed else old["last_changed"],
            "last_updated": ts if changed else old["last_updated"],
            "last_reported": ts,
        }

    def get_state(self, entity_id: str):
        if "get_state" in self.fail_services:
            from app.ha_client import HAError
            raise HAError("simulated")
        st = self.entities.get(entity_id)
        if st is None:
            return None
        out = copy.deepcopy(st)
        for key in ("last_changed", "last_updated", "last_reported"):
            out[key] = iso(out[key])
        return out

    def states(self):
        return [self.get_state(e) for e in self.entities]

    def entity_meta(self, domains):
        if "entity_meta" in self.fail_services:
            from app.ha_client import HAError
            raise HAError("simulated")
        return {e: m for e, m in self.meta.items() if e.split(".", 1)[0] in domains}

    def counter(self) -> float:
        return float(self.entities[COUNTER]["state"])

    # ---- events -----------------------------------------------------------
    def at(self, when: float, fn) -> None:
        self._seq += 1
        self.events.append((when, self._seq, fn))
        self.events.sort(key=lambda e: (e[0], e[1]))

    def tick(self, now: float) -> None:
        while self.events and self.events[0][0] <= now + 1e-9:
            _, _, fn = self.events.pop(0)
            fn()

    def _cancel_timer(self):
        self.events = [e for e in self.events if getattr(e[2], "timer", False) is False]

    # ---- actuator ---------------------------------------------------------
    def _phys_open(self):
        if self.physical_open_since is None:
            self.physical_open_since = self.clock.now
            self._base = self.counter()
            if self.intermediate:
                self.at(self.clock.now + 10.0, self._intermediate)
        self.set(VALVE, "open")

    def _intermediate(self):
        if self.physical_open_since is None or self.counter_silent or self.no_water:
            return
        partial = (self.clock.now - self.physical_open_since) * self.flow_lpm / 60.0
        self.set(COUNTER, f"{round(self._base + partial * 0.8, 1):.1f}")  # rough, too low
        self.at(self.clock.now + 10.0, self._intermediate)

    def _phys_close(self) -> float:
        if self.physical_open_since is None:
            return 0.0
        litres = (self.clock.now - self.physical_open_since) * self.flow_lpm / 60.0
        self.physical_open_since = None
        if self.no_water:
            litres = 0.0
        self.delivered += litres
        return litres

    def _report_counter(self, litres: float):
        if self.counter_silent:
            return
        base = self._base if self._base is not None else self.counter()
        value = round(base + litres, 1)
        self._base = None
        self.set(COUNTER, f"{value:.1f}")

    def _timer_close(self):
        litres = self._phys_close()

        def report_closed():
            self.set(VALVE, "closed")
            self.at(self.clock.now + self.counter_delay, lambda: self._report_counter(litres))
        self.at(self.clock.now + self.close_report_delay, report_closed)

    def call_service(self, domain: str, service: str, data: dict) -> None:
        name = f"{domain}.{service}"
        self.calls.append((domain, service, copy.deepcopy(data)))
        self.call_times.append(self.clock.now)
        if name in self.fail_services:
            from app.ha_client import HAError
            raise HAError("simulated " + name)
        now = self.clock.now
        if name == "hcu_integration.send_api_command":
            body = data["body"]
            assert data["path"] == "/hmip/device/control/setWateringSwitchStateWithTime"
            assert body["deviceId"] == DEVICE_ID and body["channelIndex"] == 1
            assert body["wateringActive"] is True
            seconds = body["wateringTime"]
            assert isinstance(seconds, (int, float)) and seconds > 0
            opened = now + self.open_delay

            def do_open():
                self._phys_open()
            self.at(opened, do_open)
            if not self.ignore_timer:
                def timer_close():
                    self._timer_close()
                timer_close.timer = True
                self.at(opened + seconds, timer_close)
        elif name == "valve.open_valve":
            self.at(now + self.open_delay, self._phys_open)
        elif name == "valve.close_valve":
            if self.close_fails:
                return
            was_open = self.physical_open_since is not None
            litres = self._phys_close()
            self._cancel_timer()
            self.set(VALVE, "closed")  # assumed state, like the HCU entity
            if was_open:
                self.at(now + self.counter_delay, lambda: self._report_counter(litres))
        elif name == "persistent_notification.create":
            pass
        else:
            raise AssertionError("unexpected service " + name)

    def service_names(self) -> list[str]:
        return [f"{d}.{s}" for d, s, _ in self.calls]

    def times_of(self, name: str) -> list[float]:
        return [t for (d, s, _), t in zip(self.calls, self.call_times) if f"{d}.{s}" == name]
