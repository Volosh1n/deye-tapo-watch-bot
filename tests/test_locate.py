"""Finding a device (known IP, then search) and the daily "can't reach it" notice, with the real readers and
searches on the fake home network."""
import logging
import time
from functools import partial

import pytest
from kasa import Credentials

import deye_tapo_watch_bot as b
from home import BOILER_IP, BROADCAST, DRYER_IP, ENV, LOGGER_IP, TELEGRAM, TapoPlug

LOGGER = LOGGER_IP
READING = (230.0, 1, 97, 0, 0)  # what the logger of the fake home shows (no load or battery power set: 0 W)


def locate_logger(entry):
    return b.locate("deye", entry, b.read_deye, b.search_deye)


def move_logger(home, to):
    home.add(to, home.hosts.pop(LOGGER))


def tried(home):
    """The hosts the bot tried to read the logger at (the port scan of a search aside)."""
    return [host for host, port in home.attempts if port == b.LOGGER_PORT]


def delivered(home):
    """What Telegram delivered to the first chat, without the time on the first line."""
    return [text.split("\n", 1)[1] for text in home.telegram.delivered("111")]


# --- locate -------------------------------------------------------------------------------------

def test_locate_reads_the_last_known_ip_first(home, clock):
    assert locate_logger({"host": LOGGER}) == (LOGGER, READING)
    assert tried(home) == [LOGGER] and home.loop_attempts == [] and home.route_probes == []


def test_locate_searches_when_the_known_ip_does_not_answer(home, clock):
    move_logger(home, "192.168.0.107")
    entry = {"host": "192.168.0.105"}
    assert locate_logger(entry) == ("192.168.0.107", READING)
    assert tried(home) == ["192.168.0.105", "192.168.0.107"]  # the known IP once, then where the search found it
    assert len(home.loop_attempts) == 254  # one scan of the subnet


def test_locate_searches_straight_away_without_a_known_ip(home, clock):
    assert locate_logger({}) == (LOGGER, READING)
    assert tried(home) == [LOGGER] and len(home.loop_attempts) == 254


def test_locate_logs_each_ip_that_did_not_answer(home, clock, caplog):
    with caplog.at_level(logging.WARNING):
        locate_logger({"host": "192.168.0.105"})
    assert "deye: no answer at 192.168.0.105: No socket available" in caplog.text


def test_locate_searches_past_a_plug_of_another_account_at_the_old_ip(home, clock, caplog):
    # The router handed out the IPs anew: the boiler's old IP now belongs to a plug of another account.
    home.add("192.168.0.104", home.hosts.pop(BOILER_IP))
    home.add(BOILER_IP, TapoPlug("Another account's lamp", account=Credentials("other@example.com", "another password")))
    entry = {"host": BOILER_IP}
    with caplog.at_level(logging.WARNING):
        assert b.locate("boiler", entry, partial(b.read_plug, tapo_name="Water heater"),
                        partial(b.search_plug, tapo_name="Water heater")) == ("192.168.0.104", False)
    assert home.discoveries == [BOILER_IP, BROADCAST]
    assert f"boiler: no answer at {BOILER_IP}: Server response doesn't match our challenge" in caplog.text


def test_locate_searches_again_a_minute_later_while_the_device_is_missing(home, clock):
    # After a restart a device may come back to the network later than the first search for it.
    logger = home.hosts.pop(LOGGER)
    entry = {"host": LOGGER}
    with pytest.raises(RuntimeError, match="logger not found"):
        locate_logger(entry)
    clock.advance(60)
    home.add("192.168.0.107", logger)
    assert locate_logger(entry) == ("192.168.0.107", READING)
    assert len(home.loop_attempts) == 2 * 254  # a scan of the subnet in each of the two checks


# --- daily notice about an unreachable device ---------------------------------------------------

def since_text(timestamp):
    return time.strftime("%d.%m %H:%M", time.localtime(timestamp))


def test_first_failure_only_starts_the_count(home, clock):
    entry = {}
    b.notify_if_long_unreachable(entry, "lost since {since}")
    assert entry == {"failing_since": clock.now} and delivered(home) == []


def test_no_notice_before_3_hours(home, clock):
    entry = {"failing_since": clock.now - b.UNREACHABLE_NOTICE_AFTER + 1}
    b.notify_if_long_unreachable(entry, "lost since {since}")
    assert delivered(home) == [] and "notified_at" not in entry


def test_notice_after_3_hours_with_the_start_time_and_fields(home, clock):
    started = clock.now - b.UNREACHABLE_NOTICE_AFTER
    entry = {"failing_since": started}
    b.notify_if_long_unreachable(entry, "«{alias}» lost since {since}", alias="Laundry dryer")
    assert delivered(home) == [f"«Laundry dryer» lost since {since_text(started)}"]
    assert entry["notified_at"] == clock.now


def test_notice_repeats_once_a_day(home, clock):
    entry = {"failing_since": clock.now - 10 * 3600, "notified_at": clock.now - b.UNREACHABLE_NOTICE_EVERY + 1}
    b.notify_if_long_unreachable(entry, "lost since {since}")
    assert delivered(home) == []
    clock.advance(1)
    b.notify_if_long_unreachable(entry, "lost since {since}")
    assert len(delivered(home)) == 1 and entry["notified_at"] == clock.now


def test_notice_that_telegram_did_not_take_is_retried_next_run(home, clock, caplog):
    telegram = home.hosts.pop(TELEGRAM)
    entry = {"failing_since": clock.now - b.UNREACHABLE_NOTICE_AFTER}
    with caplog.at_level(logging.ERROR):
        b.notify_if_long_unreachable(entry, "lost since {since}")
    assert "notified_at" not in entry and "telegram: the message reached no chat" in caplog.text

    home.add(TELEGRAM, telegram)
    b.notify_if_long_unreachable(entry, "lost since {since}")
    assert len(delivered(home)) == 1


# --- check: locate + bookkeeping ----------------------------------------------------------------

def test_check_remembers_where_the_device_answered(home, clock, caplog):
    move_logger(home, "192.168.0.109")
    state = {}
    with caplog.at_level(logging.INFO):
        assert b.check(state, "deye", b.read_deye, b.search_deye, "{since}") == READING
    assert state == {"deye": {"host": "192.168.0.109"}}
    assert "deye: found at 192.168.0.109" in caplog.text


def test_check_logs_found_only_when_the_ip_changes(home, clock, caplog):
    state = {"deye": {"host": LOGGER}}
    with caplog.at_level(logging.INFO):
        b.check(state, "deye", b.read_deye, b.search_deye, "{since}")
    assert "found at" not in caplog.text


def test_check_clears_the_failure_count_when_the_device_is_back(home, clock):
    state = {"deye": {"host": LOGGER, "failing_since": clock.now - 5 * 3600, "notified_at": clock.now - 3600}}
    b.check(state, "deye", b.read_deye, b.search_deye, "{since}")
    assert state["deye"] == {"host": LOGGER}


def test_check_returns_none_and_counts_the_failure(home, clock, caplog):
    del home.hosts[LOGGER]
    state = {}
    with caplog.at_level(logging.ERROR):
        assert b.check(state, "deye", b.read_deye, b.search_deye, "{since}") is None
    assert state["deye"]["failing_since"] == clock.now
    assert "deye: logger not found in 192.168.0.0/24" in caplog.text


def test_check_sends_the_notice_with_its_fields(home, clock):
    del home.hosts[DRYER_IP]
    state = {"dryer": {"failing_since": clock.now - b.UNREACHABLE_NOTICE_AFTER}}
    b.check(state, "dryer", partial(b.read_plug, tapo_name="Laundry dryer"),
            partial(b.search_plug, tapo_name="Laundry dryer"), b.texts["plug_unreachable"], alias="Laundry dryer")
    (text,) = delivered(home)
    assert "the plug “Laundry dryer”" in text and "is named “Laundry dryer”" in text
