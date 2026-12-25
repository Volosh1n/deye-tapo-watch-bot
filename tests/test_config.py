"""The plugs come from config.toml: any number of them, or none; a broken config.toml is reported.

Without config.toml, or with no [[plugs]] in it, the bot watches the station only: no plug is read or searched
for, and the Tapo account isn't needed. A broken config.toml doesn't stop the station from being watched: the bot
says at once what is wrong, and every message after it says the config is broken until it is fixed.
"""
import json
import time

import pytest

import deye_tapo_watch_bot as b
from home import BOILER_IP, CONFIG, DRYER_IP, LOGGER_IP, TapoPlug
from test_main import world  # noqa: F401  (the fixture)

OUTAGE = "🔌 Power is off, the home runs on the battery\nCharge: 97%"
DRYER_ONLY = """\
[[plugs]]
key = "dryer"
tapo_name = "Laundry dryer"
name = "the laundry dryer"
name_to_turn_off = "the dryer"
is_on = "is running"
"""
KETTLE = """
[[plugs]]
key = "kettle"
tapo_name = "Kettle"
name = "the kettle"
"""
DEYE_NOTICE = (
    "⚠️ Since {since} I get no data from the Deye Wi-Fi logger: I can't see what the home runs on{about}.\n"
    "Check in the Deye Cloud app that the station is online. If it is, the logger may have updated its "
    "firmware and closed local access."
)
NOTE = "⚠️ config.toml is broken: the plugs aren't checked"
DUPLICATE = CONFIG + '\n[[plugs]]\nkey = "boiler"\ntapo_name = "Another heater"\nname = "the water heater"\n'
DUPLICATE_PROBLEM = "[[plugs]] #3: key 'boiler' is already used by #1"


def broken(problem):
    return (f"⚠️ config.toml is broken, so I don't check the plugs until it is fixed:\n{problem}\n"
            "The station is watched as usual.")


def set_config(text):
    """config.toml as the user left it; None: there is no config.toml."""
    if text is None:
        b.CONFIG_FILE.unlink()
    else:
        b.CONFIG_FILE.write_text(text, encoding="utf-8")


def plug(**fields):
    """One [[plugs]] table: the boiler's settings with these changes; None leaves a setting out."""
    settings = {"key": "boiler", "tapo_name": "Water heater", "name": "the water heater"} | fields
    return "[[plugs]]\n" + "".join(f"{name} = {json.dumps(value, ensure_ascii=False)}\n"
                                   for name, value in settings.items() if value is not None)


def logged():
    return b.LOG_FILE.read_text(encoding="utf-8")


@pytest.fixture
def no_tapo_account(monkeypatch):
    """.env without the Tapo account: a home without plugs doesn't need one."""
    for name in ("TAPO_USERNAME", "TAPO_PASSWORD"):
        monkeypatch.delenv(name)
    lines = b.ENV_FILE.read_text(encoding="utf-8").splitlines(keepends=True)
    b.ENV_FILE.write_text("".join(line for line in lines if not line.startswith("TAPO_")), encoding="utf-8")


# --- reading config.toml ------------------------------------------------------------------------

def test_the_plugs_and_their_words_come_from_config_toml():
    boiler, dryer = b.parse_config(CONFIG)[0]
    assert boiler == b.Plug("boiler", "Water heater", "the water heater", "the water heater", None)  # the defaults: is_on of the texts
    assert dryer == b.Plug("dryer", "Laundry dryer", "the laundry dryer", "the dryer", "is running")


def test_a_plug_is_turned_off_only_if_config_toml_says_so():
    assert [p.on_battery for p in b.parse_config(CONFIG)[0]] == ["notify", "notify"]
    assert [b.parse_config(plug(on_battery=what))[0][0].on_battery for what in ("notify", "turn_off")] == [
        "notify", "turn_off"]


def test_any_number_of_plugs_in_the_order_of_config_toml():
    assert [p.key for p in b.parse_config(KETTLE + "\n" + CONFIG)[0]] == ["kettle", "boiler", "dryer"]


def test_a_name_keeps_its_capitals():
    (washer,) = b.parse_config(plug(key="washer", tapo_name="Washer", name="LG washer"))[0]
    assert b.plugs_on_phrases([washer]) == ("LG washer is on", "LG washer")


@pytest.mark.parametrize("text", ["", "# no plugs yet\n", "plugs = []\n"])
def test_a_config_without_plugs_is_fine(text):
    assert b.parse_config(text) == ([], b.DEFAULT_NOTIFICATIONS, b.DEFAULT_RECONNECT_VOLTAGE, {})


@pytest.mark.parametrize("text, problem", [
    ("[[plugs]\n", "not valid TOML"),
    ('plugs = "boiler"\n', r"plugs must be \[\[plugs\]\] tables"),
    ('plugs = ["boiler"]\n', r"plugs must be \[\[plugs\]\] tables"),
    ('[[plug]]\nkey = "boiler"\n', "unknown setting 'plug'"),
    (plug(key=None), r"^\[\[plugs\]\] #1: no key$"),
    (plug(tapo_name=None), r"^\[\[plugs\]\] #1: no tapo_name$"),
    (plug(name=None), r"^\[\[plugs\]\] #1: no name$"),
    (plug(key=5), "#1: key must be text"),
    (plug(is_on=True), "#1: is_on must be text"),
    (plug(tapo_name=""), "#1: tapo_name is empty"),
    (plug(name_to_turn_off=" "), "#1: name_to_turn_off is empty"),
    (plug(on_battery="off"), r'^\[\[plugs\]\] #1: on_battery must be "notify" or "turn_off"$'),
    (plug(on_battery=True), "#1: on_battery must be text"),
    (plug(tapo_nmae="Water heater"), "#1: unknown setting 'tapo_nmae'"),
    (plug(key="Boiler"), "#1: key must be lowercase Latin letters, digits and _"),
    (plug(key="water heater"), "#1: key must be lowercase Latin letters, digits and _"),
    (plug(key="сушарка"), "#1: key must be lowercase Latin letters, digits and _"),
    (plug(key="2nd_boiler"), "#1: key must be lowercase Latin letters, digits and _"),
    *[(plug(key=key), f"#1: key '{key}' is taken by the bot itself") for key in ("deye", "power", "battery", "day", "config", "notifications", "grid", "texts")],
    (plug() + plug(tapo_name="Another heater"), "#2: key 'boiler' is already used by #1"),
    (plug() + plug(key="kettle"), "#2: tapo_name 'Water heater' is already used by #1"),
])
def test_a_broken_config_names_the_problem(text, problem):
    with pytest.raises(b.ConfigError, match=problem):
        b.parse_config(text)


# --- no plugs, one plug, three plugs ------------------------------------------------------------

@pytest.mark.parametrize("config", [None, "", "plugs = []\n"])
def test_without_plugs_only_the_station_is_checked(world, no_tapo_account, config):
    set_config(config)
    assert world.run(boiler=True, dryer=True) == []
    assert world.run(on_battery=True) == [OUTAGE]
    assert world.run() == []  # the plugs left on are none of the bot's business
    assert world.home.discoveries == []  # no Tapo traffic at all: neither a plug's IP nor the broadcast
    assert world.deye_reads == [LOGGER_IP] * 3
    assert "boiler" not in logged() and "dryer" not in logged()
    assert " ERROR " not in logged() and " WARNING " not in logged()
    assert "boiler" not in world.state and "dryer" not in world.state


def test_without_plugs_no_plug_is_ever_reported_unreachable(world, no_tapo_account):
    set_config(None)
    said = [text for _ in range(27) for text in world.run(minutes=60)]
    assert said and all(text.startswith("📊 Summary for") for text in said)  # only the day's summary


def test_plug_names_left_in_an_old_env_add_no_plugs(world, monkeypatch):
    set_config(None)
    old = {"TAPO_BOILER_ALIAS": "Water heater", "TAPO_DRYER_ALIAS": "Laundry dryer"}
    with b.ENV_FILE.open("a", encoding="utf-8") as env:
        env.write("".join(f'{name}="{value}"\n' for name, value in old.items()))
    for name, value in old.items():
        monkeypatch.setenv(name, value)
    world.run()
    assert world.run(on_battery=True, boiler=True, dryer=True) == [OUTAGE]
    assert world.home.discoveries == []


def test_with_one_plug_only_it_is_checked(world):
    set_config(DRYER_ONLY)
    world.run(boiler=True)
    assert world.run(on_battery=True, dryer=True) == [
        "🔌 Power is off, the home runs on the battery\n⚠️ The laundry dryer is running — turn off the dryer!\nCharge: 97%"]
    assert world.run() == ["⚠️ The laundry dryer is running while the home runs on the battery — turn off the dryer!\nCharge: 97%"]
    assert DRYER_IP in world.plug_reads and BOILER_IP not in world.plug_reads
    assert "boiler" not in world.state and "boiler" not in logged()


def test_a_plug_is_known_by_its_name_in_config_toml(world):
    world.home.boiler.alias = "Kitchen heater"
    set_config(CONFIG.replace('tapo_name = "Water heater"', 'tapo_name = "Kitchen heater"'))
    world.run()
    assert world.run(on_battery=True, boiler=True) == [
        "🔌 Power is off, the home runs on the battery\n⚠️ The water heater is on — turn off the water heater!\nCharge: 97%"]


def test_three_plugs_on_are_named_with_commas(world):
    set_config(CONFIG + KETTLE)
    world.strangers["192.168.0.120"] = TapoPlug("Kettle", is_on=True)
    world.run()
    assert world.run(on_battery=True, boiler=True, dryer=True) == [
        "🔌 Power is off, the home runs on the battery\n"
        "⚠️ The water heater, the laundry dryer and the kettle are on — "
        "turn off the water heater, the dryer and the kettle!\nCharge: 97%"]


@pytest.mark.parametrize("config, about", [
    (None, ""),
    (DRYER_ONLY, ", and can't warn about the dryer"),
    (CONFIG, ", and can't warn about the water heater and the dryer"),
])
def test_the_deye_notice_names_only_the_plugs_set(world, config, about):
    set_config(config)
    world.run()
    started = world.clock.now + 60
    assert world.run(deye_down=True) == []
    assert world.run(minutes=179) == []
    assert world.run() == [DEYE_NOTICE.format(since=time.strftime("%d.%m %H:%M", time.localtime(started)), about=about)]


# --- a broken config.toml -----------------------------------------------------------------------

def test_a_broken_config_is_reported_at_once_and_the_station_is_still_checked(world):
    set_config(DUPLICATE)
    assert world.run(boiler=True) == [broken(DUPLICATE_PROBLEM)]
    assert world.run() == []  # once, not every minute
    assert world.run(on_battery=True) == [OUTAGE + "\n" + NOTE]  # the station is watched, the plugs are not
    assert world.home.discoveries == [] and world.deye_reads == [LOGGER_IP] * 3
    assert logged().count(f" ERROR config.toml: {DUPLICATE_PROBLEM}\n") == 3


@pytest.mark.parametrize("damage", ["not utf-8", "a folder"])
def test_a_config_that_cant_be_read_is_broken_too(world, damage):
    if damage == "a folder":
        set_config(None)
        b.CONFIG_FILE.mkdir()
    else:
        b.CONFIG_FILE.write_bytes(b"\xff\xfe[[plugs]]\n")
    (text,) = world.run()
    assert text.startswith("⚠️ config.toml is broken, so I don't check the plugs until it is fixed:\ncan't read it: ")
    assert world.run(on_battery=True) == [OUTAGE + "\n" + NOTE]


def test_every_message_says_the_config_is_broken_until_it_is_fixed(world):
    set_config("[[plugs]\n")
    world.run()
    said = world.run(on_battery=True) + world.run(soc=50) + world.run(on_battery=False) + world.run(minutes=24 * 60)
    assert len(said) >= 4 and all(text.endswith("\n" + NOTE) for text in said)
    set_config(CONFIG)
    (text,) = world.run(on_battery=True, boiler=True)
    assert "\n⚠️ The water heater is on — turn off the water heater!\n" in text and NOTE not in text
    assert "config" not in world.state


def test_the_broken_config_message_comes_again_when_the_problem_changes_or_comes_back(world):
    set_config(DUPLICATE)
    assert world.run() == [broken(DUPLICATE_PROBLEM)]
    set_config("[[plugs]\n")
    (text,) = world.run()
    assert text.startswith("⚠️ config.toml is broken") and "\nnot valid TOML: " in text
    set_config(CONFIG)
    assert world.run() == []
    set_config(DUPLICATE)
    assert world.run() == [broken(DUPLICATE_PROBLEM)]


def test_the_broken_config_message_is_retried_while_telegram_is_down(world):
    set_config(DUPLICATE)
    assert world.run(telegram_down=True) == []
    assert world.run(telegram_down=False) == [broken(DUPLICATE_PROBLEM)]
    assert world.run() == []
