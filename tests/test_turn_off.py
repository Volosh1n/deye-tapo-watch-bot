"""on_battery = "turn_off" in config.toml: the bot itself turns such a plug off when the home goes to the battery.

It turns off what is on at the switch, once: a plug somebody turns on after that stays on and is only warned about,
as any plug is. It never turns anything on. That "off" is the only command it can give a plug: test_read_only.py.
"""
import pytest

import deye_tapo_watch_bot as b
from home import BOILER, CONFIG, DRYER, TapoPlug
from test_main import world  # noqa: F401  (the fixture)
from test_notifications import QUIET, heard, logged, until

OUTAGE = "🔌 Power is off, the home runs on the battery\n"
LEFT = "⚡ The station went to the battery, though the grid has voltage\n"
HEATER_OFF = "⚠️ Turned off the water heater"
BOTH_OFF = "⚠️ Turned off the water heater and the dryer"


def configure(boiler="turn_off", dryer="turn_off", more=""):
    """config.toml: the test's plugs, each with this on_battery."""
    first, second = CONFIG.split("\n\n")
    b.CONFIG_FILE.write_text(f'{more}\n{first}\non_battery = "{boiler}"\n\n{second}on_battery = "{dryer}"\n',
                             encoding="utf-8")


@pytest.fixture(autouse=True)
def both_are_turned_off(world):  # noqa: F811
    configure()


def commands(world):  # noqa: F811
    """What the bot has asked the plugs to change."""
    return {"boiler": world.home.boiler.changes, "dryer": world.home.dryer.changes}


# --- when ---------------------------------------------------------------------------------------

def test_the_plugs_on_at_an_outage_are_turned_off_and_said_in_the_power_off_message(world):
    assert world.run(boiler=True, dryer=True) == []  # on the grid they may be on
    assert world.run(on_battery=True) == [OUTAGE + BOTH_OFF + "\nCharge: 97%"]
    assert world.plugs == {"boiler": False, "dryer": False}
    assert world.run() == [] and world.run(minutes=30) == []
    assert commands(world) == {"boiler": [{"device_on": False}], "dryer": [{"device_on": False}]}  # once each


def test_only_the_plug_that_is_on_is_turned_off_and_named(world):
    world.run(boiler=True)
    assert world.run(on_battery=True) == [OUTAGE + HEATER_OFF + "\nCharge: 97%"]
    assert commands(world) == {"boiler": [{"device_on": False}], "dryer": []}


def test_with_all_off_the_outage_message_is_the_usual_one(world):
    world.run()
    assert world.run(on_battery=True) == [OUTAGE + "Charge: 97%"]
    assert commands(world) == {"boiler": [], "dryer": []}


def test_a_station_that_left_a_live_grid_turns_them_off_at_once_too(world):
    world.run(voltage=240.0, boiler=True)
    assert world.run(on_battery=True, voltage=258.0) == [
        LEFT + HEATER_OFF + "\nVoltage: 258 V, above the norm (186–253 V)\nCharge: 97%"]
    assert world.plugs["boiler"] is False


def test_the_light_back_turns_nothing_on_and_asks_for_nothing(world):
    world.run(boiler=True)
    world.run(on_battery=True)
    assert world.run(minutes=60, on_battery=False) == [b.power_back_text(97, 3600, 215)]
    assert world.run() == [] and world.plugs["boiler"] is False
    assert commands(world)["boiler"] == [{"device_on": False}]


def test_a_plug_somebody_turns_on_again_on_the_battery_is_left_on_with_an_alert_every_minute(world):
    world.run(boiler=True)
    world.run(on_battery=True)
    assert [world.run(boiler=True), world.run(), world.run()] == [[b.alert_text([BOILER], 97)]] * 3
    assert world.plugs["boiler"] is True and commands(world)["boiler"] == [{"device_on": False}]


def test_a_plug_off_at_the_switch_and_turned_on_later_is_left_on_with_an_alert_too(world):
    world.run()
    world.run(on_battery=True)
    assert [world.run(dryer=True), world.run()] == [[b.alert_text([DRYER], 97)]] * 2
    assert commands(world)["dryer"] == []


def test_the_next_outage_turns_it_off_again(world):
    world.run(boiler=True)
    world.run(on_battery=True)
    world.run(boiler=True)
    world.run(on_battery=False)
    assert world.run(on_battery=True) == [
        OUTAGE + HEATER_OFF + "\nCharge: 97%\nPower was on for 1 min"]
    assert commands(world)["boiler"] == [{"device_on": False}] * 2


def test_a_plug_left_at_notify_is_only_said_to_be_on(world):
    configure(dryer="notify")
    world.run(boiler=True, dryer=True)
    assert world.run(on_battery=True) == [
        OUTAGE + "⚠️ The laundry dryer is running — turn off the dryer!\n" + HEATER_OFF + "\nCharge: 97%"]
    assert world.run() == [b.alert_text([DRYER], 97)]
    assert world.plugs == {"boiler": False, "dryer": True} and commands(world)["dryer"] == []


def test_the_first_run_in_an_outage_turns_off_what_is_on_and_says_so(world):
    assert world.run(on_battery=True, boiler=True) == [HEATER_OFF + "\nCharge: 97%"]
    assert world.run() == [] and world.plugs["boiler"] is False


def test_without_a_reading_of_the_deye_nothing_is_turned_off(world):
    world.run(boiler=True)
    assert world.run(on_battery=True, deye_down=True) == [] and world.plugs["boiler"] is True
    assert world.run(deye_down=False) == [OUTAGE + HEATER_OFF + "\nCharge: 97%"]


def test_a_restart_of_the_bot_in_an_outage_does_not_turn_off_what_somebody_turned_on(world):
    world.run(boiler=True)
    world.run(on_battery=True)
    assert sorted(world.state["power"]["seen_off"]) == ["boiler", "dryer"]  # in state.json, not only in memory
    assert world.run(minutes=10, boiler=True) == [b.alert_text([BOILER], 97)] and world.plugs["boiler"] is True


# --- a plug that can't be turned off ------------------------------------------------------------

@pytest.mark.parametrize("trouble, problem", [
    ("stuck", "boiler: can't turn it off: it is still on after the command"),
    ("refuses", "boiler: can't turn it off: "),
])
def test_a_plug_that_does_not_obey_is_alerted_about_and_tried_again_every_minute(world, trouble, problem):
    setattr(world.home.boiler, trouble, True)
    world.run(boiler=True)
    assert world.run(on_battery=True) == [
        OUTAGE + "⚠️ The water heater is on — turn off the water heater!\nCharge: 97%"]
    assert world.run() == [b.alert_text([BOILER], 97)]
    assert logged().count(f"ERROR {problem}") == 2
    setattr(world.home.boiler, trouble, False)
    assert world.run() == [HEATER_OFF + "\nCharge: 97%"]
    assert world.run() == [] and world.plugs["boiler"] is False


def test_a_plug_that_does_not_answer_at_the_switch_is_turned_off_once_it_does(world):
    world.run(boiler=True)
    assert world.run(on_battery=True, plugs_down={"boiler"}) == [OUTAGE + "Charge: 97%"]
    assert world.run(minutes=2, soc=96, plugs_down=set()) == [HEATER_OFF + "\nCharge: 96%"]
    assert world.run() == [] and world.plugs["boiler"] is False


def test_the_plug_that_moved_is_turned_off_at_its_new_address(world):
    world.run(boiler=True)
    world.strangers = {world.plug_ips["boiler"]: TapoPlug("Another lamp", is_on=True)}
    world.plug_ips["boiler"] = "192.168.0.150"
    assert world.run(on_battery=True) == [OUTAGE + HEATER_OFF + "\nCharge: 97%"]
    (lamp,) = world.strangers.values()
    assert lamp.is_on is True and lamp.changes == [] and world.plugs["boiler"] is False


# --- telling the chats --------------------------------------------------------------------------

def test_what_was_turned_off_waits_for_telegram_with_the_power_off_message(world):
    world.run(boiler=True)
    assert world.run(on_battery=True, telegram_down=True) == [] and world.plugs["boiler"] is False
    assert world.run(telegram_down=False) == [OUTAGE + HEATER_OFF + "\nCharge: 97%"]
    assert world.run() == []


def test_what_was_turned_off_is_not_said_before_the_power_off_message(world, monkeypatch):
    send, refused = b.send_telegram, []

    def refuse_the_first(text, *args, **kwargs):
        if not refused:
            refused.append(text)
            raise RuntimeError("the message reached no chat")
        send(text, *args, **kwargs)

    world.run(boiler=True)
    monkeypatch.setattr(b, "send_telegram", refuse_the_first)
    assert world.run(on_battery=True) == [] and refused == [OUTAGE + HEATER_OFF + "\nCharge: 97%"]
    assert world.run() == refused


def test_what_was_turned_off_is_said_after_the_light_is_back_if_telegram_took_nothing_before(world):
    world.run(boiler=True)
    world.run(on_battery=True, telegram_down=True)
    back = b.power_back_text(97, 60, 215)
    assert world.run(on_battery=False, telegram_down=False) == [back, HEATER_OFF + "\nCharge: 97%"]
    assert world.run() == []


def test_a_plug_turned_on_again_before_telegram_took_it_is_only_alerted_about(world):
    world.run(boiler=True)
    world.run(on_battery=True, telegram_down=True)
    assert world.run(boiler=True, telegram_down=False) == [
        OUTAGE + "⚠️ The water heater is on — turn off the water heater!\nCharge: 97%"]
    assert world.run(boiler=False) == []


def test_a_plug_turned_off_by_the_bot_does_not_ring_in_the_quiet_hours(world):
    configure(more=QUIET)
    world.run(minutes=until(world, "02:59"), boiler=True)
    assert heard(world, on_battery=True) == [(OUTAGE + HEATER_OFF + "\nCharge: 97%", False)]
    assert heard(world, boiler=True) == [(b.alert_text([BOILER], 97), True)]  # turned on again: that rings


def test_the_message_comes_at_the_level_of_what_was_turned_off_if_that_is_higher(world):
    configure(more=QUIET + '[notifications.levels]\nplugs_turned_off = "critical"\n')
    world.run(minutes=until(world, "02:59"), boiler=True)
    assert heard(world, on_battery=True) == [(OUTAGE + HEATER_OFF + "\nCharge: 97%", True)]


def test_with_the_power_off_message_off_what_was_turned_off_has_its_own(world):
    configure(more='[notifications.levels]\npower_off = "off"\n')
    world.run(boiler=True)
    assert world.run(on_battery=True) == [HEATER_OFF + "\nCharge: 97%"]
    assert world.run() == []


def test_with_the_power_off_message_off_and_another_plug_on_both_are_said(world):
    configure(dryer="notify", more='[notifications.levels]\npower_off = "off"\n')
    world.run(boiler=True, dryer=True)
    assert world.run(on_battery=True) == [b.alert_text([DRYER], 97), HEATER_OFF + "\nCharge: 97%"]


def test_what_was_turned_off_can_be_off_in_config_toml(world):
    configure(more='[notifications.levels]\npower_off = "off"\nplugs_turned_off = "off"\n')
    world.run(boiler=True)
    assert world.run(on_battery=True) == [] and world.plugs["boiler"] is False
    assert world.run() == [] and logged().count(f"not sent, off in config.toml: {HEATER_OFF}") == 1


def test_a_config_edited_in_an_outage_turns_off_what_is_still_on_since_the_switch(world):
    configure(boiler="notify")
    world.run(boiler=True)
    world.run(on_battery=True)
    configure()
    assert world.run() == [HEATER_OFF + "\nCharge: 97%"] and world.plugs["boiler"] is False
