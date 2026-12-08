"""Following the battery's charge and reporting a charge to 100%."""
import pytest

import deye_tapo_watch_bot as b


def follow(clock, state, *socs):
    """Feed one SOC reading a minute; return the charges reported (and announced) along the way."""
    reported = []
    for soc in socs:
        clock.advance(60)
        battery = b.update_battery(state, soc)
        if "charged" in battery:
            reported.append(battery.pop("charged"))
    return reported


def test_first_reading_does_not_know_when_the_charge_began(clock):
    state = {}
    battery = b.update_battery(state, 40)
    assert battery is state["battery"]
    assert battery == {"soc": 40, "charge_from": 40, "charge_since": None}


def test_a_charge_is_counted_from_the_last_reading_at_its_lowest(clock):
    # 30% is read twice: the charge begins at the second reading, the 5th minute.
    assert follow(clock, {}, 100, 60, 40, 30, 30, 50, 80, 100) == [{"from": 30, "seconds": 3 * 60}]


def test_a_charge_cut_short_by_an_outage_counts_from_the_new_low(clock):
    assert follow(clock, {}, 100, 18, 30, 39, 35, 38, 30, 60, 100) == [{"from": 30, "seconds": 2 * 60}]


def test_a_pause_in_the_middle_of_a_charge_does_not_move_its_start(clock):
    assert follow(clock, {}, 100, 30, 50, 50, 50, 100) == [{"from": 30, "seconds": 4 * 60}]


@pytest.mark.parametrize("low", [0, 95, 96, 99])
def test_a_charge_from_any_level_below_full_is_reported(clock, low):
    assert follow(clock, {}, 100, low, 100) == [{"from": low, "seconds": 60}]


def test_staying_full_is_reported_once(clock):
    assert len(follow(clock, {}, 100, 50, 100, 100, 100, 100)) == 1


def test_small_dips_at_full_are_reported_too(clock):
    assert follow(clock, {}, 100, 99, 100, 98, 99, 100) == [{"from": 99, "seconds": 60}, {"from": 98, "seconds": 2 * 60}]


def test_full_at_the_first_reading_is_not_a_charge(clock):
    assert follow(clock, {}, 100, 100) == []


def test_a_charge_under_way_at_the_first_reading_has_no_known_start(clock):
    assert follow(clock, {}, 50, 50, 51, 60, 100) == [{"from": 50, "seconds": None}]


def test_a_charge_under_way_near_full_at_the_first_reading_is_reported_without_its_start(clock):
    assert follow(clock, {}, 97, 98, 100) == [{"from": 97, "seconds": None}]


def test_after_the_first_reading_a_new_low_gives_a_known_start(clock):
    assert follow(clock, {}, 50, 50, 40, 41, 100) == [{"from": 40, "seconds": 2 * 60}]


def test_an_unannounced_charge_waits_in_the_state(clock):
    state = {}
    for soc in (100, 70, 100):
        clock.advance(60)
        b.update_battery(state, soc)
    clock.advance(60)
    assert b.update_battery(state, 100)["charged"] == {"from": 70, "seconds": 60}


def test_the_next_charge_after_full_counts_from_its_own_low(clock):
    assert follow(clock, {}, 100, 50, 100, 90, 80, 100) == [{"from": 50, "seconds": 60}, {"from": 80, "seconds": 60}]
