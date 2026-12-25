"""How the messages come: [notifications] in config.toml, its levels and quiet hours.

Each kind of message has a level: critical comes with a sound always, normal with a sound but silently in the quiet
hours, quiet always silently, off not at all (and counts as sent, so it isn't tried again). Without [notifications]
the levels are the defaults and there are no quiet hours. A broken [notifications] is said once and leaves the plugs
be: the messages then come as by default, without quiet hours.
"""
import re
import time
from datetime import datetime, timedelta

import pytest

import deye_tapo_watch_bot as b
from home import BOILER, CONFIG
from test_main import MIN, low, world  # noqa: F401  (world: the fixture)

QUIET = '[notifications]\nquiet_hours = { from = "01:00", to = "09:00" }\n'
OFF = "🔌 Power is off, the home runs on the battery"
BACK = "💡 Power is back!"
LEFT = "⚡ The station went to the battery, though the grid has voltage"
ALERT = "⚠️ The water heater is on while the home runs on the battery — turn off the water heater!"
BROKEN = ("⚠️ [notifications] in config.toml is broken:\n{problem}\nUntil it is fixed, the messages come as by "
          "default, without quiet hours. The plugs are checked as usual.")


def configure(notifications):
    """config.toml: this [notifications] and the test's plugs (before them, for the case of a bare key)."""
    b.CONFIG_FILE.write_text(notifications + "\n" + CONFIG, encoding="utf-8")


def until(world, clock):
    """The minutes from now to the next HH:MM, local time."""
    now = datetime.fromtimestamp(world.clock.now)
    hour, minute = map(int, clock.split(":"))
    then = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if then <= now:
        then += timedelta(days=1)
    return round((then - now).total_seconds() / 60)


def heard(world, **changes):
    """world.run, with whether each message came with a sound: [(text, sound)]."""
    before = len(world.home.telegram.requests)
    texts = world.run(**changes)
    requests = world.home.telegram.requests[before:]
    sounds = [not r.silent for r in requests if r.chat_id == "111"]
    assert sounds == [not r.silent for r in requests if r.chat_id == "222"]
    return list(zip(texts, sounds))


def first_lines(messages):
    return [(text.split("\n", 1)[0], sound) for text, sound in messages]


def logged():
    return b.LOG_FILE.read_text(encoding="utf-8")


def parsed(notifications):
    """(plugs, notifications, what is wrong with [notifications] or None) of config.toml with this section."""
    plugs, notifications, _, problems = b.parse_config(notifications + "\n" + CONFIG)
    return plugs, notifications, problems.get("notifications")


# --- reading [notifications] --------------------------------------------------------------------

def test_the_default_levels_and_no_quiet_hours_without_the_section():
    assert parsed("")[1:] == (b.DEFAULT_NOTIFICATIONS, None)
    assert b.DEFAULT_NOTIFICATIONS.quiet_hours is None
    assert b.DEFAULT_NOTIFICATIONS.levels == {
        "plugs_on": "critical", "plugs_turned_off": "normal", "power_off": "normal", "power_back": "normal", "battery_low": "normal",
        "unreachable": "normal", "grid_voltage": "normal", "grid_voltage_reminder": "quiet", "charged": "quiet",
        "day_summary": "quiet"}


def test_the_quiet_hours_and_the_levels_come_from_config_toml():
    plugs, notifications, problem = parsed(
        '[notifications]\nquiet_hours = { from = "01:00", to = "09:30" }\n'
        '[notifications.levels]\nday_summary = "off"\npower_back = "critical"\nplugs_on = "quiet"\n')
    assert problem is None and [plug.key for plug in plugs] == ["boiler", "dryer"]
    assert notifications.quiet_hours == (60, 9 * 60 + 30)
    assert notifications.levels == b.DEFAULT_LEVELS | {"day_summary": "off", "power_back": "critical",
                                                       "plugs_on": "quiet"}


@pytest.mark.parametrize("text", [
    '[notifications]\nquiet_hours = { from = "23:00", to = "07:00" }\n',
    '[notifications.quiet_hours]\nfrom = "23:00"\nto = "07:00"\n',
], ids=["inline", "a table"])
def test_quiet_hours_across_midnight(text):
    assert parsed(text)[1:] == (b.Notifications(b.DEFAULT_LEVELS, (23 * 60, 7 * 60)), None)


@pytest.mark.parametrize("text, problem", [
    ('notifications = "quiet"', r"^notifications must be a \[notifications\] table$"),
    ('[notifications]\nquite_hours = { from = "01:00", to = "09:00" }', r"^\[notifications\]: unknown setting 'quite_hours'$"),
    ('[notifications]\nquiet_hours = "01:00-09:00"', r'^\[notifications\] quiet_hours must be like \{ from = "01:00", to = "09:00" \}$'),
    ('[notifications]\nquiet_hours = { from = "01:00" }', r"quiet_hours: no to$"),
    ('[notifications]\nquiet_hours = { to = "09:00" }', r"quiet_hours: no from$"),
    ('[notifications]\nquiet_hours = { from = "01:00", to = "09:00", on = "weekdays" }', r"quiet_hours: unknown setting 'on'$"),
    *[(f'[notifications]\nquiet_hours = {{ from = {value}, to = "09:00" }}', r'quiet_hours: from must be "HH:MM", like "01:00"$')
      for value in ('"1:00"', '"01:00:00"', '"24:00"', '"01:60"', '" 01:00"', '"01.00"', "1", "01:00:00")],
    ('[notifications]\nquiet_hours = { from = "01:00", to = "9" }', r'quiet_hours: to must be "HH:MM"'),
    ('[notifications]\nquiet_hours = { from = "01:00", to = "01:00" }', r"quiet_hours: from and to are the same time$"),
    ('[notifications]\nlevels = "quiet"', r"^\[notifications\] levels must be a \[notifications.levels\] table$"),
    ('[notifications.levels]\nday_sumary = "off"', r"^\[notifications.levels\]: unknown kind of message 'day_sumary'$"),
    *[(f"[notifications.levels]\nday_summary = {value}",
       r'^\[notifications.levels\] day_summary must be "critical", "normal", "quiet" or "off"$')
      for value in ('"silent"', '"Off"', '""', "0", "false", '["off"]')],
    ('[notifications.levels]\nplugs_on = "off"',
     r'^\[notifications.levels\] plugs_on can\'t be "off": for no alerts about the plugs, remove the \[\[plugs\]\]$'),
])
def test_a_broken_section_names_the_problem_and_leaves_the_plugs_and_the_defaults(text, problem):
    plugs, notifications, said = parsed(text)
    assert [plug.key for plug in plugs] == ["boiler", "dryer"] and notifications == b.DEFAULT_NOTIFICATIONS
    assert re.search(problem, said), said


@pytest.mark.parametrize("hours, times", [
    ((60, 9 * 60), {"00:59": False, "01:00": True, "05:00": True, "08:59": True, "09:00": False, "13:00": False}),
    ((23 * 60, 7 * 60), {"22:59": False, "23:00": True, "00:00": True, "06:59": True, "07:00": False, "12:00": False}),
    (None, {"03:00": False, "13:00": False}),
], ids=["01-09", "across midnight", "none"])
def test_the_quiet_hours_take_their_from_but_not_their_to(monkeypatch, hours, times):
    monkeypatch.setattr(b, "notifications", b.Notifications(b.DEFAULT_LEVELS, hours))
    for clock, quiet in times.items():
        moment = time.mktime(time.strptime(f"2027-01-15 {clock}", "%Y-%m-%d %H:%M")) + 59  # the seconds don't count
        assert b.in_quiet_hours(moment) == quiet, clock


def test_a_message_takes_the_highest_level_of_what_it_is_about(monkeypatch):
    monkeypatch.setattr(b, "notifications", b.Notifications(b.DEFAULT_LEVELS | {"power_off": "off"}))
    assert b.level_of(["power_off", "plugs_on"]) == "critical"
    assert b.level_of(["grid_voltage_reminder", "battery_low"]) == "normal"
    assert b.level_of(["power_off", "charged"]) == "quiet"
    assert b.level_of(["power_off"]) == "off"
    assert b.level_of([]) == "normal"  # a broken file


# --- the night, as the defaults and the quiet hours make it -------------------------------------

def test_without_quiet_hours_the_night_is_like_the_day(world):
    world.run(minutes=until(world, "02:59"))
    assert first_lines(heard(world, on_battery=True)) == [(OFF, True)]
    assert first_lines(heard(world, minutes=29, soc=50)) == [("🪫 The battery is running down", True)]


def test_in_the_quiet_hours_only_a_plug_left_on_rings(world):
    configure(QUIET)
    world.run(minutes=until(world, "02:59"))
    assert heard(world, on_battery=True) == [(b.power_off_text(97, [], None), False)]                  # 03:00
    assert heard(world, boiler=True) == [(b.alert_text([BOILER], 97), True)]                            # 03:01
    assert heard(world, minutes=29, boiler=False, soc=50) == [(low(50, 30 * MIN), False)]               # 03:30
    assert heard(world, minutes=60, voltage=230.0) == [(b.grid_back_text(230), False)]                   # 04:30
    assert heard(world, on_battery=False) == [(b.power_back_text(50, 91 * MIN, 230), False)]            # 04:31


@pytest.mark.parametrize("voltage, text", [(None, OFF), (258.0, LEFT)], ids=["power off", "a live grid left"])
def test_the_switch_to_the_battery_with_a_plug_on_rings_in_the_quiet_hours(world, voltage, text):
    configure(QUIET)
    world.run(minutes=until(world, "02:59"), voltage=None if voltage is None else 240.0, boiler=True)
    (message,) = heard(world, on_battery=True, voltage=voltage)
    assert message == (b.power_off_text(97, [BOILER], None, None if voltage is None else 258), True)
    assert message[0].startswith(text + "\n⚠️ The water heater is on — turn off the water heater!\n")
    assert heard(world) == [(b.alert_text([BOILER], 97), True)]


STILL = "⚡ The station is still on the battery, though the grid has voltage"
ON_GRID = "💡 The station is back on the grid"


@pytest.mark.parametrize("start, sound", [("11:59", True), ("02:59", False)], ids=["by day", "at night"])
def test_the_station_on_the_battery_with_the_grid_up_rings_by_day_and_its_reminders_never(world, start, sound):
    configure(QUIET)
    world.run(minutes=until(world, start), voltage=240.0)
    assert first_lines(heard(world, on_battery=True, voltage=258.0)) == [(LEFT, sound)]
    assert first_lines(heard(world, minutes=15)) == [(STILL, False)]
    assert first_lines(heard(world, on_battery=False, voltage=240.0)) == [(ON_GRID, sound)]


def test_the_station_on_the_battery_with_the_grid_up_and_its_reminders_have_levels_of_their_own(world):
    configure('[notifications.levels]\ngrid_voltage = "off"\ngrid_voltage_reminder = "normal"\n')
    world.run(voltage=240.0)
    assert world.run(on_battery=True, voltage=258.0) == []
    assert first_lines(heard(world, minutes=15)) == [(STILL, True)]
    assert world.run(on_battery=False, voltage=240.0) == []
    assert logged().count("not sent, off in config.toml: ") == 2


@pytest.mark.parametrize("start, sounds", [("00:58", [True, False]), ("08:58", [False, True])], ids=["from", "to"])
def test_the_quiet_hours_begin_at_from_and_end_at_to(world, start, sounds):
    configure(QUIET)
    world.run(minutes=until(world, start))
    assert first_lines(heard(world, on_battery=True) + heard(world, on_battery=False)) == [
        (OFF, sounds[0]), (BACK, sounds[1])]


def test_quiet_hours_across_midnight_in_a_run(world):
    configure('[notifications]\nquiet_hours = { from = "23:00", to = "07:00" }\n')
    world.run(minutes=until(world, "22:58"))
    assert first_lines(heard(world, on_battery=True) + heard(world, on_battery=False)) == [(OFF, True), (BACK, False)]
    world.run(minutes=until(world, "06:58"))
    assert first_lines(heard(world, on_battery=True) + heard(world, on_battery=False)) == [(OFF, False), (BACK, True)]


def test_a_message_retried_after_the_quiet_hours_rings_with_its_own_time(world):
    configure(QUIET)
    world.run(minutes=until(world, "08:58"))
    assert heard(world, on_battery=True, telegram_down=True) == []                                      # 08:59
    assert heard(world, telegram_down=False) == [(b.power_off_text(97, [], None), True)]               # 09:00
    assert world.times == ["08:59"]


def test_the_light_going_and_coming_while_on_the_battery_goes_at_the_power_levels(world):
    configure('[notifications.levels]\npower_off = "critical"\npower_back = "quiet"\n')
    world.run(voltage=240.0)
    assert first_lines(heard(world, on_battery=True, voltage=258.0)) == [(LEFT, True)]
    assert first_lines(heard(world, minutes=5, voltage=4.8)) == [(OFF, True)]  # the grid dead too: the power is off
    back = ("💡 Power is back, the station will take the grid in 1–2 min", False)
    assert first_lines(heard(world, minutes=5, voltage=230.0)) == [back]
    assert first_lines(heard(world, voltage=4.8)) == [("🔌 Power is off again, the home runs on the battery", True)]
    assert first_lines(heard(world, voltage=230.0)) == [back]
    assert first_lines(heard(world, on_battery=False)) == [(BACK, False)]


def test_the_levels_of_config_toml_are_taken(world):
    configure(QUIET + '[notifications.levels]\npower_off = "critical"\npower_back = "quiet"\nplugs_on = "normal"\n')
    world.run(minutes=until(world, "11:59"))
    assert first_lines(heard(world, on_battery=True)) == [(OFF, True)]
    assert heard(world, boiler=True) == [(b.alert_text([BOILER], 97), True)]  # normal, by day
    assert first_lines(heard(world, on_battery=False, boiler=False)) == [(BACK, False)]  # quiet, by day too
    world.run(minutes=until(world, "02:59"))
    assert first_lines(heard(world, on_battery=True)) == [(OFF, True)]  # critical, at night too
    assert heard(world, boiler=True) == [(b.alert_text([BOILER], 97), False)]  # normal, at night


# --- off: not sent, and not tried again ----------------------------------------------------------

def test_a_message_off_is_not_sent_and_what_waits_for_it_goes_on(world):
    configure('[notifications.levels]\npower_off = "off"\nbattery_low = "off"\n')
    world.run()
    assert world.run(on_battery=True) == []
    assert f"not sent, off in config.toml: {OFF} | Charge: 97%\n" in logged()
    assert world.run() == [] and logged().count("not sent, off in config.toml") == 1  # not tried again
    assert world.run(minutes=30, soc=50) == []
    assert "not sent, off in config.toml: 🪫 The battery is running down" in logged()
    assert world.run(voltage=230.0) == [b.grid_back_text(230)]  # it waits for the power-off message
    assert first_lines(heard(world, on_battery=False)) == [(BACK, True)]
    assert world.run(on_battery=True, voltage=None) == [] and world.run(minutes=5, voltage=230.0) == [b.grid_back_text(230)]
    assert world.run(voltage=None, soc=49) == []  # off again: power_off too
    assert logged().count("not sent, off in config.toml") == 4


@pytest.mark.parametrize("kind, voltage", [("power_off", None), ("grid_voltage", 258.0)])
def test_a_switch_off_with_a_plug_on_says_only_what_to_turn_off(world, kind, voltage):
    configure(f'[notifications.levels]\n{kind} = "off"\n')
    world.run(voltage=None if voltage is None else 240.0)
    switched = world.clock.now + 60
    assert heard(world, on_battery=True, voltage=voltage, boiler=True) == [(b.alert_text([BOILER], 97), True)]
    assert world.times == [time.strftime("%H:%M", time.localtime(switched))]
    assert heard(world) == [(b.alert_text([BOILER], 97), True)]


def test_the_day_summary_off(world):
    configure('[notifications.levels]\nday_summary = "off"\n')
    world.run()
    assert world.run(minutes=until(world, "00:01")) == []
    assert world.state["day"]["next"] == "2027-01-16"
    assert "not sent, off in config.toml: 📊 Summary for 15.01" in logged()
    assert world.run(minutes=24 * 60) == [] and world.state["day"]["next"] == "2027-01-17"


def test_the_unreachable_notice_off(world):
    configure('[notifications.levels]\nunreachable = "off"\n')
    world.run()
    assert world.run(deye_down=True) == []
    assert world.run(minutes=180) == []
    assert logged().count("unreachable notice not sent: off in config.toml\n") == 1
    assert world.run() == [] and world.run(minutes=60) == []
    assert logged().count("unreachable notice not sent: off in config.toml\n") == 1  # once a day, as if sent


# --- a broken [notifications] --------------------------------------------------------------------

def test_a_broken_section_is_said_once_and_the_messages_come_as_by_default(world):
    configure(QUIET + '[notifications.levels]\nday_summary = "loud"\n')
    problem = '[notifications.levels] day_summary must be "critical", "normal", "quiet" or "off"'
    assert heard(world, minutes=until(world, "02:59")) == [(BROKEN.format(problem=problem), True)]  # no quiet hours
    assert heard(world) == []  # once, not every minute
    # The plugs are checked, and the messages say nothing of a broken config.toml.
    assert heard(world, on_battery=True, boiler=True) == [(b.power_off_text(97, [BOILER], None), True)]
    assert logged().count(f" ERROR config.toml: {problem}\n") == 3
    configure(QUIET)
    assert heard(world, on_battery=False, boiler=False) == [(b.power_back_text(97, MIN, 215), False)]
    assert "notifications" not in world.state
    configure(QUIET + '[notifications.levels]\nday_summary = "loud"\n')
    assert heard(world) == [(BROKEN.format(problem=problem), True)]  # back again: said again, without quiet hours


def test_a_broken_config_toml_has_no_quiet_hours_either(world):
    b.CONFIG_FILE.write_text(CONFIG + "\n" + QUIET + "[oops\n", encoding="utf-8")
    world.run(minutes=until(world, "02:59"))
    (message,) = heard(world, on_battery=True)
    assert message == (b.power_off_text(97, [], None) + "\n⚠️ config.toml is broken: the plugs aren't checked", True)
