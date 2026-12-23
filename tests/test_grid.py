"""The voltages the station takes the grid back between: [grid] in config.toml, as in the station's settings.

The messages mark a voltage outside them, and when the light comes back while the station is still on the
battery, the bot promises the station takes the grid in a minute or two only at a voltage between them. Without
[grid] they are DEFAULT_RECONNECT_VOLTAGE. A broken [grid] is said once and leaves the plugs be: the voltages are
then the default ones.
"""
import re

import pytest

import deye_tapo_watch_bot as b
from home import BOILER, CONFIG
from test_main import MIN, world  # noqa: F401  (world: the fixture)

WIDE = "[grid]\nreconnect_voltage = { low = 195.5, high = 287.5 }\n"
BROKEN = ("⚠️ [grid] in config.toml is broken:\n{problem}\nUntil it is fixed, the grid voltage is compared with the "
          "default reconnect voltage. Everything else works as usual.")
WAITS = "💡 Power is back, the station stays on the battery for now\nVoltage: {phrase}"
TAKES = "💡 Power is back, the station will take the grid in 1–2 min\nVoltage: {voltage} V"


def configure(world, grid):
    """config.toml: this [grid] and the test's plugs; the first check sees the power on."""
    b.CONFIG_FILE.write_text(grid + "\n" + CONFIG, encoding="utf-8")
    return [] if b.STATE_FILE.exists() else world.run()


def parsed(grid):
    """(plugs, reconnect voltage, what is wrong with [grid] or None) of config.toml with this section."""
    plugs, _, voltage, problems = b.parse_config(grid + "\n" + CONFIG)
    return plugs, voltage, problems.get("grid")


def logged():
    return b.LOG_FILE.read_text(encoding="utf-8")


def light_back(world, voltage):
    """The power goes off, and half an hour later the grid has this voltage, the station still on the battery."""
    world.run(on_battery=True, voltage=4.7)
    return world.run(minutes=30, voltage=voltage)


# --- reading [grid] -----------------------------------------------------------------------------

@pytest.mark.parametrize("text", ["", "[grid]\n"], ids=["no section", "an empty one"])
def test_the_default_reconnect_voltage_without_it(text):
    assert parsed(text)[1:] == ((186, 253), None)
    assert b.DEFAULT_RECONNECT_VOLTAGE == (186, 253)


@pytest.mark.parametrize("text, voltage", [
    (WIDE, (195.5, 287.5)),
    ("[grid]\nreconnect_voltage = { low = 190, high = 255 }\n", (190, 255)),
    ("[grid.reconnect_voltage]\nhigh = 255.0\nlow = 51\n", (51, 255.0)),
], ids=["inline", "whole volts", "a table"])
def test_the_reconnect_voltage_comes_from_config_toml(text, voltage):
    plugs, got, problem = parsed(text)
    assert got == voltage and problem is None and [plug.key for plug in plugs] == ["boiler", "dryer"]


@pytest.mark.parametrize("text, problem", [
    ('grid = "186-253"', r"^grid must be a \[grid\] table$"),
    ("[grid]\nreconect_voltage = { low = 186, high = 253 }", r"^\[grid\]: unknown setting 'reconect_voltage'$"),
    ('[grid]\nreconnect_voltage = "186-253"', r"^\[grid\] reconnect_voltage must be like \{ low = 186.0, high = 253.0 \}$"),
    ("[grid]\nreconnect_voltage = [186, 253]", r"^\[grid\] reconnect_voltage must be like"),
    ("[grid]\nreconnect_voltage = { low = 186 }", r"^\[grid\] reconnect_voltage: no high$"),
    ("[grid]\nreconnect_voltage = { high = 253 }", r"^\[grid\] reconnect_voltage: no low$"),
    ("[grid]\nreconnect_voltage = { low = 186, high = 253, ramp = 60 }",
     r"^\[grid\] reconnect_voltage: unknown setting 'ramp'$"),
    *[(f"[grid]\nreconnect_voltage = {{ low = {value}, high = 253 }}",
       r"^\[grid\] reconnect_voltage: low must be a number of volts, like 186.0$")
      for value in ('"186"', "true", "nan", "-inf", "[186]")],
    ("[grid]\nreconnect_voltage = { low = 186, high = inf }", r"reconnect_voltage: high must be a number of volts"),
    ("[grid]\nreconnect_voltage = { low = 50, high = 253 }",
     r"^\[grid\] reconnect_voltage: low must be above 50 V: up to that the grid counts as gone$"),
    ("[grid]\nreconnect_voltage = { low = 253, high = 186 }", r"^\[grid\] reconnect_voltage: high must be above low$"),
    ("[grid]\nreconnect_voltage = { low = 253, high = 253.0 }", r"reconnect_voltage: high must be above low$"),
])
def test_a_broken_section_names_the_problem_and_leaves_the_plugs_and_the_default(text, problem):
    plugs, voltage, said = parsed(text)
    assert [plug.key for plug in plugs] == ["boiler", "dryer"] and voltage == b.DEFAULT_RECONNECT_VOLTAGE
    assert re.search(problem, said), said


def test_a_broken_grid_and_notifications_both_named():
    _, notifications, voltage, problems = b.parse_config(
        '[notifications]\nquiet_hours = "01-09"\n[grid]\nreconnect_voltage = "186-253"\n' + CONFIG)
    assert notifications == b.DEFAULT_NOTIFICATIONS and voltage == b.DEFAULT_RECONNECT_VOLTAGE
    assert sorted(problems) == ["grid", "notifications"]


# --- the messages ---------------------------------------------------------------------------------

def test_the_light_back_is_promised_by_the_reconnect_voltage_of_config_toml(world):
    configure(world, WIDE)
    assert light_back(world, 262.0) == [TAKES.format(voltage=262)]  # above 253, but within this station's 287.5
    assert world.run(on_battery=False, voltage=261.0) == [b.power_back_text(97, 31 * MIN, 261)]
    configure(world, "")
    assert light_back(world, 262.0) == [WAITS.format(phrase="262 V, above the norm (186–253 V)")]


def test_without_grid_the_promise_is_by_the_default_reconnect_voltage(world):
    configure(world, "")
    assert light_back(world, 190.0) == [TAKES.format(voltage=190)]  # under 207, 230 V -10%, but the station takes it
    assert world.run(on_battery=False, voltage=191.0) == [b.power_back_text(97, 31 * MIN, 191)]
    assert light_back(world, 185.0) == [WAITS.format(phrase="185 V, below the norm (186–253 V)")]


def test_an_edit_of_grid_takes_effect_at_the_next_check(world):
    configure(world, "")
    world.run(on_battery=True, voltage=4.7)
    configure(world, WIDE)
    assert world.run(minutes=30, voltage=270.0) == [TAKES.format(voltage=270)]


# --- a broken [grid] ------------------------------------------------------------------------------

def test_a_broken_section_is_said_once_and_the_default_voltages_stand(world):
    problem = "[grid] reconnect_voltage: no high"
    assert configure(world, "[grid]\nreconnect_voltage = { low = 195.5 }\n") == [BROKEN.format(problem=problem)]
    assert world.run() == []  # once, not every minute
    # The plugs are checked, the messages say nothing of a broken config.toml, and 186–253 V stands.
    assert world.run(on_battery=True, boiler=True, voltage=4.7) == [b.power_off_text(97, [BOILER], None)]
    assert world.run(minutes=30, voltage=262.0, boiler=False) == [
        WAITS.format(phrase="262 V, above the norm (186–253 V)")]
    assert logged().count(f" ERROR config.toml: {problem}\n") == 4  # logged at every check
    configure(world, WIDE)
    assert world.run(on_battery=False, voltage=261.0) == [b.power_back_text(97, 31 * MIN, 261)]
    assert "grid" not in world.state
    configure(world, "[grid]\nreconnect_voltage = { low = 195.5 }\n")
    assert world.run() == [BROKEN.format(problem=problem)]  # back again: said again


def test_a_broken_grid_and_a_broken_notifications_are_each_said(world):
    said = configure(world, '[notifications]\nquiet_hours = "01-09"\n[grid]\nreconnect_voltage = "186-253"\n')
    assert len(said) == 2 and said[0].startswith("⚠️ [notifications] in config.toml is broken:")
    assert said[1] == BROKEN.format(problem="[grid] reconnect_voltage must be like { low = 186.0, high = 253.0 }")
    assert world.run() == []
