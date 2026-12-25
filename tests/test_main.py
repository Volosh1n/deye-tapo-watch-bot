"""Whole runs of the real main() on the fake home network (home.py), minute by minute."""
import datetime
import gzip
import json
import logging
import os
import time
import zoneinfo
from pathlib import Path

import pytest
from kasa import Credentials

import deye_tapo_watch_bot as b
from home import BOILER, BOILER_IP, BROADCAST, DRYER, DRYER_IP, ENV, LOGGER_IP, TELEGRAM, TapoPlug

MIN, H = 60, 3600


def low(soc, seconds, grid_live=False):
    """The low battery message: the texts themselves are checked in test_messages.py."""
    return b.low_battery_text({"soc": soc, "seconds": seconds, "grid_live": grid_live})


def charged(start, seconds):
    return b.charged_text({"from": start, "seconds": seconds})


def shown(seconds):
    """A time as the first line of a message shows it."""
    return time.strftime("%H:%M", time.localtime(seconds))


class World:
    """The home: what the station and the plugs show, and which devices are on the network."""

    def __init__(self, clock, home):
        self.clock, self.home = clock, home
        self.on_battery, self.soc = False, 97
        self.voltage = None  # None: the usual 4.8 V on the battery, 215 V on the grid
        self.plugs = {"boiler": False, "dryer": False}
        self.deye_down, self.plugs_down, self.telegram_down = False, set(), False
        self.logger_ip = LOGGER_IP
        self.plug_ips = {"boiler": BOILER_IP, "dryer": DRYER_IP}
        self.strangers = {}  # IP → a device that isn't ours

    def place_devices(self):
        home = self.home
        voltage = self.voltage if self.voltage is not None else 4.8 if self.on_battery else 215.0
        home.logger.show(voltage, 0 if self.on_battery else 1, self.soc)
        home.hosts.clear()
        home.hosts.update(self.strangers)
        if not self.telegram_down:
            home.hosts[TELEGRAM] = home.telegram
        if not self.deye_down:
            home.hosts[self.logger_ip] = home.logger
        for key, plug in (("boiler", home.boiler), ("dryer", home.dryer)):
            plug.is_on = self.plugs[key]
            if key not in self.plugs_down:
                home.hosts[self.plug_ips[key]] = plug

    def run(self, minutes=1, **changes):
        """Advance the clock, change the world, run the job once; return the messages it sent."""
        self.clock.advance(60 * minutes)
        for name, value in changes.items():
            if name in self.plugs:
                self.plugs[name] = value
            else:
                setattr(self, name, value)
        self.place_devices()
        before = len(self.home.telegram.requests)
        b.main()
        self.plugs = {"boiler": self.home.boiler.is_on, "dryer": self.home.dryer.is_on}  # the bot may turn one off
        if b.STATE_FILE.exists():  # what the bot writes must pass its own check of state.json
            assert b.load_state() == json.loads(b.STATE_FILE.read_text())
        return self.messages(self.home.telegram.requests[before:])

    def messages(self, requests):
        """The texts Telegram took, the same for both chats, without the time on their first line.

        Those times are left in .times.
        """
        texts = {chat_id: [r.text for r in requests if r.chat_id == chat_id] for chat_id in ("111", "222")}
        assert texts["111"] == texts["222"]
        self.times = [text.split("\n", 1)[0] for text in texts["111"]]
        return [text.split("\n", 1)[1] for text in texts["111"]]

    @property
    def deye_reads(self):
        """The hosts the bot asked for registers (the port scan of a search only opens connections)."""
        return [c.host for c in self.home.connections_to(b.LOGGER_PORT) if c.received]

    @property
    def plug_reads(self):
        """The hosts the bot looked for a plug at."""
        return [host for host in self.home.discoveries if host != BROADCAST]

    @property
    def state(self):
        return json.loads(b.STATE_FILE.read_text())


@pytest.fixture
def world(home, clock):
    """The home, with the bot's log written to LOG_FILE as the service writes it."""
    handler = logging.FileHandler(b.LOG_FILE, encoding="utf-8")
    handler.setFormatter(logging.Formatter(b.LOG_FORMAT))
    level = b.log.level
    b.log.addHandler(handler)
    b.log.setLevel(logging.INFO)
    yield World(clock, home)
    b.log.removeHandler(handler)
    b.log.setLevel(level)
    handler.close()


# --- the agreed behaviour, step by step ---------------------------------------------------------

def test_an_outage_with_plugs_left_on(world):
    assert world.run() == []  # first run, on the grid
    assert world.run(on_battery=True, boiler=True) == [b.power_off_text(97, [BOILER], None)]
    assert world.run() == [b.alert_text([BOILER], 97)]  # only about the plugs from now on
    assert world.run(soc=95, dryer=True) == [b.alert_text([BOILER, DRYER], 95)]
    assert world.run(boiler=False) == [b.alert_text([DRYER], 95)]
    assert world.run(dryer=False) == []
    assert world.run(minutes=60) == []
    assert world.run(minutes=71, on_battery=False, soc=80) == [b.power_back_text(80, 2 * H + 15 * MIN, 215)]
    assert world.run() == []


def test_an_outage_with_everything_off(world):
    world.run()
    assert world.run(on_battery=True) == [b.power_off_text(97, [], None)]
    assert world.run() == [] and world.run(minutes=30) == []
    assert world.run(minutes=14, on_battery=False) == [b.power_back_text(97, 45 * MIN, 215)]


def test_both_plugs_on_when_the_power_goes_off(world):
    world.run()
    assert world.run(on_battery=True, boiler=True, dryer=True) == [
        b.power_off_text(97, [BOILER, DRYER], None)]


def test_a_plug_turned_on_during_an_outage_is_reported_every_minute(world):
    world.run()
    world.run(on_battery=True)
    assert world.run(dryer=True) == [b.alert_text([DRYER], 97)]
    assert world.run() == [b.alert_text([DRYER], 97)]


def test_plugs_on_while_the_grid_is_up_are_fine(world):
    assert world.run(boiler=True, dryer=True) == []
    assert world.run() == []


def test_first_run_in_the_middle_of_an_outage(world):
    assert world.run(on_battery=True) == []  # its start is unknown
    assert world.run(boiler=True) == [b.alert_text([BOILER], 97)]
    assert world.run(on_battery=False) == [b.power_back_text(97, None, 215)]  # so no "Power was off for"


def test_first_run_in_an_outage_with_a_plug_on_alerts_at_once(world):
    assert world.run(on_battery=True, dryer=True) == [b.alert_text([DRYER], 97)]


def test_a_short_dip_is_announced_both_ways(world):
    world.run()
    assert world.run(on_battery=True) == [b.power_off_text(97, [], None)]
    assert world.run(on_battery=False) == [b.power_back_text(97, MIN, 215)]


def test_the_next_power_off_says_how_long_the_power_was_on(world):
    world.run()
    world.run(on_battery=True)
    assert world.run(minutes=30, on_battery=False) == [b.power_back_text(97, 30 * MIN, 215)]
    assert world.run(minutes=330, on_battery=True, boiler=True) == [
        b.power_off_text(97, [BOILER], 5 * H + 30 * MIN)]
    assert world.run() == [b.alert_text([BOILER], 97)]
    assert world.run(minutes=44, boiler=False, on_battery=False) == [b.power_back_text(97, 45 * MIN, 215)]


def test_after_charging_with_outages_the_last_uninterrupted_charge_is_reported(world):
    """SOC and grid as in the Pi log: charging from 18% with two outages, then from 30% to full."""
    world.run(soc=100)
    charges = []
    for minutes, on_battery, soc in [
        (1, True, 100), (60, True, 18),  # the long outage
        (20, False, 18), (37, False, 39),  # 17:20 power back
        (2, True, 39), (3, True, 35),  # 17:59 off again
        (1, False, 35), (5, False, 38),  # 18:03 back
        (2, True, 37), (60, True, 30),  # 18:10 off again
        (5, False, 30), (50, False, 61), (62, False, 100),  # 19:15 back, 21:07 full
        (1, False, 100), (60, False, 100),
    ]:
        charges += [m for m in world.run(minutes=minutes, on_battery=on_battery, soc=soc) if m.startswith("🔋")]
    assert charges == [charged(30, H + 52 * MIN)]


def test_full_charge_message_is_retried_when_telegram_is_down(world):
    world.run(soc=100)
    world.run(soc=80)
    assert world.run(minutes=30, soc=100, telegram_down=True) == []
    assert world.run(telegram_down=False) == [charged(80, 30 * MIN)]
    assert world.times == [shown(world.clock.now)]
    assert world.run() == []


def test_a_top_up_from_97_is_reported_and_full_charges_come_without_a_sound(world):
    world.run(soc=99)
    world.run(on_battery=True, soc=97)
    world.run(on_battery=False)
    assert world.run(minutes=13, soc=100) == [charged(97, 13 * MIN)]
    assert [(r.text.split()[1], r.silent) for r in world.home.telegram.requests] == [
        ("🔌", False), ("🔌", False), ("💡", False), ("💡", False), ("🔋", True), ("🔋", True)]


def test_power_off_and_full_charge_in_one_run_send_both(world):
    world.run(soc=100)
    world.run(soc=90)
    assert world.run(minutes=20, soc=100, on_battery=True) == [b.power_off_text(100, [], None), charged(90, 20 * MIN)]


def test_a_charge_is_measured_across_minutes_without_deye(world):
    world.run(soc=100)
    world.run(soc=60)
    assert world.run(minutes=30, deye_down=True) == []
    assert world.run(minutes=30, deye_down=False, soc=100) == [charged(60, H)]


def test_a_charge_under_way_at_the_first_run_is_reported_without_details(world):
    assert world.run(soc=50) == []
    assert world.run(minutes=80, soc=100) == [charged(50, None)]


# --- the battery running down: 50, 40, 30, 20, 10, 5% ---------------------------------------------

def test_an_outage_that_runs_the_battery_down(world):
    world.run()
    assert world.run(on_battery=True, soc=80) == [b.power_off_text(80, [], None)]
    assert world.run(minutes=60, soc=51) == []
    assert world.run(minutes=30, soc=50) == [low(50, H + 30 * MIN)]
    assert world.run(soc=49) == []
    assert world.run(minutes=60, soc=40) == [low(40, 2 * H + 31 * MIN)]
    assert world.run(minutes=60, soc=30) == [low(30, 3 * H + 31 * MIN)]
    assert world.run(on_battery=False) == [b.power_back_text(30, 3 * H + 32 * MIN, 215)]


def test_an_outage_that_begins_at_45_skips_50(world):
    world.run()
    assert world.run(on_battery=True, soc=45) == [b.power_off_text(45, [], None)]
    assert world.run(minutes=60, soc=40) == [low(40, H)]
    assert world.run(minutes=60, soc=30) == [low(30, 2 * H)]


def test_low_battery_comes_after_the_plug_alert(world):
    world.run()
    world.run(on_battery=True, soc=60)
    assert world.run(minutes=10, soc=50, boiler=True) == [b.alert_text([BOILER], 50), low(50, 10 * MIN)]
    assert world.run() == [b.alert_text([BOILER], 50)]


def test_only_the_latest_level_is_retried_with_what_the_bot_saw(world):
    world.run()
    world.run(on_battery=True, soc=60)
    assert world.run(minutes=10, soc=50, telegram_down=True) == []
    assert world.run(minutes=10, soc=40) == []
    assert world.run(minutes=5, soc=38, telegram_down=False) == [low(40, 20 * MIN)]
    assert world.run(soc=37) == []


def test_a_reboot_across_a_level_announces_it_at_the_first_check(world):
    world.run()
    world.run(on_battery=True, soc=60)
    world.run(minutes=10, soc=52)
    assert world.run(minutes=8, soc=47) == [low(47, 18 * MIN)]


# --- the station leaves a live grid on its own: the grid voltage says so ------------------------

def test_the_station_leaving_a_live_grid_three_times_in_a_night(world):
    world.run(voltage=220.9, soc=99)                                                        # 01:23
    assert world.run(on_battery=True, voltage=239.5) == [b.power_off_text(99, [], None, 240)]
    assert world.run(voltage=254.5) == [] and world.run(voltage=240.2) == []
    assert world.run(on_battery=False, voltage=236.8) == [b.power_back_text(99, 3 * MIN, 237, grid_stayed_live=True)]
    assert world.run(minutes=15, on_battery=True, voltage=250.1) == [                       # 01:42
        b.power_off_text(99, [], 15 * MIN, 250)]
    assert world.run(on_battery=False, voltage=245.0) == [b.power_back_text(99, MIN, 245, grid_stayed_live=True)]
    assert world.run(minutes=14, on_battery=True, voltage=258.8) == [                       # 01:57
        b.power_off_text(99, [], 14 * MIN, 259)]
    assert world.run(voltage=257.7) == [] and world.run(voltage=249.5) == []
    assert world.run(on_battery=False, voltage=247.9) == [b.power_back_text(99, 3 * MIN, 248, grid_stayed_live=True)]


def test_low_voltage_and_then_the_grid_gone(world):
    world.run(voltage=202.4, soc=36)                                                        # 18:05
    assert world.run(minutes=5, on_battery=True, voltage=194.7, soc=39) == [                # 18:10
        b.power_off_text(39, [], None, 195)]
    for voltage, soc in ((185.1, 38), (182.4, 37), (181.5, 36), (182.1, 35)):
        assert world.run(voltage=voltage, soc=soc) == []
    assert world.run(voltage=5.0, soc=34) == [b.grid_lost_text(34, 5 * MIN)]        # 18:15, the grid is gone
    assert world.run(minutes=55, voltage=4.8, soc=30) == [low(30, 55 * MIN)]        # the power is off since 18:15
    assert world.run(minutes=5, on_battery=False, voltage=231.3) == [b.power_back_text(30, H, 231)]


def test_on_a_live_grid_the_battery_running_down_says_how_long_the_station_has_been_on_it(world):
    world.run(voltage=230.0)
    world.run(on_battery=True, voltage=262.0, soc=55)
    assert world.run(minutes=40, voltage=261.0, soc=50) == [
        low(50, 40 * MIN, grid_live=True), b.still_on_battery_text(50, 261, 40 * MIN)]


def test_a_retried_live_grid_message_keeps_the_voltage_of_the_switch(world):
    world.run(voltage=230.6)
    assert world.run(on_battery=True, voltage=258.8, telegram_down=True) == []
    assert world.run(voltage=240.0, telegram_down=False) == [
        b.power_off_text(97, [], None, 259)]


def test_a_retried_return_from_a_live_grid_still_says_the_station_came_back(world):
    world.run(voltage=230.6)
    world.run(on_battery=True, voltage=258.8)
    assert world.run(minutes=2, on_battery=False, voltage=247.9, telegram_down=True) == []
    assert world.run(voltage=231.0, telegram_down=False) == [b.power_back_text(97, 2 * MIN, 248, grid_stayed_live=True)]


# --- a long stay on the battery while the grid has voltage: a silent reminder every 15 minutes ----

def test_on_a_live_grid_a_reminder_every_15_minutes_with_the_voltage_then(world):
    world.run(voltage=245.0, soc=99)                                                        # 18:36
    assert world.run(on_battery=True, voltage=252.6) == [b.power_off_text(99, [], None, 253)]
    for _ in range(14):
        assert world.run(voltage=261.7) == []
    assert world.run(voltage=260.4) == [b.still_on_battery_text(99, 260, 15 * MIN)]  # 18:52
    assert world.run(minutes=14, voltage=262.7, soc=98) == []
    assert world.run(voltage=258.3) == [b.still_on_battery_text(98, 258, 30 * MIN)]
    assert world.run(minutes=15, voltage=250.6) == [b.still_on_battery_text(98, 251, 45 * MIN)]
    assert world.run(minutes=5, on_battery=False, voltage=236.0) == [
        b.power_back_text(98, 50 * MIN, 236, grid_stayed_live=True)]


def test_the_reminders_come_without_a_sound_and_the_switches_with_one(world):
    world.run(voltage=230.0)
    world.run(on_battery=True, voltage=258.0)
    world.run(minutes=15)
    world.run(on_battery=False, voltage=240.0)
    requests = world.home.telegram.requests
    assert [(r.text.split()[1], r.silent) for r in requests] == [
        ("⚡", False), ("⚡", False), ("⚡", True), ("⚡", True), ("💡", False), ("💡", False)]
    assert requests[2].text.endswith(b.still_on_battery_text(97, 258, 15 * MIN))


def test_a_reminder_telegram_did_not_take_comes_at_the_next_check(world):
    world.run(voltage=230.0)
    world.run(on_battery=True, voltage=258.0)
    assert world.run(minutes=15, telegram_down=True) == []
    assert world.run(telegram_down=False) == [b.still_on_battery_text(97, 258, 16 * MIN)]
    assert world.run(minutes=13) == []
    assert world.run() == [b.still_on_battery_text(97, 258, 30 * MIN)]


def test_after_a_gap_in_the_checks_only_the_latest_reminder_comes(world):
    world.run(voltage=230.0)
    world.run(on_battery=True, voltage=258.0)
    assert world.run(minutes=50) == [b.still_on_battery_text(97, 258, 50 * MIN)]  # the Pi was off
    assert world.run(minutes=9) == []
    assert world.run() == [b.still_on_battery_text(97, 258, H)]


def test_a_check_a_fraction_of_a_second_early_still_reminds_on_the_15th_minute(world):
    world.run(voltage=230.0)
    world.clock.advance(0.7)  # the check that saw the switch ran late
    world.run(on_battery=True, voltage=258.0)
    world.clock.advance(-1.2)  # and the one 15 minutes later runs early
    assert world.run(minutes=15) == [b.still_on_battery_text(97, 258, 15 * MIN)]


def test_the_next_stay_on_the_battery_counts_its_own_15_minutes(world):
    world.run(voltage=230.0)
    world.run(on_battery=True, voltage=258.0)
    assert world.run(minutes=20) == [b.still_on_battery_text(97, 258, 20 * MIN)]
    world.run(on_battery=False, voltage=240.0)
    world.run(minutes=5, on_battery=True, voltage=258.0)
    assert world.run(minutes=14) == []
    assert world.run() == [b.still_on_battery_text(97, 258, 15 * MIN)]


def test_once_the_grid_has_gone_dead_its_voltage_coming_back_is_the_light_back_not_a_reminder(world):
    world.run(voltage=202.0)
    world.run(on_battery=True, voltage=195.0)
    assert world.run(minutes=5, voltage=5.0) == [b.grid_lost_text(97, 5 * MIN)]
    assert world.run(minutes=10) == []
    assert world.run(minutes=15, voltage=231.0) == [b.grid_back_text(231)]  # the station has not taken the grid back yet
    assert world.run(minutes=15) == []


def test_no_reminder_when_the_bot_starts_with_the_station_already_on_the_battery(world):
    assert world.run(on_battery=True, voltage=258.0) == []  # how long it has been on the battery is unknown
    assert world.run(minutes=15) == [] and world.run(minutes=15) == []


def test_no_reminder_in_an_ordinary_outage(world):
    world.run()
    world.run(on_battery=True)
    assert world.run(minutes=15) == [] and world.run(minutes=15) == []


# --- the power goes off while the station is on the battery with the grid up ----------------------

def test_the_power_going_off_while_the_station_is_on_the_battery_with_the_grid_up(world):
    world.run(voltage=252.9, soc=99)                                                         # 23:24
    assert world.run(on_battery=True, voltage=254.2) == [b.power_off_text(99, [], None, 254)]  # 23:25
    world.run(minutes=14, voltage=258.0)
    assert world.run(voltage=258.0, soc=98) == [b.still_on_battery_text(98, 258, 15 * MIN)]    # 23:40
    assert world.run(voltage=4.8, soc=97) == [b.grid_lost_text(97, 16 * MIN)]                # 23:41, the grid is dead
    assert world.times == [shown(world.clock.now)]
    assert [r.silent for r in world.home.telegram.requests[-2:]] == [False, False]
    assert world.run(minutes=15) == [] and world.run(minutes=15) == []        # no reminders: the grid is dead
    assert world.run(minutes=30, voltage=231.0) == [b.grid_back_text(231)]
    assert world.run(on_battery=False) == [b.power_back_text(97, 61 * MIN, 231)]             # off since 23:41


def test_a_power_off_on_the_battery_telegram_did_not_take_is_retried_with_its_time(world):
    world.run(voltage=230.0)
    world.run(on_battery=True, voltage=258.0)
    assert world.run(minutes=10, voltage=4.8, telegram_down=True) == []
    went_off = world.clock.now
    assert world.run(telegram_down=False) == [b.grid_lost_text(97, 10 * MIN)]
    assert world.times == [shown(went_off)]
    assert world.run() == []


def test_after_a_power_off_on_the_battery_the_light_comes_and_goes_as_after_any_outage(world):
    world.run(voltage=230.0)
    world.run(on_battery=True, voltage=258.0, soc=90)
    assert world.run(minutes=30, voltage=4.8) == [b.grid_lost_text(90, 30 * MIN)]
    assert world.run(minutes=20, voltage=262.0) == [b.grid_back_text(262)]
    assert world.run(voltage=4.9, soc=89) == [b.grid_gone_again_text(89)]
    assert world.run(minutes=9, voltage=229.0) == [b.grid_back_text(229)]
    assert world.run(on_battery=False) == [b.power_back_text(89, 31 * MIN, 229)]


def test_a_first_run_on_the_battery_with_the_grid_up_still_says_the_power_off_and_counts_it(world):
    assert world.run(on_battery=True, voltage=258.0) == []
    assert world.run(minutes=10, voltage=4.8) == [b.grid_lost_text(97, None)]  # how long on the battery is unknown
    assert world.run(minutes=5, on_battery=False, voltage=230.0) == [b.power_back_text(97, 5 * MIN, 230)]


# --- the light comes back a minute or two before the station takes the grid back ----------------

def test_the_light_back_while_the_station_waits_then_the_usual_message(world):
    world.run(soc=39)
    world.run(on_battery=True, voltage=4.7)
    assert world.run(minutes=30, voltage=230.2) == [b.grid_back_text(230)]                   # 23:06
    assert world.times == [shown(world.clock.now)]
    assert world.run(voltage=231.4) == []                                       # still waiting: said once
    assert world.run(on_battery=False, voltage=229.8) == [b.power_back_text(39, 32 * MIN, 230)]    # 23:08
    assert world.run() == []


def test_the_light_back_and_the_switch_both_come_with_a_sound(world):
    world.run()
    world.run(on_battery=True)
    world.run(minutes=10, voltage=230.0)
    world.run(on_battery=False)
    assert [(r.text.split()[1], r.silent) for r in world.home.telegram.requests] == [
        ("🔌", False), ("🔌", False), ("💡", False), ("💡", False), ("💡", False), ("💡", False)]


def test_the_light_gone_again_before_the_station_takes_the_grid_is_said_and_so_is_its_return(world):
    world.run()
    world.run(on_battery=True, soc=60)
    assert world.run(minutes=20, voltage=231.0) == [b.grid_back_text(231)]
    assert world.run(voltage=4.9, soc=59) == [b.grid_gone_again_text(59)]
    assert world.run(minutes=10) == []
    assert world.run(voltage=228.0) == [b.grid_back_text(228)]
    assert world.run(on_battery=False) == [b.power_back_text(59, 33 * MIN, 228)]


def test_a_station_that_takes_the_grid_within_the_minute_gives_only_the_usual_message(world):
    world.run()
    world.run(on_battery=True)
    assert world.run(minutes=20, on_battery=False, voltage=230.0) == [b.power_back_text(97, 20 * MIN, 230)]


def test_a_light_back_telegram_did_not_take_is_retried_with_the_time_it_came_back(world):
    world.run()
    world.run(on_battery=True)
    assert world.run(minutes=20, voltage=231.0, telegram_down=True) == []
    came_back = world.clock.now
    assert world.run(voltage=233.0, telegram_down=False) == [b.grid_back_text(231)]
    assert world.times == [shown(came_back)]
    assert world.run() == []


def test_a_light_back_gone_again_before_telegram_took_it_leaves_nothing_to_say(world):
    world.run()
    world.run(on_battery=True)
    assert world.run(minutes=20, voltage=231.0, telegram_down=True) == []
    assert world.run(voltage=4.9, telegram_down=False) == []
    assert world.run() == []
    assert world.run(voltage=229.0) == [b.grid_back_text(229)]


def test_a_light_gone_again_telegram_did_not_take_and_back_before_the_retry_leaves_nothing_to_say(world):
    world.run()
    world.run(on_battery=True)
    assert world.run(minutes=20, voltage=231.0) == [b.grid_back_text(231)]
    assert world.run(voltage=4.9, telegram_down=True) == []
    assert world.run(voltage=230.0, telegram_down=False) == []  # the chats already know the light is back
    assert world.run(on_battery=False) == [b.power_back_text(97, 23 * MIN, 230)]


def test_the_light_back_waits_for_the_power_off_message_telegram_did_not_take(world):
    world.run()
    assert world.run(on_battery=True, telegram_down=True) == []
    assert world.run(minutes=20, voltage=231.0) == []
    assert world.run(telegram_down=False) == [b.power_off_text(97, [], None)]
    assert world.run() == [b.grid_back_text(231)]


def test_the_plug_alerts_go_on_while_the_station_waits_after_the_light_back(world):
    world.run()
    world.run(on_battery=True, boiler=True)
    assert world.run(minutes=5, voltage=230.0) == [b.grid_back_text(230), b.alert_text([BOILER], 97)]
    assert world.run() == [b.alert_text([BOILER], 97)]
    assert world.run(on_battery=False) == [b.power_back_text(97, 7 * MIN, 230)]


def test_the_light_back_survives_a_reboot_while_the_station_waits(world):
    world.run()
    world.run(on_battery=True)
    world.run(minutes=20, voltage=231.0)
    assert world.run(minutes=3) == []  # back after a reboot: nothing is announced again
    assert world.run(on_battery=False) == [b.power_back_text(97, 24 * MIN, 231)]


def test_first_run_in_an_outage_still_announces_the_light_back(world):
    assert world.run(on_battery=True) == []
    assert world.run(minutes=10, voltage=232.0) == [b.grid_back_text(232)]


# --- the Pi reboots: nothing is kept in memory, every check starts from state.json, -------------
# --- so to the bot a reboot is just a few minutes without checks ---------------------------------

def test_a_reboot_during_an_outage_keeps_its_start(world):
    world.run()
    world.run(on_battery=True)
    world.run(minutes=30)
    assert world.run(minutes=6) == []  # back after a reboot: nothing is announced again
    assert world.run(minutes=84, on_battery=False) == [b.power_back_text(97, 2 * H, 215)]


def test_a_reboot_while_the_power_is_on_keeps_its_start(world):
    world.run()
    world.run(on_battery=True)
    world.run(minutes=10, on_battery=False)
    assert world.run(minutes=6) == []
    assert world.run(minutes=114, on_battery=True) == [b.power_off_text(97, [], 2 * H)]


def test_a_reboot_during_a_charge_keeps_its_start(world):
    world.run(soc=100)
    world.run(soc=40)
    world.run(minutes=30, soc=60)
    assert world.run(minutes=6, soc=65) == []
    assert world.run(minutes=84, soc=100) == [charged(40, 2 * H)]


def test_a_switch_while_the_pi_was_off_is_announced_at_the_first_check_and_counted_up_to_it(world):
    world.run()
    world.run(on_battery=True)
    world.run(minutes=30)
    assert world.run(minutes=10, on_battery=False) == [b.power_back_text(97, 40 * MIN, 215)]


# --- Telegram trouble ---------------------------------------------------------------------------

def test_power_off_message_is_retried_with_the_current_plugs_and_the_time_of_the_switch(world):
    world.run()
    assert world.run(on_battery=True, telegram_down=True) == []
    went_off = world.clock.now
    assert world.run(telegram_down=False, dryer=True) == [b.power_off_text(97, [DRYER], None)]
    assert world.times == [shown(went_off)]
    assert world.run() == [b.alert_text([DRYER], 97)]
    assert world.times == [shown(world.clock.now)]  # the alerts show the time they are sent
    assert world.run(minutes=13, dryer=False, on_battery=False) == [b.power_back_text(97, 15 * MIN, 215)]


def test_a_retried_power_off_counts_the_power_up_to_the_switch(world):
    world.run()
    world.run(on_battery=True)
    world.run(minutes=10, on_battery=False)
    assert world.run(minutes=120, on_battery=True, telegram_down=True) == []
    assert world.run(minutes=3, telegram_down=False) == [b.power_off_text(97, [], 2 * H)]


def test_power_back_message_is_retried_until_it_goes_through_with_the_time_the_light_came_back(world):
    world.run()
    world.run(on_battery=True)
    assert world.run(minutes=30, on_battery=False, telegram_down=True) == []
    came_back = world.clock.now
    assert world.run(minutes=5) == []
    assert world.run(telegram_down=False) == [b.power_back_text(97, 30 * MIN, 215)]
    assert world.times == [shown(came_back)] != [shown(world.clock.now)]
    assert world.run() == []


def test_a_retried_power_back_message_keeps_the_voltage_of_the_switch(world):
    world.run()
    world.run(on_battery=True)
    assert world.run(minutes=30, on_battery=False, voltage=228.4, telegram_down=True) == []
    assert world.run(voltage=236.0, telegram_down=False) == [b.power_back_text(97, 30 * MIN, 228)]


def test_a_lost_plug_alert_just_comes_again_next_minute(world):
    world.run()
    world.run(on_battery=True)
    assert world.run(boiler=True, telegram_down=True) == []
    assert world.run(telegram_down=False) == [b.alert_text([BOILER], 97)]


# --- devices that don't answer ------------------------------------------------------------------

def test_without_deye_nothing_is_sent_and_the_plugs_are_still_checked(world):
    world.run()
    assert world.run(deye_down=True, on_battery=True, boiler=True) == []
    assert world.plug_reads[-2:] == ["192.168.0.101", "192.168.0.110"]
    assert world.state["power"]["on_battery"] is False
    assert world.run(deye_down=False) == [b.power_off_text(97, [BOILER], None)]


def test_deye_silent_for_3_hours_gives_one_notice_a_day(world):
    world.run()
    started = world.clock.now + 60
    assert world.run(deye_down=True) == []
    assert world.run(minutes=179) == []
    (notice,) = world.run()
    assert notice == b.texts["deye_unreachable"].format(
        since=time.strftime("%d.%m %H:%M", time.localtime(started)), unwatched=b.unwatched_plugs([BOILER, DRYER]))
    assert world.run() == []
    # The day is summed up after midnight with what little was seen of it: one reading at 10:01.
    assert world.run(minutes=23 * 60) == [b.day_summary_text(day("2027-01-15", 0, unknown=24 * H))]
    assert world.run(minutes=59) == [notice]
    assert world.run(deye_down=False) == []
    assert "failing_since" not in world.state["deye"]


def test_a_silent_plug_is_left_out_of_the_alerts(world):
    world.run()
    assert world.run(on_battery=True, boiler=True, dryer=True, plugs_down={"boiler"}) == [
        b.power_off_text(97, [DRYER], None)]
    assert world.run() == [b.alert_text([DRYER], 97)]
    assert world.run(plugs_down=set()) == [b.alert_text([BOILER, DRYER], 97)]


def test_a_plug_silent_for_3_hours_gives_a_notice_with_its_name(world):
    world.run()
    world.run(plugs_down={"dryer"})
    started = world.clock.now
    world.run(minutes=179)
    (notice,) = world.run()
    since = time.strftime("%d.%m %H:%M", time.localtime(started))
    assert notice == b.texts["plug_unreachable"].format(since=since, alias="Laundry dryer")


def test_power_back_is_announced_even_if_a_plug_is_silent(world):
    world.run()
    world.run(on_battery=True)
    assert world.run(on_battery=False, plugs_down={"boiler", "dryer"}) == [b.power_back_text(97, MIN, 215)]


# --- IPs and state.json -------------------------------------------------------------------------

def test_the_first_run_finds_every_device_itself_and_reads_it_there_next_time(world):
    world.run()  # no IPs known yet: .env has none
    assert world.deye_reads == [LOGGER_IP] and len(world.home.loop_attempts) == 254  # after a scan of the subnet
    assert world.home.discoveries == [BROADCAST, BROADCAST]  # each plug by its name
    state = world.state
    assert (state["deye"]["host"], state["boiler"]["host"], state["dryer"]["host"]) == (LOGGER_IP, BOILER_IP, DRYER_IP)

    world.run()
    assert world.deye_reads == [LOGGER_IP] * 2 and len(world.home.loop_attempts) == 254  # no scan this time
    assert world.home.discoveries[2:] == [BOILER_IP, DRYER_IP]


def test_a_plug_that_moved_is_found_by_name_and_read_there_next_time(world):
    world.run()  # finds both plugs and remembers where
    world.plug_ips["boiler"] = "192.168.0.150"  # the router gave the boiler another IP
    world.run()
    # boiler at its old IP, the search for it (the dryer answers too, by another name), the dryer
    assert world.home.discoveries[2:] == [BOILER_IP, BROADCAST, DRYER_IP]
    assert world.state["boiler"]["host"] == "192.168.0.150"

    world.run()
    assert world.home.discoveries[-2:] == ["192.168.0.150", DRYER_IP]


def test_a_plug_whose_old_ip_went_to_a_plug_of_another_account_is_found_by_name(world):
    # After a restart the router handed out the IPs anew, and the boiler's went to a plug of another account
    world.run()
    world.plug_ips["boiler"] = "192.168.0.104"
    world.strangers[BOILER_IP] = TapoPlug("?", account=Credentials("other@example.com", "another"))
    assert world.run(on_battery=True, boiler=True) == [b.power_off_text(97, [BOILER], None)]
    assert world.state["boiler"]["host"] == "192.168.0.104"


def test_the_logger_that_moved_is_found_by_the_search(world):
    world.logger_ip = "192.168.0.120"
    world.run()
    assert world.deye_reads == ["192.168.0.120"]  # nothing to read at the old IP from .env
    assert world.state["deye"]["host"] == "192.168.0.120"
    assert world.run(on_battery=True) == [b.power_off_text(97, [], None)]
    assert world.deye_reads[-1] == "192.168.0.120"


def test_the_settings_come_from_the_env_file(world, monkeypatch):
    for name in ENV:
        monkeypatch.delenv(name)
    world.run()
    assert world.run(on_battery=True) == [b.power_off_text(97, [], None)]


# --- the day's summary at midnight, from the log ---------------------------------------------------

def stay(world, minutes, every=5, **changes):
    """A check every `every` minutes for that long, the first one with the changes; the messages they sent."""
    said = world.run(minutes=every, **changes)
    for _ in range(minutes // every - 1):
        said += world.run(minutes=every)
    return said


def day(date, light, dark=0, outages=0, unknown=0, unstable=0):
    return {"date": date, "light": light, "dark": dark, "unstable": unstable, "outages": outages, "unknown": unknown}


def log_line(at, voltage=230.0, status=1):
    """A reading as the bot logs it."""
    return f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(at))},000 INFO deye: grid {voltage} V, grid status {status}, SOC 97% -> grid\n"


def logged_until(world, until, voltage=230.0, status=1, every=5):
    """The log the bot would have written with a check every `every` minutes from the clock up to `until`
    (seconds), in place of all those checks; the clock is moved to `until`."""
    at, lines = world.clock.now + every * MIN, []
    while at <= until:
        lines.append(log_line(at, voltage, status))
        at += every * MIN
    with b.LOG_FILE.open("a", encoding="utf-8") as log_file:
        log_file.write("".join(lines))
    world.clock.now = until


# 16.01 00:00 by the Pi's clock (Europe/Kyiv, as the tests set it), whatever this computer's own time zone
MIDNIGHT = datetime.datetime(2027, 1, 16, tzinfo=zoneinfo.ZoneInfo("Europe/Kyiv")).timestamp()


def test_ips_left_in_an_old_env_are_not_used(world, monkeypatch):
    # Earlier versions had the devices' IPs in .env; one left there must not be read
    for name in ("DEYE_LOGGER_IP", "TAPO_BOILER_HOST", "TAPO_DRYER_HOST"):
        monkeypatch.setenv(name, "192.168.0.109")
    world.run()
    assert [host for host, port in world.home.attempts if port == b.LOGGER_PORT] == [LOGGER_IP]
    assert "192.168.0.109" not in world.home.discoveries


def test_each_reading_is_logged_with_the_load_and_the_battery_power(world):
    world.home.logger.registers.update({b.REG_LOAD_POWER: 1882, b.REG_BATTERY_POWER: 65492})  # -44 W: charging
    world.run()
    world.home.logger.registers.update({b.REG_LOAD_POWER: 650, b.REG_BATTERY_POWER: 700})  # discharging
    world.run(on_battery=True)
    readings = [line.split(" INFO ", 1)[1] for line in b.LOG_FILE.read_text().splitlines() if " INFO deye: grid " in line]
    assert readings == [
        "deye: grid 215.0 V, grid status 1, SOC 97%, load 1882 W, battery -44 W -> grid",
        "deye: grid 4.8 V, grid status 0, SOC 97%, load 650 W, battery 700 W -> battery",
    ]


def test_the_bot_reads_back_from_its_log_every_reading_it_made(world):
    start = world.clock.now
    world.run()
    world.run(on_battery=True)
    world.run(deye_down=True)
    world.run(deye_down=False, voltage=230.0)
    readings = list(b.logged_readings(b.LOG_FILE.read_text()))
    assert [(r.at, r.live, r.on_battery) for r in readings] == [
        (start + 60, True, False), (start + 120, False, True), (start + 240, True, True)]


def test_the_day_summary_comes_silently_at_the_first_check_after_midnight(world):
    world.run()  # 15.01 10:01, the bot's first check
    assert stay(world, 120) == []
    assert stay(world, 120, on_battery=True) == [b.power_off_text(97, [], None)]  # 12:06–14:01
    first_day = day("2027-01-15", 2 * H + 5 * MIN + 9 * H + 54 * MIN, 2 * H, 1, 10 * H + 1 * MIN)
    assert stay(world, 600, on_battery=False) == [  # 14:06–00:01
        b.power_back_text(97, 2 * H, 215), b.day_summary_text(first_day)]
    summary = [r for r in world.home.telegram.requests if r.chat_id == "111"][-1]
    assert summary.silent and world.times == ["00:01"]


def test_a_whole_day_of_checks_gives_the_light_all_day(world):
    world.run()  # 10:01
    logged_until(world, MIDNIGHT)
    world.run()  # 00:01, the summary of 15.01
    assert stay(world, 24 * 60) == [b.day_summary_text(day("2027-01-16", 24 * H))]  # checks every 5 minutes
    assert world.times == ["00:01"] and world.home.telegram.requests[-1].silent


def test_the_station_leaving_a_live_grid_is_in_the_summary(world):
    world.run()  # 10:01
    logged_until(world, MIDNIGHT - 13 * H + 1 * MIN)                        # on the grid till 11:01
    logged_until(world, MIDNIGHT - 12 * H - 49 * MIN, 231.0, status=0)      # 11:06, 11:11 on the battery
    logged_until(world, MIDNIGHT - 4 * MIN)                                 # 11:16–23:56 on the grid
    assert world.run(minutes=5) == [b.day_summary_text(  # 00:01
        day("2027-01-15", 13 * H + 59 * MIN, unknown=10 * H + 1 * MIN, unstable=10 * MIN))]


def test_the_minute_the_station_waits_after_the_light_is_back_is_plain_light(world):
    world.run()
    world.run(on_battery=True)               # 10:02 the light goes
    world.run(voltage=230.0)                 # 10:03 back, the station waits
    world.run(on_battery=False, voltage=None)  # 10:04 on the grid
    world.run()
    totals = b.day_totals(b.read_log_since(0), datetime.date(2027, 1, 15))
    assert (totals["light"], totals["dark"], totals["unstable"], totals["outages"]) == (3 * MIN, 1 * MIN, 0, 1)


def test_the_day_counts_the_light_by_the_grid_voltage_not_by_the_station(world):
    world.run()
    world.run(on_battery=True, voltage=231.0)  # the station leaves a live grid: still light
    world.run(voltage=None)                    # the grid goes dead
    world.run(voltage=230.0)                   # the light is back, the station waits
    world.run(minutes=2, on_battery=False, voltage=None)
    totals = b.day_totals(b.read_log_since(0), datetime.date(2027, 1, 15))
    assert (totals["light"], totals["dark"], totals["outages"]) == (4 * MIN, 1 * MIN, 1)  # by the station: 1, 4


def test_a_day_summary_telegram_did_not_take_is_retried(world):
    world.run()  # 10:01
    logged_until(world, MIDNIGHT)
    assert world.run(telegram_down=True) == []  # 00:01
    assert world.state["day"] == {"next": "2027-01-15"}
    assert world.run(telegram_down=False) == [b.day_summary_text(day("2027-01-15", 13 * H + 59 * MIN, unknown=10 * H + 1 * MIN))]
    assert world.state["day"] == {"next": "2027-01-16"}
    assert world.run() == []


def test_days_not_yet_summed_up_go_in_order(world):
    b.STATE_FILE.write_text(json.dumps({"day": {"next": "2027-01-13"}}))
    midnight = b.midnight_after(datetime.date(2027, 1, 12))
    b.LOG_FILE.write_text("".join(log_line(midnight + i * 5 * MIN) for i in range(2 * 24 * 12 + 1)))  # 13–14.01
    assert world.run() == [b.day_summary_text(day("2027-01-13", 24 * H)), b.day_summary_text(day("2027-01-14", 24 * H))]
    assert world.state["day"] == {"next": "2027-01-15"}


def test_a_day_without_any_reading_has_no_summary(world):
    b.STATE_FILE.write_text(json.dumps({"day": {"next": "2027-01-14"}}))
    assert world.run() == []
    assert world.state["day"] == {"next": "2027-01-15"}


def test_the_summary_waits_5_minutes_for_the_deye_after_midnight(world):
    world.run()  # 10:01
    logged_until(world, MIDNIGHT - 4 * MIN)  # the last reading at 23:56
    assert world.run(minutes=5, deye_down=True) == []  # 00:01: the reading of 23:56 may still count up to 00:01
    assert world.run(minutes=3) == []
    # 00:05: none came within 5 minutes of 23:56, so the time after it is unknown
    assert world.run() == [b.day_summary_text(day("2027-01-15", 13 * H + 55 * MIN, unknown=10 * H + 5 * MIN))]


def test_the_pi_off_over_midnight_gives_the_summary_at_its_first_check(world):
    world.run()  # 15.01 10:01
    logged_until(world, MIDNIGHT - 59 * MIN)  # the last reading at 23:01
    assert world.run(minutes=180) == [b.day_summary_text(  # 02:01: the Pi was off from 23:01
        day("2027-01-15", 13 * H, unknown=11 * H))]


def test_the_rotated_log_is_read_for_the_start_of_the_day(world):
    world.run()  # 10:01
    logged_until(world, MIDNIGHT - 4 * MIN)  # till 23:56
    rotated = b.LOG_FILE.with_name("deye_tapo_watch_bot.log.1.gz")
    rotated.write_bytes(gzip.compress(b.LOG_FILE.read_bytes()))  # as logrotate does once a week
    b.LOG_FILE.write_text("")
    assert world.run(minutes=5) == [b.day_summary_text(day("2027-01-15", 13 * H + 59 * MIN, unknown=10 * H + 1 * MIN))]


def test_state_file_is_written_only_when_something_changed(world):
    world.run()
    compact = json.dumps(world.state, separators=(",", ":"))
    b.STATE_FILE.write_text(compact)  # same content in another layout: any rewrite would change it
    world.run()
    assert b.STATE_FILE.read_text() == compact
    world.run(on_battery=True)
    assert b.STATE_FILE.read_text() != compact
    assert world.state["power"]["on_battery"] is True


def test_no_temporary_state_file_is_left(world):
    world.run()
    assert sorted(p.name for p in b.STATE_FILE.parent.iterdir() if p.is_file() and p != b.LOG_FILE) == ["state.json"]


def test_a_state_write_cut_short_leaves_the_previous_state(world, monkeypatch):
    world.run()
    before = b.STATE_FILE.read_text()
    write_text = Path.write_text

    def cut_short(path, text, *args, **kwargs):
        if path.name == "state.tmp":
            write_text(path, text[:10])
            raise OSError("power cut")
        return write_text(path, text, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", cut_short)
    assert world.run(on_battery=True) == [b.power_off_text(97, [], None)]
    assert b.STATE_FILE.read_text() == before


def card_takes_no_writes(monkeypatch):
    """state.json can't be written, as on a card gone read-only; returns what puts writing back."""
    write_text = Path.write_text

    def read_only(path, text, *args, **kwargs):
        if path.name == "state.tmp":
            raise OSError(30, "Read-only file system")
        return write_text(path, text, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", read_only)
    return lambda: monkeypatch.setattr(Path, "write_text", write_text)


def test_a_card_that_takes_no_writes_does_not_make_the_service_repeat_itself(world, monkeypatch, caplog):
    world.run()
    writable_again = card_takes_no_writes(monkeypatch)
    with caplog.at_level(logging.ERROR):
        assert world.run(on_battery=True) == [b.power_off_text(97, [], None)]
    assert "state.json: can't write it, the next check goes on from memory: [Errno 30]" in caplog.text
    assert world.run() == []  # the service remembers it was said
    assert world.run(boiler=True) == [b.alert_text([BOILER], 97)]
    assert world.state["power"]["on_battery"] is False  # the file still has the time before the outage
    writable_again()
    assert world.run(boiler=False) == []
    assert world.state["power"]["on_battery"] is True and world.state["power"]["announced"] is True
    assert b.unsaved_state is None
    assert world.run(minutes=10, on_battery=False) == [b.power_back_text(97, 13 * MIN, 215)]


def test_a_state_kept_in_memory_is_written_once_the_card_takes_writes_even_with_nothing_new(world, monkeypatch):
    world.run()
    writable_again = card_takes_no_writes(monkeypatch)
    world.run(on_battery=True)
    writable_again()
    assert world.run() == []
    assert world.state["power"]["announced"] is True and b.unsaved_state is None


def test_a_check_that_breaks_halfway_keeps_what_it_sent(world, monkeypatch):
    world.run()
    update_battery = b.update_battery

    def broken(state, soc):
        raise RuntimeError("a bug halfway through the check")

    monkeypatch.setattr(b, "update_battery", broken)
    with pytest.raises(RuntimeError):
        world.run(on_battery=True)
    assert world.messages(world.home.telegram.requests) == [b.power_off_text(97, [], None)]
    monkeypatch.setattr(b, "update_battery", update_battery)
    assert world.run() == []  # not said again


def test_a_power_section_of_another_shape_starts_afresh_and_the_bot_goes_on(world, caplog):
    world.run()
    state = world.state
    del state["power"]["grid_live"]  # say, written by an older version
    b.STATE_FILE.write_text(json.dumps(state))
    with caplog.at_level(logging.WARNING):
        assert world.run(on_battery=True) == []  # taken as at the first run: the switch time is unknown
    assert "state.json: power is not as expected, starting it afresh" in caplog.text
    assert world.run(boiler=True) == [b.alert_text([BOILER], 97)]
    assert world.run(on_battery=False) == [b.power_back_text(97, None, 215)]


def test_the_new_state_is_on_the_card_before_it_replaces_the_old_one(world, monkeypatch):
    world.run()
    before = b.STATE_FILE.read_text()
    synced = []
    fsync = b.os.fsync

    def recorded(fd):
        synced.append((os.fstat(fd).st_ino, b.STATE_FILE.read_text()))
        fsync(fd)

    monkeypatch.setattr(b.os, "fsync", recorded)
    world.run(on_battery=True)
    [(file_synced, state_then)] = synced
    assert file_synced == b.STATE_FILE.stat().st_ino  # the new state.json is the file that was flushed
    assert state_then == before != b.STATE_FILE.read_text()  # and it was flushed before the swap
