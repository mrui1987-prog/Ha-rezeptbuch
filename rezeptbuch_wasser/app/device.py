"""Valve driver: "open for X seconds" (device timer) plus close via Home Assistant.

Nothing is wired to a particular device. The timer command is a service with a
data template containing ``"{seconds}"`` (e.g. HCU ``send_api_command`` with
``setWateringSwitchStateWithTime``). Without a timer the valve is opened plainly
and the engine closes it at the commanded time.
"""

from __future__ import annotations

from .config import fill_seconds
from .ha_client import changed_ts

OPEN_STATES = {"open", "opening", "on"}
CLOSED_STATES = {"closed", "off"}


class Device:
    def __init__(self, ha, dev_cfg: dict):
        self.ha = ha
        self.cfg = dev_cfg
        self.valve = dev_cfg["valve"]
        self.domain = self.valve.split(".", 1)[0]

    @property
    def has_timer(self) -> bool:
        return bool(self.cfg.get("timer"))

    def open_for(self, seconds: float) -> None:
        timer = self.cfg.get("timer")
        if not timer:
            self.open()
            return
        domain, service = timer["service"].split(".", 1)
        self.ha.call_service(domain, service, fill_seconds(timer["data"], seconds))

    def open(self) -> None:
        if self.domain == "valve":
            self.ha.call_service("valve", "open_valve", {"entity_id": self.valve})
        else:
            self.ha.call_service("switch", "turn_on", {"entity_id": self.valve})

    def close(self) -> None:
        if self.domain == "valve":
            self.ha.call_service("valve", "close_valve", {"entity_id": self.valve})
        else:
            self.ha.call_service("switch", "turn_off", {"entity_id": self.valve})

    def state(self) -> tuple[str, float | None]:
        """("open" | "closed" | "unknown", last_changed as epoch)."""
        st = self.ha.get_state(self.valve)
        if not st:
            return "unknown", None
        raw = str(st.get("state", "")).lower()
        if raw in OPEN_STATES:
            norm = "open"
        elif raw in CLOSED_STATES:
            norm = "closed"
        else:
            norm = "unknown"
        return norm, changed_ts(st)
