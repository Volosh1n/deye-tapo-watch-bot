"""Announcing, once per outage each, that the battery has run down to 50, 40, 30, 20, 10 and 5%."""
import deye_tapo_watch_bot as b

GRID, BATTERY = False, True


def follow(clock, *readings):
    """Start on the grid, then feed one (on_battery, soc) reading a minute; return the messages announced."""
    state, announced = {}, []
    b.update_power(state, GRID)
    for on_battery, soc in readings:
        clock.advance(60)
        power = b.update_power(state, on_battery)
        b.update_low_battery(power, soc)
        low = power.get("low")
        if low and not low["announced"]:
            announced.append((low["soc"], low["seconds"] / 60))
            low["announced"] = True
    return announced


def battery(*socs):
    return [(BATTERY, soc) for soc in socs]


def test_each_level_is_announced_on_the_way_down_with_how_long_the_power_has_been_off(clock):
    readings = battery(77, 60, 51, 50, 49, 45, 40, 39, 30, 20, 15, 10, 6, 5, 4, 1)
    assert follow(clock, *readings) == [(50, 3), (40, 6), (30, 8), (20, 9), (10, 11), (5, 13)]


def test_several_levels_passed_at_once_give_one_message_with_the_reading(clock):
    assert follow(clock, *battery(52, 38, 30)) == [(38, 1), (30, 2)]


def test_an_outage_counts_only_the_levels_below_where_it_began(clock):
    assert follow(clock, *battery(45, 44, 40, 30)) == [(40, 2), (30, 3)]


def test_an_outage_that_begins_at_a_level_skips_that_level(clock):
    assert follow(clock, *battery(50, 49, 41, 40)) == [(40, 3)]


def test_charging_on_the_grid_says_nothing(clock):
    assert follow(clock, (GRID, 60), (GRID, 50), (GRID, 40), (GRID, 50), (GRID, 60)) == []


def test_a_wobbling_charge_gives_one_message_per_level(clock):
    assert follow(clock, *battery(52, 50, 51, 50, 49, 51, 48, 41, 40, 41, 40, 39)) == [(50, 1), (40, 8)]


def test_climbing_back_up_during_an_outage_does_not_repeat_a_level(clock):
    assert follow(clock, *battery(60, 40, 55, 50, 40, 30)) == [(40, 1), (30, 5)]


def test_the_next_outage_starts_over(clock):
    readings = *battery(60, 50), (GRID, 50), (GRID, 80), *battery(80, 50)
    assert follow(clock, *readings) == [(50, 1), (50, 1)]


def test_without_the_outage_start_its_length_is_unknown(clock):
    state = {}
    power = b.update_power(state, BATTERY)  # the bot's first run, already on the battery
    b.update_low_battery(power, 70)
    b.update_low_battery(power, 50)
    assert power["low"] == {"soc": 50, "seconds": None, "grid_live": False, "announced": False}


def test_an_unsent_message_gives_way_to_the_next_level_and_is_dropped_when_the_power_comes_back(clock):
    state = {}
    b.update_power(state, GRID)
    clock.advance(60)
    power = b.update_power(state, BATTERY)
    b.update_low_battery(power, 60)
    clock.advance(60)
    b.update_low_battery(power, 50)
    clock.advance(60)
    b.update_low_battery(power, 45)
    assert power["low"] == {"soc": 50, "seconds": 60, "grid_live": False, "announced": False}
    clock.advance(60)
    b.update_low_battery(power, 40)
    assert power["low"] == {"soc": 40, "seconds": 180, "grid_live": False, "announced": False}
    clock.advance(60)
    power = b.update_power(state, GRID)
    b.update_low_battery(power, 40)
    assert not {"max_soc", "level_reached", "low"} & power.keys()


def test_after_the_grid_went_dead_on_the_battery_the_power_is_off_from_then(clock):
    state = {"power": {"on_battery": False, "since": clock.now - 600, "announced": True}}
    power = b.update_power(state, True, 258.8)
    b.update_low_battery(power, 52)
    clock.advance(1200)
    b.update_power(state, True, 4.8)
    clock.advance(600)
    b.update_low_battery(power, 50)
    assert power["low"] == {"soc": 50, "seconds": 600, "grid_live": False, "announced": False}


def test_with_the_grid_live_the_message_knows_the_light_is_there(clock):
    state = {"power": {"on_battery": False, "since": clock.now - 600, "announced": True}}
    power = b.update_power(state, True, 182.4)
    b.update_low_battery(power, 31)
    clock.advance(60)
    b.update_power(state, True, 182.1)
    b.update_low_battery(power, 30)
    assert power["low"]["grid_live"] is True
