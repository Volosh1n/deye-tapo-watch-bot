"""The day's summary from the log: the readings in it (logged_readings, read_log_since) and what a day of them
comes to (day_totals). Local time is Europe/Kyiv, as on the Pi (conftest.py).
"""
import gzip
import time
from datetime import date, datetime

import deye_tapo_watch_bot as b

MIN, H = 60, 3600
DAY = date(2027, 1, 15)
GRID, BATTERY = "grid", "battery"


def at(text):
    """A local time "dd.mm.yyyy HH:MM[:SS]" as seconds."""
    return datetime.strptime(text, "%d.%m.%Y %H:%M:%S" if text.count(":") == 2 else "%d.%m.%Y %H:%M").timestamp()


def reading(when, light=True, station=GRID):
    return b.Reading(at(when) if isinstance(when, str) else when, light, station == BATTERY)


def totals_of(*readings, day=DAY):
    return b.day_totals(list(readings), day)


def counts(totals):
    return totals["light"], totals["dark"], totals["outages"]


def every(start, end, step, light=True, station=GRID):
    """Readings from start to end (seconds, both included) every step seconds."""
    return [reading(start + i * step, light, station) for i in range(int((end - start) // step) + 1)]


# --- logged_readings ----------------------------------------------------------------------------

LOG = """\
2027-01-14 16:58:00,272 INFO deye: grid 219.9 V, grid status 1, SOC 100% -> grid
2027-01-14 16:58:02,100 INFO boiler: off
2027-01-14 16:59:00,239 INFO deye: grid 234.5 V, grid status 0, SOC 100% -> battery
2027-01-14 16:59:01,000 INFO sent: ⚡ The station went to the battery, though the grid has voltage
2027-01-14 17:00:00,001 WARNING deye: no answer at 192.168.0.100: timed out
2027-01-14 17:01:00,250 INFO deye: grid 23
""" + "\x00" * 20 + "2027-01-14 17:04:12,500 INFO deye: grid 4.8 V, grid status 0, SOC 99% -> battery\n"


def test_logged_readings_are_the_deye_lines_with_their_times_light_and_station():
    assert list(b.logged_readings(LOG)) == [
        b.Reading(at("14.01.2027 16:58:00") + 0.272, True, False),
        b.Reading(at("14.01.2027 16:59:00") + 0.239, True, True),
        b.Reading(at("14.01.2027 17:04:12") + 0.5, False, True),  # a line cut short and NUL bytes: a power cut
    ]


def test_logged_readings_take_more_than_50_volts_as_the_light():
    lines = "".join(f"2027-01-14 10:0{i}:00,000 INFO deye: grid {volts} V, grid status 1, SOC 9% -> grid\n"
                    for i, volts in enumerate(("50.0", "50.1")))
    assert [r.live for r in b.logged_readings(lines)] == [False, True]


def test_logged_readings_skip_a_time_going_back():
    lines = ("2027-01-14 10:00:00,000 INFO deye: grid 230.0 V, grid status 1, SOC 9% -> grid\n"
             "2027-01-14 09:00:00,000 INFO deye: grid 4.0 V, grid status 0, SOC 9% -> battery\n"
             "2027-01-14 10:01:00,000 INFO deye: grid 230.0 V, grid status 1, SOC 9% -> grid\n")
    assert [r.at for r in b.logged_readings(lines)] == [at("14.01.2027 10:00"), at("14.01.2027 10:01")]


def test_logged_readings_take_the_repeated_hour_when_the_clocks_go_back():
    lines = "".join(f"2027-10-31 03:{minute}:00,000 INFO deye: grid 230.0 V, grid status 1, SOC 9% -> grid\n"
                    for minute in ("58", "59", "00", "01"))  # 04:00 summer time is 03:00 winter time
    times = [r.at for r in b.logged_readings(lines)]
    assert [round(later - earlier) for earlier, later in zip(times, times[1:])] == [60, 60, 60]


# --- read_log_since -----------------------------------------------------------------------------

def write_log(name, *times):
    text = "".join(f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(t))},000 INFO deye: grid 230.0 V, "
                   f"grid status 1, SOC 9% -> grid\n" for t in times)
    path = b.LOG_FILE.with_name(name)
    if name.endswith(".gz"):
        path.write_bytes(gzip.compress(text.encode()))
    else:
        path.write_text(text)


def test_read_log_since_takes_only_the_log_if_it_reaches_back_far_enough():
    write_log("deye_tapo_watch_bot.log.1.gz", at("14.01.2027 23:00"))
    write_log("deye_tapo_watch_bot.log", at("15.01.2027 00:00"), at("15.01.2027 00:01"))
    assert [r.at for r in b.read_log_since(at("15.01.2027 00:00"))] == [at("15.01.2027 00:00"), at("15.01.2027 00:01")]


def test_read_log_since_takes_the_rotated_copies_before_it_as_needed():
    write_log("deye_tapo_watch_bot.log.2.gz", at("13.01.2027 23:00"))
    write_log("deye_tapo_watch_bot.log.1.gz", at("14.01.2027 04:30"))
    write_log("deye_tapo_watch_bot.log", at("15.01.2027 04:30"))
    assert [r.at for r in b.read_log_since(at("14.01.2027 00:00"))] == [
        at("13.01.2027 23:00"), at("14.01.2027 04:30"), at("15.01.2027 04:30")]


def test_read_log_since_stops_at_a_rotated_copy_it_can_not_read():
    b.LOG_FILE.with_name("deye_tapo_watch_bot.log.1.gz").write_bytes(gzip.compress(b"x" * 100)[:20])  # cut short
    write_log("deye_tapo_watch_bot.log", at("15.01.2027 04:30"))
    assert [r.at for r in b.read_log_since(at("14.01.2027 00:00"))] == [at("15.01.2027 04:30")]


def test_logged_readings_since_a_time_skip_what_is_more_than_an_hour_before_it():
    lines = "".join(f"2027-01-14 {hour}:30:00,000 INFO deye: grid 230.0 V, grid status 1, SOC 9% -> grid\n"
                    for hour in ("08", "09", "10"))
    assert [r.at for r in b.logged_readings(lines, at("14.01.2027 10:00"))] == [at("14.01.2027 09:30"), at("14.01.2027 10:30")]


def test_read_log_since_without_a_log():
    assert b.read_log_since(at("15.01.2027 00:00")) == []


# --- day_totals ---------------------------------------------------------------------------------

def test_no_reading_on_the_day_gives_no_totals():
    assert totals_of(reading("14.01.2027 10:00"), reading("16.01.2027 10:00")) is None


def test_a_single_reading_on_the_day_leaves_the_rest_unknown():
    assert totals_of(reading("15.01.2027 10:00")) == {
        "date": "2027-01-15", "light": 0, "dark": 0, "unstable": 0, "outages": 0, "unknown": 24 * H}


def test_the_time_between_readings_goes_as_the_earlier_one_found_it():
    totals = totals_of(*[reading(f"15.01.2027 10:0{i}", light) for i, light in enumerate([True, True, False, False, True])])
    assert counts(totals) == (2 * MIN, 2 * MIN, 1)


def test_each_outage_counts_once():
    totals = totals_of(*[reading(f"15.01.2027 10:0{i}", light) for i, light in enumerate([True, False, False, True, False, True])])
    assert counts(totals) == (2 * MIN, 3 * MIN, 2)


def test_a_first_reading_in_an_outage_counts_it():
    assert counts(totals_of(reading("15.01.2027 10:00", False))) == (0, 0, 1)


def test_up_to_5_minutes_between_readings_is_counted_and_a_longer_gap_is_unknown():
    totals = totals_of(reading("15.01.2027 10:00"), reading("15.01.2027 10:05"), reading("15.01.2027 10:11"),
                       reading("15.01.2027 10:12", False), reading("15.01.2027 10:25", False))
    assert counts(totals) == (6 * MIN, 0, 1)
    assert totals["unknown"] == 24 * H - 6 * MIN


def test_an_outage_seen_on_both_sides_of_a_gap_counts_once():
    assert totals_of(reading("15.01.2027 10:00", False), reading("15.01.2027 12:00", False))["outages"] == 1


def test_light_before_a_gap_and_dark_after_it_is_an_outage():
    assert totals_of(reading("15.01.2027 10:00"), reading("15.01.2027 12:00", False))["outages"] == 1


def test_a_whole_day_with_the_light_on_leaves_nothing_unknown():
    readings = every(at("15.01.2027 00:00"), at("16.01.2027 00:00"), 60)
    assert totals_of(*readings) == {"date": "2027-01-15", "light": 24 * H, "dark": 0, "unstable": 0, "outages": 0,
                                    "unknown": 0}


def test_midnight_splits_the_time_between_the_two_days():
    readings = [reading("15.01.2027 23:00"), reading("15.01.2027 23:57"), reading("15.01.2027 23:58", False),
                reading("16.01.2027 00:01", False), reading("16.01.2027 00:03")]
    assert counts(totals_of(*readings)) == (1 * MIN, 2 * MIN, 1)
    assert counts(totals_of(*readings, day=date(2027, 1, 16))) == (0, 3 * MIN, 1)  # the outage counts in both days


def test_an_outage_ending_right_after_midnight_counts_in_the_new_day():
    readings = [reading("15.01.2027 23:59", False), reading("16.01.2027 00:00:30")]
    assert counts(totals_of(*readings, day=date(2027, 1, 16))) == (0, 30, 1)


def test_an_outage_ending_at_midnight_does_not_count_in_the_new_day():
    readings = [reading("15.01.2027 23:59", False), reading("16.01.2027 00:00"), reading("16.01.2027 00:01")]
    assert counts(totals_of(*readings, day=date(2027, 1, 16))) == (1 * MIN, 0, 0)


def test_the_pi_off_over_midnight_leaves_the_rest_of_the_day_unknown():
    totals = totals_of(reading("15.01.2027 22:58"), reading("15.01.2027 23:00"), reading("16.01.2027 01:00", False))
    assert (totals["light"], totals["unknown"]) == (2 * MIN, 24 * H - 2 * MIN)


def local_midnight(year, month, day):
    return time.mktime((year, month, day, 0, 0, 0, 0, 0, -1))


def test_a_whole_day_when_the_clocks_change_leaves_nothing_unknown():
    for first, second in (((2027, 3, 28), (2027, 3, 29)), ((2027, 10, 31), (2027, 11, 1))):
        start, end = local_midnight(*first), local_midnight(*second)
        totals = b.day_totals(every(start, end, 60), date(*first))
        assert (totals["light"], totals["unknown"]) == (end - start, 0)
        assert b.day_summary_text(totals).endswith("Power was on all day")


# On the battery with the light on: the station left a live grid ("unstable"), or it waits after the light is back.

def test_the_station_leaving_a_live_grid_is_unstable_light():
    totals = totals_of(reading("15.01.2027 16:58"), reading("15.01.2027 16:59", station=BATTERY),
                       reading("15.01.2027 17:00", station=BATTERY), reading("15.01.2027 17:01"))
    assert (totals["light"], totals["unstable"], totals["outages"]) == (3 * MIN, 2 * MIN, 0)


def test_the_minutes_the_station_waits_after_the_light_is_back_are_plain_light():
    # Real readings: the light went at 13:20, came back at 13:21, the station took the grid at 13:23.
    totals = totals_of(reading("15.01.2027 13:20", False, BATTERY), reading("15.01.2027 13:21", True, BATTERY),
                       reading("15.01.2027 13:22", True, BATTERY), reading("15.01.2027 13:23"))
    assert (totals["light"], totals["unstable"], totals["dark"]) == (2 * MIN, 0, 1 * MIN)


def test_after_leaving_a_live_grid_the_grid_going_dead_ends_the_unstable_light():
    # Real readings: left a live grid at 16:59, back on it at 17:00, then the light went at 17:01 and came back at 17:24.
    totals = totals_of(reading("15.01.2027 16:58"), reading("15.01.2027 16:59", station=BATTERY),
                       reading("15.01.2027 17:00", False, BATTERY), reading("15.01.2027 17:01", True, BATTERY),
                       reading("15.01.2027 17:02"))
    assert (totals["unstable"], totals["dark"], totals["outages"]) == (1 * MIN, 1 * MIN, 1)


def test_on_the_battery_with_the_light_on_after_a_gap_is_plain_light():
    totals = totals_of(reading("15.01.2027 10:00"), reading("15.01.2027 10:30", station=BATTERY),
                       reading("15.01.2027 10:31", station=BATTERY))
    assert totals["unstable"] == 0 and totals["light"] == 1 * MIN
