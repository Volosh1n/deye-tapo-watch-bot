"""The long-lived service: a check of the real main() on the fake home network at the start of every minute,
stopping cleanly on SIGTERM."""
import logging
import signal
import threading
import time

import pytest

import deye_tapo_watch_bot as b
from conftest import START


class Stop:
    """threading.Event on the test clock: wait() moves the clock instead of sleeping."""

    def __init__(self, clock):
        self.clock, self.waits, self.stopped = clock, [], False
        self.clock_set_after = self.clock_jump = None  # the internet sets the clock during this wait

    def is_set(self):
        return self.stopped

    def set(self):
        self.stopped = True

    def wait(self, seconds):
        self.waits.append(seconds)
        if not self.stopped:
            self.clock.advance(seconds)
        if len(self.waits) == self.clock_set_after:
            self.clock.advance(self.clock_jump)
            b.CLOCK_SYNCED.touch()
        return self.stopped


@pytest.fixture
def checks(monkeypatch, clock, home):
    """Records when each check of the real main() starts. .durations: how long each takes on the test clock
    (17 s if not given); .fail: checks (1-based) that break halfway, as a bug would."""

    class Checks(list):
        durations, fail, stop_after = [], set(), None

    done = Checks()
    stop = Stop(clock)
    main, check_and_notify = b.main, b.check_and_notify

    def check():
        done.append(clock.now)
        clock.advance(done.durations[len(done) - 1] if len(done) <= len(done.durations) else 17)
        if len(done) == done.stop_after:
            stop.set()
        main()

    def maybe_broken(state):
        if len(done) in done.fail:
            raise RuntimeError("a bug halfway through the check")
        check_and_notify(state)

    monkeypatch.setattr(b, "main", check)
    monkeypatch.setattr(b, "check_and_notify", maybe_broken)
    done.stop = stop
    return done


def sigterm_soon():
    """What systemctl stop sends, to the main thread in a moment."""
    threading.Timer(0.1, signal.pthread_kill, (threading.main_thread().ident, signal.SIGTERM)).start()


def test_checks_at_the_start_of_every_minute(checks, clock):
    clock.now = START + 5  # started 5 s into a minute
    checks.stop_after = 3
    b.serve(checks.stop)
    assert checks == [START + 5, START + 60, START + 120]
    assert checks.stop.waits == [38, 43, 43]


def test_a_check_longer_than_a_minute_skips_to_the_next_one(checks):
    checks.durations, checks.stop_after = [70], 2
    b.serve(checks.stop)
    assert checks == [START, START + 120]


def test_a_failed_check_is_logged_and_the_next_minute_is_checked(checks, caplog):
    checks.fail, checks.stop_after = {1}, 2
    with caplog.at_level(logging.ERROR):
        b.serve(checks.stop)
    assert checks == [START, START + 60]
    assert "check failed" in caplog.text and "a bug halfway through the check" in caplog.text
    assert b.STATE_FILE.exists()  # the second check wrote it


def test_stopping_lets_the_check_in_progress_finish(checks):
    checks.stop_after = 1
    b.serve(checks.stop)
    assert checks == [START]


def test_stopping_during_the_wait_ends_it_at_once(home, clock):
    stop = threading.Event()
    threading.Timer(0.2, stop.set).start()
    started = time.monotonic()
    b.serve(stop)  # would wait 60 s for the next minute
    assert time.monotonic() - started < 5
    assert len(home.logger.requests()) == 1  # one check


def test_after_a_reboot_the_first_check_waits_for_the_clock(checks, caplog):
    b.CLOCK_SYNCED.unlink()
    checks.stop.clock_set_after, checks.stop.clock_jump = 3, 330  # booted 5.5 min behind, as it once did
    checks.stop_after = 2
    with caplog.at_level(logging.INFO):
        b.serve(checks.stop)
    assert checks == [START + 345, START + 420]
    assert checks.stop.waits == [5, 5, 5, 58, 43]
    assert caplog.text.count("waiting for the clock") == 1 and "the clock is set" in caplog.text


def test_a_clock_that_is_never_set_delays_the_checks_by_10_minutes_at_most(checks, caplog):
    b.CLOCK_SYNCED.unlink()
    checks.stop_after = 1
    with caplog.at_level(logging.INFO):
        b.serve(checks.stop)
    assert checks == [START + 600]
    assert checks.stop.waits[:-1] == [5] * 120
    assert caplog.text.count("waiting for the clock") == 1
    assert "still not set after 10 min, checking anyway" in caplog.text


def test_a_restart_without_a_reboot_does_not_wait_for_the_clock(checks, caplog):
    checks.stop_after = 1
    with caplog.at_level(logging.INFO):
        b.serve(checks.stop)
    assert checks == [START]
    assert "clock" not in caplog.text


def test_stopping_while_waiting_for_the_clock_ends_without_a_check(home, caplog):
    b.CLOCK_SYNCED.unlink()
    stop = threading.Event()
    threading.Timer(0.2, stop.set).start()
    started = time.monotonic()
    with caplog.at_level(logging.INFO):
        b.serve(stop)  # would wait up to 10 min for the clock
    assert time.monotonic() - started < 5
    assert home.loop_attempts == home.attempts == home.datagrams == []  # no check
    assert "checking anyway" not in caplog.text


@pytest.fixture
def sigterm():
    handler = signal.getsignal(signal.SIGTERM)
    yield
    signal.signal(signal.SIGTERM, handler)


def test_serve_mode_stops_on_sigterm(home, clock, sigterm):
    clock.now = START + 59.5  # the first wait for the next minute is half a second
    sigterm_soon()
    started = time.monotonic()
    b.run(["--serve"])
    assert time.monotonic() - started < 5
    assert len(home.logger.requests()) == 1  # stopped after the first check instead of checking again


def test_without_serve_it_checks_once(home):
    b.run([])
    assert len(home.logger.requests()) == 1
    assert b.STATE_FILE.exists()


def spy(monkeypatch, owner, name, calls, label):
    real = getattr(owner, name)

    def recorded(*args, **kwargs):
        calls.append(label)
        return real(*args, **kwargs)

    monkeypatch.setattr(owner, name, recorded)


@pytest.mark.parametrize("argv, then", [(["--serve"], "serve"), ([], "check")])
def test_logging_is_set_up_before_anything_is_logged(monkeypatch, home, clock, sigterm, argv, then):
    calls = []
    spy(monkeypatch, b.logging, "basicConfig", calls, "logging")
    spy(monkeypatch, b, "main", calls, "check")
    spy(monkeypatch, b, "serve", calls, "serve")
    if argv:
        clock.now = START + 59.5
        sigterm_soon()
    b.run(argv)
    assert calls[:2] == ["logging", then]
