"""Run control against the simulated Home Assistant – no real service calls."""

import pytest

from fake_ha import COUNTER, CONNECTION, DUTY, VALVE

from app.engine import Engine, EngineError

TIMER = "hcu_integration.send_api_command"
CLOSE = "valve.close_valve"
NOTIFY = "persistent_notification.create"


def opened_seconds(ha):
    return [d["body"]["wateringTime"] for dm, s, d in ha.calls if f"{dm}.{s}" == TIMER]


# ---- probe run --------------------------------------------------------------

def test_probe_cold_measures_and_calibrates(rig):
    run_id = rig.engine.start_probe("cold", 15)
    run = rig.run(run_id)
    assert run["status"] == "done"
    assert opened_seconds(rig.ha) == [15.0]
    assert CLOSE not in rig.ha.service_names()      # device timer closed it
    step = run["steps"][0]
    assert step["closure"] == "timer" and step["flag"] is None and step["valid"] == 1
    assert step["litres_raw"] == pytest.approx(5.15, abs=0.11)   # 15 s × 20.6 l/min, 0.1 l steps
    assert step["litres"] == pytest.approx(step["litres_raw"] * 0.976)
    assert step["status_s"] == pytest.approx(17.0, abs=0.2)      # open → close report incl. delay
    assert rig.store.strands()["cold"]["flow_lpm"] == pytest.approx(step["flow_lpm"])
    assert not rig.engine.busy


def test_intermediate_counter_reports_do_not_count(rig):
    rig.ha.intermediate = True
    run = rig.run(rig.engine.start_probe("cold", 30))
    assert run["steps"][0]["litres_raw"] == pytest.approx(30 * 20.6 / 60, abs=0.11)


def test_counter_report_before_close_report_is_ignored(rig):
    # final value arrives before the close report → not newer than the close → no reading
    rig.ha.close_report_delay = 3.0
    rig.ha.counter_delay = -2.0
    run = rig.run(rig.engine.start_probe("cold", 10))
    step = run["steps"][0]
    assert step["flag"] == "no_reading" and step["valid"] == 0
    assert rig.store.no_reading_streak() == 1


def test_probe_rejects_too_long_and_wrong_strand(make_rig):
    rig = make_rig()
    with pytest.raises(EngineError) as e:
        rig.engine.start_probe("cold", 100)        # 100 s × 20 l/min > 30 l
    assert e.value.key == "probe_too_long"
    with pytest.raises(EngineError) as e:
        rig.engine.start_probe("fixed", 10)
    assert e.value.key == "strand_invalid"
    with pytest.raises(EngineError) as e:
        rig.engine.start_probe("cold", 0.5)
    assert e.value.key == "seconds_invalid"
    assert rig.ha.calls == []


# ---- prechecks --------------------------------------------------------------

@pytest.mark.parametrize("entity,state,key", [
    (CONNECTION, "off", "device_unreachable"),
    (DUTY, "on", "duty_cycle"),
    (VALVE, "open", "valve_open"),
    (COUNTER, "unavailable", "counter_unavailable"),
])
def test_prechecks_block_start(rig, entity, state, key):
    rig.ha.set(entity, state)
    with pytest.raises(EngineError) as e:
        rig.engine.start_probe("cold", 10)
    assert e.value.key == key
    assert rig.ha.calls == [] and not rig.engine.busy


def test_calc_only_never_opens(make_rig):
    rig = make_rig("calc_only")
    with pytest.raises(EngineError) as e:
        rig.engine.start_dose(10, 20)
    assert e.value.key == "mode_calc_only"
    with pytest.raises(EngineError):
        rig.engine.start_probe("cold", 10)
    assert rig.ha.calls == []


def test_max_volume_does_not_start(rig):
    with pytest.raises(EngineError) as e:
        rig.engine.start_dose(30.5, 20)
    assert e.value.key == "volume_too_much"
    assert rig.ha.calls == []


# ---- emergency close, stop, errors -----------------------------------------

def test_emergency_close_when_no_close_report(rig):
    rig.ha.ignore_timer = True
    run = rig.run(rig.engine.start_probe("cold", 20))
    assert run["status"] == "emergency"
    step = run["steps"][0]
    assert step["closure"] == "emergency" and step["valid"] == 0
    names = rig.ha.service_names()
    assert names[0] == TIMER and CLOSE in names and NOTIFY in names
    # deadline = 20 s + max(5 %, 15 s) = 35 s after the command (0.1.1: 15 s minimum)
    assert rig.ha.times_of(CLOSE)[0] - rig.ha.times_of(TIMER)[0] == pytest.approx(35.0, abs=0.6)


def test_emergency_buffer_is_five_percent_for_long_runs(rig):
    rig.ha.ignore_timer = True
    rig.store.save_strand("cold", {"flow_lpm": 5.0})
    rig.engine.start_probe("cold", 340)  # 340 s → buffer max(17 s, 15 s) = 17 s
    assert rig.ha.times_of(CLOSE)[0] - rig.ha.times_of(TIMER)[0] == pytest.approx(357.0, abs=0.6)


def test_emergency_close_is_repeated_and_reported(rig):
    rig.ha.ignore_timer = True
    rig.ha.close_fails = True
    run = rig.run(rig.engine.start_probe("cold", 10))
    assert run["status"] == "emergency"
    assert rig.ha.service_names().count(CLOSE) == 3
    notes = [d for dm, s, d in rig.ha.calls if f"{dm}.{s}" == NOTIFY]
    assert notes and "nicht" in notes[0]["message"].lower()


def test_emergency_in_two_stage_run_skips_stage_two(make_rig):
    rig = make_rig("fixed")
    rig.ha.ignore_timer = True
    run = rig.run(rig.engine.start_dose(10, 40))
    assert run["status"] == "emergency"
    assert len(opened_seconds(rig.ha)) == 1


def test_stop_button_closes_at_once(rig):
    rig.ha.at(rig.clock.now + 5, rig.engine.stop)
    run = rig.run(rig.engine.start_probe("cold", 30))
    assert run["status"] == "stopped"
    step = run["steps"][0]
    assert step["closure"] == "stop" and step["valid"] == 0
    assert rig.ha.times_of(CLOSE)[0] - rig.ha.times_of(TIMER)[0] == pytest.approx(5.0, abs=0.6)
    assert rig.ha.delivered < 2.0


def test_open_command_error_closes_and_aborts(rig):
    rig.ha.fail_services = {TIMER}
    run = rig.run(rig.engine.start_probe("cold", 10))
    assert run["status"] == "error" and run["message"] == "ha_error"
    assert CLOSE in rig.ha.service_names()
    assert not rig.engine.busy


def test_valve_reopening_in_pause_is_closed(rig):
    def reopen():
        rig.ha._phys_open()
    rig.ha.at(rig.clock.now + 10 + 0.5 + 2.0 + 0.5, reopen)  # just after the close report
    run = rig.run(rig.engine.start_probe("cold", 10))
    assert run["steps"][0]["closure"] == "emergency"
    assert run["status"] == "emergency"
    assert CLOSE in rig.ha.service_names()


# ---- measurement: no water, no reading, lock ----------------------------------

def test_no_water_aborts(make_rig):
    rig = make_rig("fixed")
    rig.ha.no_water = True
    run = rig.run(rig.engine.start_dose(10, 40))
    assert run["status"] == "no_water" and run["message"] == "no_water"
    assert len(opened_seconds(rig.ha)) == 1          # no stage 2
    assert run["steps"][0]["flag"] == "no_water"


def test_no_reading_runs_stage_two_with_stored_flow(make_rig):
    rig = make_rig("fixed")
    rig.ha.counter_silent = True
    run = rig.run(rig.engine.start_dose(10, 40))
    assert run["status"] == "done"
    secs = opened_seconds(rig.ha)
    assert secs == [24.0, 6.0]                       # 30 s planned, 80 % / rest
    assert [s["flag"] for s in run["steps"]] == ["no_reading", "no_reading"]
    assert run["result"]["measured"] is False
    assert rig.store.strands()["fixed"]["flow_lpm"] == 20.0   # not calibrated


def test_three_without_reading_lock(rig):
    rig.ha.counter_silent = True
    for _ in range(3):
        rig.engine.start_probe("cold", 5)
    assert rig.store.locked()
    with pytest.raises(EngineError) as e:
        rig.engine.start_probe("cold", 5)
    assert e.value.key == "locked"
    rig.engine.unlock()
    assert not rig.store.locked() and rig.store.no_reading_streak() == 0


def test_reading_resets_streak(rig):
    rig.ha.counter_silent = True
    rig.engine.start_probe("cold", 5)
    rig.engine.start_probe("cold", 5)
    rig.ha.counter_silent = False
    rig.engine.start_probe("cold", 5)
    assert rig.store.no_reading_streak() == 0 and not rig.store.locked()


# ---- dosing ---------------------------------------------------------------------

def test_fixed_two_stage_hits_volume_with_pause(make_rig):
    rig = make_rig("fixed")
    run = rig.run(rig.engine.start_dose(10, 40))
    assert run["status"] == "done"
    secs = opened_seconds(rig.ha)
    assert len(secs) == 2 and secs[0] == 24.0
    t_open = rig.ha.times_of(TIMER)
    # stage 2 only after the close report (24 + 0.5 + 2 s) and at least 5 s of pause
    assert t_open[1] - t_open[0] >= 24 + 0.5 + 2.0 + 5.0 - 0.01
    assert run["result"]["delivered"] == pytest.approx(10.0, abs=0.12)
    assert rig.ha.delivered * 0.976 == pytest.approx(10.0, abs=0.15)
    assert all(s["valid"] == 1 for s in run["steps"])


def test_small_amount_single_stage(make_rig):
    rig = make_rig("fixed")
    run = rig.run(rig.engine.start_dose(3, 40))
    assert run["status"] == "done"
    assert opened_seconds(rig.ha) == [9.0]


def test_handswitch_warm_first_then_ack_then_cold(make_rig):
    rig = make_rig()
    rig.store.save_strand("warm", {"flow_lpm": 20.0, "preflow_l": 0.5})
    start = rig.clock.now
    ack_at = start + 80

    def press():
        assert rig.engine.status()["state"] == "need_ack"
        rig.engine.ack()
    rig.ha.at(ack_at, press)
    run = rig.run(rig.engine.start_dose(20, 20))
    assert run["status"] == "done"
    secs = opened_seconds(rig.ha)
    t_open = rig.ha.times_of(TIMER)
    assert len(secs) == 3                          # warm once, cold in two stages
    assert t_open[1] >= ack_at                     # cold waits for the acknowledgement
    strands = [s["strand"] for s in run["steps"]]
    assert strands == ["warm", "cold", "cold"]
    assert run["result"]["delivered"] == pytest.approx(20.0, abs=0.2)
    assert "t_estimated" in run["result"]


def test_ack_only_when_waiting(rig):
    assert rig.engine.ack() is False


def test_target_outside_needs_confirmation(rig):
    with pytest.raises(EngineError) as e:
        rig.engine.start_dose(10, 60)
    assert e.value.key == "confirm_required"
    assert rig.ha.calls == []
    run = rig.run(rig.engine.start_dose(10, 60, confirm=True))
    assert run["status"] == "done"
    assert [s["strand"] for s in run["steps"]] == ["warm"]   # warm only, one stage


def test_below_cold_only_cold(rig):
    run = rig.run(rig.engine.start_dose(10, 8, confirm=True))
    assert [s["strand"] for s in run["steps"]] == ["cold", "cold"]


# ---- device without timer -------------------------------------------------------

def test_without_device_timer_engine_closes(make_rig):
    rig = make_rig()
    cfg = rig.store.config()
    cfg["device"]["timer"] = None
    rig.store.save_config(cfg)
    run = rig.run(rig.engine.start_probe("cold", 12))
    names = rig.ha.service_names()
    assert names[:2] == ["valve.open_valve", CLOSE]
    assert rig.ha.times_of(CLOSE)[0] - rig.ha.times_of("valve.open_valve")[0] == pytest.approx(12.0, abs=0.6)
    assert run["steps"][0]["closure"] == "timer" and run["status"] == "done"


# ---- manual values ----------------------------------------------------------------

def test_manual_value_outlier_drops_calibration(rig):
    run = rig.run(rig.engine.start_probe("cold", 15))
    step = run["steps"][0]
    res = rig.engine.set_manual_value(step["id"], step["litres"] * 1.10)
    assert res["outlier"] is True
    assert rig.store.step(step["id"])["valid"] == 0
    res = rig.engine.set_manual_value(step["id"], step["litres"] * 1.01)
    assert res["outlier"] is False and rig.store.step(step["id"])["valid"] == 1


def test_flow_is_mean_of_last_valid_runs(rig):
    flows = []
    for seconds in (10, 15, 20, 25, 30, 35):
        run = rig.run(rig.engine.start_probe("cold", seconds))
        flows.append(run["steps"][0]["flow_lpm"])
    assert rig.store.strands()["cold"]["flow_lpm"] == pytest.approx(sum(flows[-5:]) / 5, abs=1e-3)


def test_manual_calibration_in_calc_only(make_rig):
    rig = make_rig("calc_only")
    rig.engine.manual_calibration("cold", 30, 10.14)
    assert rig.store.strands()["cold"]["flow_lpm"] == pytest.approx(20.28)
    assert rig.ha.calls == []


def test_busy_rejects_second_start(rig):
    def second():
        with pytest.raises(EngineError) as e:
            rig.engine.start_probe("cold", 5)
        assert e.value.key == "busy"
    rig.ha.at(rig.clock.now + 3, second)
    rig.engine.start_probe("cold", 10)


def test_restart_marks_running_runs(rig):
    run_id = rig.store.create_run("probe", "mixed_same_valve", None, None, None)
    assert rig.store.fail_running() == 1
    assert rig.run(run_id)["status"] == "error"


def test_real_engine_uses_thread(tmp_path):
    from fake_ha import FakeHA
    from app.store import Store
    ha = FakeHA()
    store = Store(tmp_path / "x.db")
    eng = Engine(store, ha)
    assert eng.status()["state"] == "idle"


# ---- 0.1.3: warm top-up and flow warning ----------------------------------------

def _trim_rig(make_rig, **limits):
    rig = make_rig(limits=limits)
    rig.store.save_strand("warm", {"flow_lpm": 20.0, "preflow_l": 0.5})
    return rig


def _ack_when_waiting(rig, after_s=60):
    def press():
        assert rig.engine.status()["state"] == "need_ack"
        rig.engine.ack()
    rig.ha.at(rig.clock.now + after_s, press)


def test_trim_off_by_default_single_warm_step(make_rig):
    rig = _trim_rig(make_rig)
    _ack_when_waiting(rig)
    run = rig.run(rig.engine.start_dose(20, 20))
    assert [s["strand"] for s in run["steps"]] == ["warm", "cold", "cold"]


def test_trim_reruns_warm_when_short(make_rig):
    rig = _trim_rig(make_rig, warm_first_pct=90.0, warm_trim_min_l=0.2)
    _ack_when_waiting(rig)
    run = rig.run(rig.engine.start_dose(20, 20))
    assert run["status"] == "done"
    assert [s["strand"] for s in run["steps"]][:2] == ["warm", "warm"]
    warm_total = sum(s["litres"] for s in run["steps"] if s["strand"] == "warm")
    planned = run["plan"]["parts"][0]["litres"]
    assert warm_total == pytest.approx(planned, abs=0.15)      # shortfall made up
    assert run["result"]["delivered"] == pytest.approx(20.0, abs=0.25)
    assert len(rig.ha.times_of(TIMER)) >= 4                     # warm, warm, cold (1-2 stages)


def test_trim_skipped_when_shortfall_small(make_rig):
    rig = _trim_rig(make_rig, warm_first_pct=99.0, warm_trim_min_l=5.0)
    _ack_when_waiting(rig)
    run = rig.run(rig.engine.start_dose(20, 20))
    assert [s["strand"] for s in run["steps"]] == ["warm", "cold", "cold"]
    assert run["result"]["delivered"] == pytest.approx(20.0, abs=0.25)


def test_trim_waits_for_ack_before_cold(make_rig):
    rig = _trim_rig(make_rig, warm_first_pct=99.0, warm_trim_min_l=5.0)
    ack_at = rig.clock.now + 90
    rig.ha.at(ack_at, lambda: rig.engine.ack())
    run = rig.run(rig.engine.start_dose(20, 20))
    assert run["status"] == "done"
    assert rig.ha.times_of(TIMER)[1] >= ack_at


def test_flow_warning_when_deviating(make_rig):
    rig = make_rig(limits={"flow_warn_pct": 1.0})
    rig.store.save_strand("cold", {"flow_lpm": 15.0})
    rig.run(rig.engine.start_probe("cold", 20))
    assert NOTIFY in rig.ha.service_names()


def test_flow_warning_off_by_default(make_rig):
    rig = make_rig()
    rig.store.save_strand("cold", {"flow_lpm": 15.0})
    rig.run(rig.engine.start_probe("cold", 20))
    assert NOTIFY not in rig.ha.service_names()


# ---- 0.1.4: progress for the bars --------------------------------------------------

def test_status_progress_estimates_open_step_and_measures_after(make_rig):
    rig = make_rig()
    rig.store.save_strand("warm", {"flow_lpm": 20.0, "preflow_l": 0.5})
    seen = []
    start = rig.clock.now

    def peek():
        seen.append(rig.engine.status())
    rig.ha.at(start + 10, peek)                     # warm valve open
    rig.ha.at(start + 70, lambda: (peek(), rig.engine.ack()))
    rig.ha.at(start + 90, peek)                     # cold running
    run = rig.run(rig.engine.start_dose(20, 20))
    assert run["status"] == "done"
    first = seen[0]["progress"]
    assert first["kind"] == "dose" and first["total"]["target"] == 20
    warm = first["strands"]["warm"]
    assert warm["done"] == 0 and 0 < warm["est"] < warm["target"]
    assert "t0_mono" not in seen[0]
    waiting = seen[1]["progress"]["strands"]["warm"]
    # 0.1.9: the switch request comes after the measuring pause, so warm is measured by then
    assert seen[1]["state"] == "need_ack" and waiting["done"] > 0
    later = seen[2]["progress"]["strands"]
    assert seen[2]["strand"] == "cold" and later["warm"]["done"] > 0
    # cold target = rest after the measured warm
    assert later["cold"]["target"] == pytest.approx(20 - later["warm"]["done"], abs=0.01)
    assert "progress" not in rig.engine.status()          # idle: no progress


def test_status_progress_for_probe(make_rig):
    rig = make_rig()
    seen = []
    rig.ha.at(rig.clock.now + 8, lambda: seen.append(rig.engine.status()))
    rig.run(rig.engine.start_probe("cold", 20))
    p = seen[0]["progress"]
    assert p["kind"] == "probe" and p["strands"]["cold"]["target"] > 0


# ---- 0.1.7: STOPP asks – abort or continue ------------------------------------------

def test_stop_in_dose_asks_then_abort(make_rig):
    rig = make_rig("fixed")
    seen = []
    rig.ha.at(rig.clock.now + 5, rig.engine.stop)
    rig.ha.at(rig.clock.now + 30, lambda: (seen.append(rig.engine.status()), rig.engine.decide("abort")))
    run = rig.run(rig.engine.start_dose(5, 40))
    assert seen[0]["state"] == "stopped" and seen[0]["can_resume"]
    assert run["status"] == "stopped"
    assert len(opened_seconds(rig.ha)) == 1
    assert rig.engine.status()["state"] == "idle"          # nothing hangs afterwards


def test_stop_in_dose_continue_runs_the_rest(make_rig):
    rig = make_rig("fixed")
    rig.ha.at(rig.clock.now + 5, rig.engine.stop)
    rig.ha.at(rig.clock.now + 30, lambda: rig.engine.decide("continue"))
    run = rig.run(rig.engine.start_dose(3, 40))
    assert run["status"] == "done"
    closures = [s["closure"] for s in run["steps"]]
    assert closures[0] == "stop" and closures[-1] == "timer" and len(closures) == 2
    assert run["result"]["delivered"] == pytest.approx(3.0, abs=0.3)


def test_stop_again_while_asking_aborts(make_rig):
    rig = make_rig("fixed")
    rig.ha.at(rig.clock.now + 5, rig.engine.stop)
    rig.ha.at(rig.clock.now + 30, rig.engine.stop)
    run = rig.run(rig.engine.start_dose(5, 40))
    assert run["status"] == "stopped"


def test_stop_during_switch_pause_continue_keeps_ack(make_rig):
    rig = make_rig()
    rig.store.save_strand("warm", {"flow_lpm": 20.0, "preflow_l": 0.5})
    t0 = rig.clock.now
    acked = []

    def stop_when_waiting():
        if rig.engine.status()["state"] == "need_ack":
            rig.engine.stop()
    rig.ha.at(t0 + 60, stop_when_waiting)
    rig.ha.at(t0 + 70, lambda: rig.engine.decide("continue"))
    rig.ha.at(t0 + 80, lambda: acked.append(rig.engine.status()["state"]) or rig.engine.ack())
    run = rig.run(rig.engine.start_dose(20, 20))
    assert acked == ["need_ack"]                         # still waits for the switch
    assert run["status"] == "done"
    assert [s["strand"] for s in run["steps"]][0] == "warm"


def test_probe_stop_aborts_without_question(rig):
    rig.ha.at(rig.clock.now + 5, rig.engine.stop)
    run = rig.run(rig.engine.start_probe("cold", 30))
    assert run["status"] == "stopped"
    assert rig.engine.decide("continue") is False


# ---- 0.1.9: top-up after a part that fell short -------------------------------------

def _short_rig(make_rig, real_flow, **limits):
    rig = make_rig("fixed", limits=limits)
    rig.store.save_strand("fixed", {"flow_lpm": 20.0})
    rig.ha.flow_lpm = real_flow            # real flow lower than calibrated: part falls short
    return rig


def test_topup_after_short_part(make_rig):
    rig = _short_rig(make_rig, 18.0)
    run = rig.run(rig.engine.start_dose(3, None))
    assert run["status"] == "done"
    assert [s["strand"] for s in run["steps"]] == ["fixed", "fixed"]
    assert run["result"]["delivered"] == pytest.approx(3.0, abs=0.15)


def test_topup_off_leaves_shortfall(make_rig):
    rig = _short_rig(make_rig, 18.0, trim_min_l=0.0)
    run = rig.run(rig.engine.start_dose(3, None))
    assert len(run["steps"]) == 1
    assert run["result"]["deviation_l"] < -0.15


def test_no_topup_when_shortfall_small(make_rig):
    rig = _short_rig(make_rig, 19.9, trim_min_l=0.5)
    run = rig.run(rig.engine.start_dose(3, None))
    assert len(run["steps"]) == 1


def test_topup_before_switch_to_cold(make_rig):
    rig = make_rig(limits={})
    rig.store.save_strand("warm", {"flow_lpm": 20.0, "preflow_l": 0.5})
    rig.ha.flow_lpm = 18.0
    _ack_when_waiting(rig, after_s=90)
    run = rig.run(rig.engine.start_dose(20, 20))
    assert run["status"] == "done"
    kinds = [s["strand"] for s in run["steps"]]
    assert kinds[:2] == ["warm", "warm"] and "cold" in kinds
