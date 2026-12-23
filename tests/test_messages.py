"""Message texts: which plugs to turn off, power off / back, durations and the unreachable notices.

A message gives one thing a line: what happened first, then what to turn off, then the numbers.
"""
import pytest

import deye_tapo_watch_bot as b
from home import BOILER, DRYER


@pytest.mark.parametrize("plugs, phrases", [
    ([BOILER], ("The water heater is on", "the water heater")),
    ([DRYER], ("The laundry dryer is running", "the dryer")),
    ([BOILER, DRYER], ("The water heater and the laundry dryer are on", "the water heater and the dryer")),
])
def test_plugs_on_phrases(plugs, phrases):
    assert b.plugs_on_phrases(plugs) == phrases


@pytest.mark.parametrize("plugs, first_line", [
    ([BOILER], "⚠️ The water heater is on while the home runs on the battery — turn off the water heater!"),
    ([DRYER], "⚠️ The laundry dryer is running while the home runs on the battery — turn off the dryer!"),
    ([BOILER, DRYER], "⚠️ The water heater and the laundry dryer are on while the home runs on the battery — "
                      "turn off the water heater and the dryer!"),
])
def test_alert_text(plugs, first_line):
    assert b.alert_text(plugs, 83) == f"{first_line}\nCharge: 83%"


@pytest.mark.parametrize("plugs, text", [
    ([], "🔌 Power is off, the home runs on the battery\nCharge: 97%"),
    ([BOILER], "🔌 Power is off, the home runs on the battery\n"
               "⚠️ The water heater is on — turn off the water heater!\nCharge: 97%"),
    ([DRYER], "🔌 Power is off, the home runs on the battery\n"
              "⚠️ The laundry dryer is running — turn off the dryer!\nCharge: 97%"),
    ([BOILER, DRYER], "🔌 Power is off, the home runs on the battery\n"
                      "⚠️ The water heater and the laundry dryer are on — turn off the water heater and the dryer!\n"
                      "Charge: 97%"),
])
def test_power_off_text(plugs, text):
    assert b.power_off_text(97, plugs, None) == text


@pytest.mark.parametrize("plugs, text", [
    ([], "🔌 Power is off, the home runs on the battery\nCharge: 97%\nPower was on for 45 min"),
    ([BOILER], "🔌 Power is off, the home runs on the battery\n"
               "⚠️ The water heater is on — turn off the water heater!\nCharge: 97%\nPower was on for 45 min"),
])
def test_power_off_text_with_how_long_the_power_was_on(plugs, text):
    assert b.power_off_text(97, plugs, 45 * 60) == text


def test_power_off_text_with_a_long_day_of_power():
    assert b.power_off_text(97, [], 26 * 3600 + 5 * 60) == (
        "🔌 Power is off, the home runs on the battery\nCharge: 97%\nPower was on for 26 h 5 min")


def test_charged_text_with_where_the_charge_began_and_how_long_it_took():
    assert b.charged_text({"from": 30, "seconds": 112 * 60}) == "🔋 The station is charged to 100%\nFrom 30% in 1 h 52 min"


def test_charged_text_when_the_start_of_the_charge_is_unknown():
    assert b.charged_text({"from": 50, "seconds": None}) == "🔋 The station is charged to 100%"


def test_low_battery_text_with_how_long_the_power_has_been_off():
    assert b.low_battery_text({"soc": 40, "seconds": 200 * 60, "grid_live": False, "announced": False}) == (
        "🪫 The battery is running down\nCharge: 40%\nNo power for 3 h 20 min now")


def test_low_battery_text_when_the_outage_start_is_unknown():
    assert b.low_battery_text({"soc": 49, "seconds": None, "grid_live": False, "announced": False}) == (
        "🪫 The battery is running down\nCharge: 49%")


def test_power_back_text_with_the_outage_length():
    assert b.power_back_text(84, 8100) == "💡 Power is back!\nCharge: 84%\nPower was off for 2 h 15 min"


def test_power_back_text_when_the_outage_start_is_unknown():
    assert b.power_back_text(84, None) == "💡 Power is back!\nCharge: 84%"


# --- the station leaving a live grid ------------------------------------------------------------

@pytest.mark.parametrize("voltage, phrase", [
    (259, "259 V, above the norm (186–253 V)"),
    (254, "254 V, above the norm (186–253 V)"),
    (253, "253 V"),
    (240, "240 V"),
    (195, "195 V"),
    (186, "186 V"),
    (185, "185 V, below the norm (186–253 V)"),
    (170, "170 V, below the norm (186–253 V)"),
])
def test_grid_voltage_phrase_compares_with_the_norm(voltage, phrase):
    assert b.grid_voltage_phrase(voltage) == phrase


@pytest.mark.parametrize("voltage, phrase", [
    (288, "288 V, above the norm (195.5–287.5 V)"),
    (287, "287 V"),
    (254, "254 V"),
    (196, "196 V"),
    (195, "195 V, below the norm (195.5–287.5 V)"),
])
def test_the_norm_is_the_reconnect_voltage_of_config_toml(monkeypatch, voltage, phrase):
    monkeypatch.setattr(b, "reconnect_voltage", (195.5, 287.5))
    assert b.grid_voltage_phrase(voltage) == phrase
    takes = "will take the grid in 1–2 min" if phrase.endswith(" V") else "stays on the battery for now"
    assert b.grid_back_text(voltage) == f"💡 Power is back, the station {takes}\nVoltage: {phrase}"


def test_whole_volts_of_config_toml_are_shown_without_a_fraction(monkeypatch):
    monkeypatch.setattr(b, "reconnect_voltage", (190.0, 255.0))
    assert b.grid_voltage_phrase(256) == "256 V, above the norm (190–255 V)"


def test_power_off_text_with_the_grid_live_says_so_with_its_voltage():
    assert b.power_off_text(99, [BOILER], 14 * 60, 259) == (
        "⚡ The station went to the battery, though the grid has voltage\n"
        "⚠️ The water heater is on — turn off the water heater!\n"
        "Voltage: 259 V, above the norm (186–253 V)\n"
        "Charge: 99%\n"
        "Power was on for 14 min")


@pytest.mark.parametrize("voltage", [None, 5, 50])
def test_power_off_text_with_the_grid_dead_or_its_voltage_unknown_is_the_usual_one(voltage):
    assert b.power_off_text(97, [], None, voltage) == "🔌 Power is off, the home runs on the battery\nCharge: 97%"


def test_power_off_text_counts_51_volts_as_a_live_grid():
    assert b.power_off_text(97, [], None, 51).startswith("⚡ The station went to the battery")


def test_power_back_text_after_the_grid_stayed_live():
    assert b.power_back_text(99, 180, 248, grid_stayed_live=True) == (
        "💡 The station is back on the grid\nVoltage: 248 V\nCharge: 99%\nWas on the battery for 3 min")


def test_power_back_text_after_the_grid_stayed_live_with_its_voltage_unknown_has_no_voltage_line():
    assert b.power_back_text(90, 600, None, grid_stayed_live=True) == (
        "💡 The station is back on the grid\nCharge: 90%\nWas on the battery for 10 min")


def test_power_back_text_after_the_grid_stayed_live_with_the_switch_time_unknown():
    assert b.power_back_text(99, None, 248, grid_stayed_live=True) == (
        "💡 The station is back on the grid\nVoltage: 248 V\nCharge: 99%")


@pytest.mark.parametrize("voltage, phrase", [
    (231, "231 V"),
    (185, "185 V, below the norm (186–253 V)"),
    (258, "258 V, above the norm (186–253 V)"),
])
def test_power_back_text_after_the_grid_went_dead_gives_the_voltage_at_the_switch(voltage, phrase):
    assert b.power_back_text(30, 3900, voltage, grid_stayed_live=False) == (
        f"💡 Power is back!\nVoltage: {phrase}\nCharge: 30%\nPower was off for 1 h 5 min")


@pytest.mark.parametrize("voltage", [186, 230, 253])
def test_grid_back_text_within_the_norm_says_the_station_takes_the_grid_in_a_minute_or_two(voltage):
    assert b.grid_back_text(voltage) == (
        f"💡 Power is back, the station will take the grid in 1–2 min\nVoltage: {voltage} V")


@pytest.mark.parametrize("voltage, phrase", [
    (185, "185 V, below the norm (186–253 V)"),
    (254, "254 V, above the norm (186–253 V)"),
])
def test_grid_back_text_outside_the_norm_promises_nothing(voltage, phrase):
    assert b.grid_back_text(voltage) == f"💡 Power is back, the station stays on the battery for now\nVoltage: {phrase}"


def test_grid_gone_again_text():
    assert b.grid_gone_again_text(59) == "🔌 Power is off again, the home runs on the battery\nCharge: 59%"


def test_grid_lost_text_says_the_power_is_off_and_how_long_the_station_has_been_on_the_battery():
    assert b.grid_lost_text(91, 139 * 60) == (
        "🔌 Power is off, the home runs on the battery\nCharge: 91%\nOn the battery for 2 h 19 min now")


def test_grid_lost_text_when_the_switch_time_is_unknown():
    assert b.grid_lost_text(91, None) == "🔌 Power is off, the home runs on the battery\nCharge: 91%"


def test_low_battery_text_with_the_grid_live_says_how_long_the_station_has_been_on_the_battery():
    assert b.low_battery_text({"soc": 50, "seconds": 40 * 60, "grid_live": True, "announced": False}) == (
        "🪫 The battery is running down\nCharge: 50%\nOn the battery for 40 min now")


@pytest.mark.parametrize("voltage, phrase", [
    (261, "261 V, above the norm (186–253 V)"),
    (180, "180 V, below the norm (186–253 V)"),
    (250, "250 V"),
])
def test_still_on_battery_text_gives_the_voltage_now_the_charge_and_how_long(voltage, phrase):
    assert b.still_on_battery_text(98, voltage, 75 * 60) == (
        f"⚡ The station is still on the battery, though the grid has voltage\nVoltage: {phrase}\nCharge: 98%"
        "\nOn the battery for 1 h 15 min now")


def day(light, dark, outages, unknown=0, date="2027-01-13", unstable=0):
    return {"date": date, "light": light, "dark": dark, "unstable": unstable, "outages": outages, "unknown": unknown}


def test_day_summary_text_with_outages():
    assert b.day_summary_text(day(14 * 3600 + 20 * 60, 9 * 3600 + 40 * 60, 3)) == (
        "📊 Summary for 13.01\nPower on: 14 h 20 min\nPower off: 9 h 40 min\nOutages: 3")


def test_day_summary_text_of_a_day_with_the_light_on_all_along():
    assert b.day_summary_text(day(24 * 3600, 0, 0, date="2027-01-14")) == "📊 Summary for 14.01\nPower was on all day"


def test_day_summary_text_says_how_long_the_bot_did_not_see_the_station():
    assert b.day_summary_text(day(14 * 3600, 4 * 3600 + 51 * 60, 2, unknown=5 * 3600 + 9 * 60)) == (
        "📊 Summary for 13.01\nPower on: 14 h\nPower off: 4 h 51 min\nOutages: 2\nNo data: 5 h 9 min")


def test_day_summary_text_of_a_day_without_outages_but_with_a_gap_does_not_say_all_day():
    assert b.day_summary_text(day(20 * 3600, 0, 0, unknown=4 * 3600)) == (
        "📊 Summary for 13.01\nPower on: 20 h\nPower off: 0 min\nOutages: 0\nNo data: 4 h")


def test_day_summary_text_says_how_long_the_station_was_on_the_battery_after_leaving_a_live_grid():
    assert b.day_summary_text(day(16 * 3600 + 21 * 60, 7 * 3600 + 39 * 60, 3, unstable=60)) == (
        "📊 Summary for 13.01\nPower on: 16 h 21 min\n  of it, the station on the battery due to voltage swings: 1 min\n"
        "Power off: 7 h 39 min\nOutages: 3")
    assert b.day_summary_text(day(24 * 3600, 0, 0, date="2027-01-15", unstable=12 * 60)) == (
        "📊 Summary for 15.01\nPower was on all day\n  of it, the station on the battery due to voltage swings: 12 min")


def test_day_summary_text_leaves_out_trips_to_the_battery_under_half_a_minute():
    assert b.day_summary_text(day(24 * 3600, 0, 0, unstable=29)) == "📊 Summary for 13.01\nPower was on all day"


@pytest.mark.parametrize("light, dark, unknown", [
    (14 * 3600 + 20 * 60 + 29, 9 * 3600 + 39 * 60 + 31, 0),       # 860.48 + 579.52 min
    (8 * 3600 + 30, 8 * 3600 + 30, 8 * 3600 - 60),                # each half a minute over
    (6 * 3600 + 1 * 60 + 40, 3 * 3600 + 25 * 60 + 40, 14 * 3600 + 32 * 60 + 40),
    (25 * 3600 - 20, 0, 20),                                     # the day the clocks go back
])
def test_day_summary_minutes_add_up_to_the_day(light, dark, unknown):
    minutes = b.whole_minutes([light, dark, unknown])
    assert sum(minutes) == round((light + dark + unknown) / 60)
    assert all(abs(m * 60 - part) < 60 for m, part in zip(minutes, (light, dark, unknown)))


def test_day_summary_text_rounds_so_the_lines_make_the_whole_day():
    assert b.day_summary_text(day(14 * 3600 + 20 * 60 + 29, 9 * 3600 + 39 * 60 + 31, 2)) == (
        "📊 Summary for 13.01\nPower on: 14 h 20 min\nPower off: 9 h 40 min\nOutages: 2")


def test_day_summary_text_leaves_out_less_than_half_a_minute_unknown():
    assert b.day_summary_text(day(24 * 3600 - 29, 0, 0, unknown=29)) == "📊 Summary for 13.01\nPower was on all day"
    assert b.day_summary_text(day(20 * 3600, 4 * 3600 - 29, 1, unknown=29)).count("\n") == 3


@pytest.mark.parametrize("seconds, text", [
    (0, "0 min"),
    (60, "1 min"),
    (89, "1 min"),
    (45 * 60, "45 min"),
    (59 * 60, "59 min"),
    (3600, "1 h"),
    (3660, "1 h 1 min"),
    (8100, "2 h 15 min"),
    (10 * 3600, "10 h"),
    (25 * 3600 + 30 * 60, "25 h 30 min"),
])
def test_format_duration(seconds, text):
    assert b.format_duration(seconds) == text


def test_unreachable_deye_notice():
    text = b.texts["deye_unreachable"].format(since="12.01 17:50", unwatched=b.unwatched_plugs([BOILER, DRYER]))
    assert text == (
        "⚠️ Since 12.01 17:50 I get no data from the Deye Wi-Fi logger: I can't see what the home runs on, and can't "
        "warn about the water heater and the dryer.\n"
        "Check in the Deye Cloud app that the station is online. If it is, the logger may have updated its firmware "
        "and closed local access.")


def test_unreachable_plug_notice_names_the_plug():
    text = b.texts["plug_unreachable"].format(since="12.01 17:50", alias="Laundry dryer")
    assert text == (
        "⚠️ Since 12.01 17:50 I can't reach the plug “Laundry dryer”: I can't see whether it is on, and can't warn "
        "if it needs turning off.\n"
        "Check in the Tapo app that the plug is online, is named “Laundry dryer” and is on the account from the "
        "bot's settings, and that Third-Party Compatibility is on.")
