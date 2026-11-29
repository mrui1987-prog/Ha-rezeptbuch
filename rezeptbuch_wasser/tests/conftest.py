import os
import sys

import pytest

# Tests run in the add-on folder (like the GitHub run); app and fake_ha importable
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from fake_ha import CONNECTION, COUNTER, DUTY, HCU_TIMER, VALVE, FakeHA  # noqa: E402

from app.engine import Engine  # noqa: E402
from app.store import Store  # noqa: E402


def make_config(mode="mixed_same_valve", **extra):
    cfg = {
        "mode": mode,
        "device": {"valve": VALVE, "counter": COUNTER, "connection": CONNECTION,
                   "duty_cycle": DUTY, "timer": HCU_TIMER},
        "temps": {"cold": 12.0, "fixed": 40.0},
        "warm_source": {"type": "instant", "setpoint": 45.0, "power_kw": 18.0},
    }
    for key, value in extra.items():
        cfg[key] = value
    return cfg


class Rig:
    def __init__(self, tmp_path, mode="mixed_same_valve", **cfg_extra):
        self.ha = FakeHA()
        self.clock = self.ha.clock
        self.store = Store(tmp_path / "wasser.db", clock=self.clock.time)
        self.store.save_config(make_config(mode, **cfg_extra))
        self.engine = Engine(self.store, self.ha, clock=self.clock, spawn=lambda fn: fn())

    def run(self, run_id):
        return self.store.run(run_id)


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


@pytest.fixture
def make_rig(tmp_path):
    def factory(mode="mixed_same_valve", **extra):
        return Rig(tmp_path, mode, **extra)
    return factory
