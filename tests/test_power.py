"""Remembering grid/battery switches, choosing which message a run sends, and reading state.json back."""
import json
import logging

import pytest

import deye_tapo_watch_bot as b
from home import BOILER, DRYER


# --- update_power -------------------------------------------------------------------------------

@pytest.mark.parametrize("on_battery", [True, False])
def test_first_run_remembers_the_source_without_announcing_it(clock, on_battery):
    state = {}
    power = b.update_power(state, on_battery)
    assert power is state["power"]
    assert power == {"on_battery": on_battery, "since": None, "announced": True, "lasted_seconds": None,
                     "voltage": None, "grid_live": False}


def test_same_source_changes_nothing(clock):
    state = {"power": {"on_battery": True, "since": clock.now - 600, "announced": False, "lasted_seconds": None}}
    before = dict(state["power"])
    clock.advance(60)
    assert b.update_power(state, True) == before


def test_power_off_is_remembered_as_unannounced(clock):
    state = {"power": {"on_battery": False, "since": None, "announced": True, "lasted_seconds": 900}}
    power = b.update_power(state, True, 4.8)
    assert power == {"on_battery": True, "since": clock.now, "announced": False, "lasted_seconds": None,
                     "voltage": 5, "grid_live": False}


def test_power_back_measures_the_outage(clock):
    state = {"power": {"on_battery": True, "since": clock.now - 8100, "announced": True, "lasted_seconds": None}}
    power = b.update_power(state, False, 236.8)
    assert power == {"on_battery": False, "since": clock.now, "announced": False, "lasted_seconds": 8100,
                     "voltage": 237, "grid_live": False}


def test_power_off_measures_how_long_the_power_was_on(clock):
    state = {"power": {"on_battery": False, "since": clock.now - 19800, "announced": True, "lasted_seconds": 900}}
    power = b.update_power(state, True)
    assert power == {"on_battery": True, "since": clock.now, "announced": False, "lasted_seconds": 19800,
                     "voltage": None, "grid_live": False}


def test_power_back_after_an_outage_with_unknown_start(clock):
    state = {"power": {"on_battery": True, "since": None, "announced": True, "lasted_seconds": None}}
    assert b.update_power(state, False)["lasted_seconds"] is None


# The grid voltage is read on the grid side, so it tells a dead grid from one the station has left.

def test_a_switch_with_the_grid_live_is_remembered(clock):
    state = {"power": {"on_battery": False, "since": clock.now - 600, "announced": True}}
    power = b.update_power(state, True, 258.8)
    assert (power["voltage"], power["grid_live"]) == (259, True)


def test_the_grid_live_all_through_the_battery_period_is_carried_to_the_return(clock):
    state = {"power": {"on_battery": False, "since": clock.now - 600, "announced": True}}
    for voltage in (258.8, 257.7, 249.5):
        b.update_power(state, True, voltage)
        clock.advance(60)
    power = b.update_power(state, False, 247.9)
    assert (power["voltage"], power["grid_live"], power["lasted_seconds"]) == (248, True, 180)


def test_a_grid_that_goes_dead_during_the_battery_period_is_remembered(clock):
    state = {"power": {"on_battery": False, "since": clock.now - 600, "announced": True}}
    start = clock.now
    for voltage in (194.7, 182.4, 5.0, 4.9, 182.0):  # real readings: low voltage, then the grid went dead
        b.update_power(state, True, voltage)
        clock.advance(60)
    assert (state["power"]["grid_live"], state["power"]["light_off_since"]) == (False, start + 120)
    power = b.update_power(state, False, 220.0)
    assert (power["grid_live"], power["lasted_seconds"]) == (False, 180)  # the power was off from the dead grid on


def test_a_dead_grid_at_the_switch_is_not_live(clock):
    state = {"power": {"on_battery": False, "since": clock.now - 600, "announced": True}}
    assert b.update_power(state, True, 6.8)["grid_live"] is False
    assert b.update_power(state, False, 228.2)["grid_live"] is False


def test_a_reading_without_voltage_changes_nothing(clock):
    state = {"power": {"on_battery": True, "since": clock.now, "announced": True, "grid_live": True}}
    assert b.update_power(state, True)["grid_live"] is True


def test_outage_is_measured_from_its_detection_even_if_announced_late(clock):
    state = {}
    b.update_power(state, False)
    clock.advance(60)
    b.update_power(state, True)  # power off detected here; suppose Telegram was down for a while
    clock.advance(900)
    assert b.update_power(state, False)["lasted_seconds"] == 900


# --- live_grid_reminder_due ---------------------------------------------------------------------

def live_grid(clock, minutes, **changes):
    """On the battery with the grid live for that many minutes, the switch announced."""
    return {"on_battery": True, "since": clock.now - minutes * 60, "announced": True, "grid_live": True} | changes


def test_a_reminder_is_due_every_15_minutes(clock):
    assert [b.live_grid_reminder_due(live_grid(clock, minutes)) for minutes in (14, 15, 29, 30, 75)] == [
        None, 1, 1, 2, 5]


def test_a_reminder_already_sent_is_not_due_again(clock):
    assert b.live_grid_reminder_due(live_grid(clock, 29, reminded=1)) is None
    assert b.live_grid_reminder_due(live_grid(clock, 30, reminded=1)) == 2


@pytest.mark.parametrize("changes", [
    {"announced": False},   # the switch message goes first
    {"grid_live": False},   # the grid went dead: an outage
    {"since": None},        # the bot didn't see the switch, so how long is unknown
    {"on_battery": False},
], ids=["switch not announced", "grid dead", "switch unseen", "on the grid"])
def test_no_reminder_is_due(clock, changes):
    assert b.live_grid_reminder_due(live_grid(clock, 30, **changes)) is None


# --- message_for --------------------------------------------------------------------------------

def power(on_battery, announced=True, lasted_seconds=None):
    return {"on_battery": on_battery, "since": 0, "announced": announced, "lasted_seconds": lasted_seconds,
            "voltage": None, "grid_live": False}


@pytest.mark.parametrize("plugs_on", [[], [BOILER], [DRYER], [BOILER, DRYER]])
def test_unannounced_power_off_names_the_plugs_left_on(plugs_on):
    assert b.message_for(power(True, announced=False), 97, plugs_on) == (
        b.power_off_text(97, plugs_on, None), ["power_off", "plugs_on"] if plugs_on else ["power_off"], True)


def test_unannounced_power_off_says_how_long_the_power_was_on():
    assert b.message_for(power(True, announced=False, lasted_seconds=19800), 97, [BOILER]) == (
        b.power_off_text(97, [BOILER], 19800), ["power_off", "plugs_on"], True)


@pytest.mark.parametrize("plugs_on", [[], [BOILER, DRYER]])
def test_unannounced_power_back_ignores_the_plugs(plugs_on):
    assert b.message_for(power(False, announced=False, lasted_seconds=8100), 84, plugs_on) == (
        b.power_back_text(84, 8100), ["power_back"], True)


@pytest.mark.parametrize("plugs_on", [[BOILER], [DRYER], [BOILER, DRYER]])
def test_after_the_announcement_only_the_plugs_on_the_battery(plugs_on):
    assert b.message_for(power(True), 95, plugs_on) == (b.alert_text(plugs_on, 95), ["plugs_on"], False)


def test_nothing_to_say_on_the_battery_with_everything_off():
    assert b.message_for(power(True), 95, []) == (None, [], False)


@pytest.mark.parametrize("plugs_on", [[], [BOILER, DRYER]])
def test_nothing_to_say_on_the_grid(plugs_on):
    assert b.message_for(power(False), 95, plugs_on) == (None, [], False)


# --- load_state ---------------------------------------------------------------------------------

def test_load_state_without_a_file():
    assert b.load_state() == {}


def test_load_state_with_a_broken_file():
    b.STATE_FILE.write_text("{not json")
    assert b.load_state() == {}


def test_load_state_reads_the_file():
    b.STATE_FILE.write_text('{"deye": {"host": "192.168.0.103"}}')
    assert b.load_state() == {"deye": {"host": "192.168.0.103"}}


POWER = {"on_battery": True, "since": 1_795_000_000.5, "announced": True, "lasted_seconds": None, "voltage": 5,
         "grid_live": False}
BATTERY = {"soc": 97, "charge_from": 95, "charge_since": None}
DAY = {"next": "2027-01-14"}


def test_load_state_keeps_the_sections_of_the_shape_the_code_reads():
    state = {"power": POWER | {"light_off_since": 1_795_000_600.5, "max_soc": 80, "level_reached": 50, "reminded": 2,
                               "low": {"soc": 50, "seconds": 600.0, "grid_live": False, "announced": True},
                               "grid_change": {"live": True, "since": 1.5, "voltage": 230, "announced": False}},
             "battery": BATTERY | {"charged": {"from": 80, "seconds": None}},
             "day": DAY,
             "deye": {"host": "192.168.0.100"}, "boiler": {"failing_since": 1.5, "notified_at": 2},
             "dryer": {}, "something_else": [1, 2]}
    b.STATE_FILE.write_text(json.dumps(state))
    assert b.load_state() == state


@pytest.mark.parametrize("section, value", [
    ("power", {k: v for k, v in POWER.items() if k != "announced"}),                     # a field missing
    ("power", POWER | {"since": "14.01 17:06"}),                                         # a field of another type
    ("power", POWER | {"low": {"soc": 50, "seconds": None, "grid_live": False}}),        # inside an optional one
    ("power", POWER | {"grid_change": None}),
    ("battery", BATTERY | {"soc": None}),
    ("battery", BATTERY | {"charged": {"from": 80}}),
    ("deye", {"host": None}),
    ("boiler", {"failing_since": "yesterday"}),
    ("dryer", "192.168.0.105"),
    ("day", {"next": "14.01"}),                                                          # a date of another form
    ("day", {"date": "2027-01-14", "light": 600.5, "dark": 60, "outages": 1, "in_outage": False,  # of an earlier version
             "seen_at": None, "seen_live": None, "finished": []}),
])
def test_load_state_drops_only_a_section_of_another_shape(section, value, caplog):
    state = {"power": POWER, "battery": BATTERY, "day": DAY, "deye": {"host": "192.168.0.100"}, "boiler": {},
             "dryer": {}}
    b.STATE_FILE.write_text(json.dumps(state | {section: value}))
    with caplog.at_level(logging.WARNING):
        assert b.load_state() == {k: v for k, v in state.items() if k != section}
    assert f"state.json: {section} is not as expected, starting it afresh" in caplog.text


@pytest.mark.parametrize("text", ["[]", "null", '"state"'])
def test_load_state_of_something_but_an_object_starts_afresh(text):
    b.STATE_FILE.write_text(text)
    assert b.load_state() == {}
