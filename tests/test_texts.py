"""The texts of the messages: English from locales/en.toml, unless TEXTS_FILE in .env names a file of other texts.

What that file lacks or gets wrong stays English. The bot logs what is wrong at every check and says it at once in
Telegram, in English, once per problem; everything else works as usual. The file is read anew at every check.
"""
import json
import re
import tomllib
from pathlib import Path

import pytest

import deye_tapo_watch_bot as b
from test_main import world  # noqa: F401  (the fixture)

LOCALES = Path(b.__file__).with_name("locales")
ENGLISH = tomllib.loads((LOCALES / "en.toml").read_text(encoding="utf-8"))
# A language of the user's own, in a few texts; the rest stays as in English.
GERMAN = ENGLISH | {"power_off": "🔌 Strom ist weg, das Haus läuft auf der Batterie", "charge": "Ladung: {soc}%"}
OUTAGE = "🔌 Power is off, the home runs on the battery\nCharge: 97%"
GERMAN_OUTAGE = "🔌 Strom ist weg, das Haus läuft auf der Batterie\nLadung: 97%"


def toml(texts):
    return "".join(f"{key} = {json.dumps(text, ensure_ascii=False)}\n" for key, text in texts.items())


def use_texts(monkeypatch, text, path="texts.toml"):
    """Set TEXTS_FILE in .env to this path (a relative one is counted from the folder of .env) and write the file
    there; with text None there is no file."""
    file = b.ENV_FILE.parent / path
    if text is not None:
        file.write_text(text, encoding="utf-8")
    with b.ENV_FILE.open("a", encoding="utf-8") as env:
        env.write(f'TEXTS_FILE="{path}"\n')
    monkeypatch.setenv("TEXTS_FILE", str(path))
    return file


def broken(problem):
    return b.TEXTS_BROKEN.format(problem=problem)


def logged():
    return b.LOG_FILE.read_text(encoding="utf-8")


# --- where the texts come from --------------------------------------------------------------------

def test_without_a_texts_file_the_messages_are_in_english(world):
    world.run()
    assert world.run(on_battery=True) == [OUTAGE]
    assert " WARNING " not in logged() and "texts" not in world.state


def test_the_texts_file_set_in_env_gives_the_texts(world, monkeypatch):
    use_texts(monkeypatch, toml(GERMAN))
    world.run()
    assert world.run(on_battery=True) == [GERMAN_OUTAGE]
    assert " WARNING " not in logged() and "texts" not in world.state


def test_the_texts_file_may_be_anywhere(world, monkeypatch, tmp_path):
    use_texts(monkeypatch, toml(GERMAN), path=tmp_path / "elsewhere.toml")
    world.run()
    assert world.run(on_battery=True) == [GERMAN_OUTAGE]


def test_an_edited_text_is_used_from_the_next_check_on_without_a_restart(world, monkeypatch):
    file = use_texts(monkeypatch, toml(ENGLISH))
    world.run()
    file.write_text(toml(GERMAN), encoding="utf-8")
    assert world.run(on_battery=True) == [GERMAN_OUTAGE]


def test_the_ukrainian_texts_with_the_plugs_in_ukrainian(world, monkeypatch):
    use_texts(monkeypatch, None, path=LOCALES / "uk.toml")
    b.CONFIG_FILE.write_text(
        '[[plugs]]\nkey = "boiler"\ntapo_name = "Water heater"\nname = "бойлер"\n\n'
        '[[plugs]]\nkey = "dryer"\ntapo_name = "Laundry dryer"\nname = "сушарка"\nname_to_turn_off = "сушарку"\n'
        'is_on = "увімкнена"\n', encoding="utf-8")
    world.run()
    assert world.run(on_battery=True, boiler=True, dryer=True) == [
        "🔌 Світло вимкнули, живлення від батареї\n⚠️ Бойлер та сушарка увімкнені — вимкни бойлер та сушарку!\nЗаряд: 97%"]
    assert world.run(boiler=False) == ["⚠️ Сушарка увімкнена, а живлення від батареї — вимкни сушарку!\nЗаряд: 97%"]
    assert world.run(dryer=False, boiler=True) == ["⚠️ Бойлер увімкнений, а живлення від батареї — вимкни бойлер!\nЗаряд: 97%"]
    assert " WARNING " not in logged()


@pytest.mark.parametrize("path", sorted(LOCALES.glob("*.toml")), ids=lambda path: path.name)
def test_every_language_that_comes_with_the_bot_has_every_text_with_its_fields(monkeypatch, path):
    monkeypatch.setenv("TEXTS_FILE", str(path))
    texts, problem = b.load_texts()
    assert problem is None and texts == tomllib.loads(path.read_text(encoding="utf-8"))


# --- a broken texts file ----------------------------------------------------------------------------

@pytest.mark.parametrize("damage, problem", [
    ("no file", r"can't read it: \[Errno 2\] No such file or directory: '.*texts\.toml'"),
    ("not utf-8", "can't read it: 'utf-8' codec can't decode"),
    ("a folder", r"can't read it: \[Errno 21\] Is a directory"),
    ("not TOML", "not valid TOML: "),
])
def test_a_texts_file_that_cant_be_used_leaves_all_in_english_and_is_said_at_once(world, monkeypatch, damage, problem):
    file = use_texts(monkeypatch, None)
    if damage == "not utf-8":
        file.write_bytes(b"\xff\xfepower_off = 1\n")
    elif damage == "a folder":
        file.mkdir()
    elif damage == "not TOML":
        file.write_text('power_off = "Strom ist weg\n', encoding="utf-8")
    (text,) = world.run()
    said = re.fullmatch(re.escape(broken("@")).replace("@", f"({problem}.*)"), text, re.S)
    assert said, text
    assert world.run(on_battery=True) == [OUTAGE]  # in English, and the problem isn't said again
    assert logged().count(f" WARNING texts: {said[1]}\n") == 2


@pytest.mark.parametrize("texts, problem, outage", [
    ({key: text for key, text in GERMAN.items() if key != "charge"}, "missing: charge",
     "🔌 Strom ist weg, das Haus läuft auf der Batterie\nCharge: 97%"),
    ({key: text for key, text in GERMAN.items() if key not in ("charge", "volts")}, "missing: charge, volts",
     "🔌 Strom ist weg, das Haus läuft auf der Batterie\nCharge: 97%"),
    (GERMAN | {"chrage": "Ladung: {soc}%"}, "unknown text 'chrage'", GERMAN_OUTAGE),
    (GERMAN | {"charge": 97}, "charge must be text", "🔌 Strom ist weg, das Haus läuft auf der Batterie\nCharge: 97%"),
    (GERMAN | {"charge": "Ladung: {sco}%"}, "charge must have the fields {soc} and no others",
     "🔌 Strom ist weg, das Haus läuft auf der Batterie\nCharge: 97%"),
    (GERMAN | {"charge": "Ladung"}, "charge must have the fields {soc} and no others",
     "🔌 Strom ist weg, das Haus läuft auf der Batterie\nCharge: 97%"),
    (GERMAN | {"power_off": "🔌 Strom ist weg seit {since}"}, "power_off must have no fields",
     "🔌 Power is off, the home runs on the battery\nLadung: 97%"),
    (GERMAN | {"charge": "Ladung: {soc%"}, "charge: expected '}' before end of string",
     "🔌 Strom ist weg, das Haus läuft auf der Batterie\nCharge: 97%"),
    (GERMAN | {"charge": "Ladung: {}%"}, "charge must have the fields {soc} and no others",
     "🔌 Strom ist weg, das Haus läuft auf der Batterie\nCharge: 97%"),
])
def test_what_the_file_lacks_or_gets_wrong_stays_english_and_is_said_at_once(world, monkeypatch, texts, problem, outage):
    use_texts(monkeypatch, toml(texts))
    assert world.run() == [broken(problem)]
    assert world.run(on_battery=True) == [outage]
    assert logged().count(f" WARNING texts: {problem}\n") == 2


def test_several_problems_are_said_together(world, monkeypatch):
    texts = {key: text for key, text in GERMAN.items() if key != "volts"} | {"charge": 97, "chrage": "Ladung"}
    use_texts(monkeypatch, toml(texts))
    assert world.run() == [broken("charge must be text; unknown text 'chrage'; missing: volts")]


def test_the_broken_texts_message_comes_again_when_the_problem_changes_or_comes_back(world, monkeypatch):
    file = use_texts(monkeypatch, toml(GERMAN | {"chrage": ""}))
    assert world.run() == [broken("unknown text 'chrage'")]
    assert world.run() == []
    file.write_text(toml(GERMAN | {"chrage": "", "charge": 1}), encoding="utf-8")
    assert world.run() == [broken("charge must be text; unknown text 'chrage'")]  # in the order of the file
    file.write_text(toml(GERMAN), encoding="utf-8")
    assert world.run() == []
    assert "texts" not in world.state
    file.write_text(toml(GERMAN | {"chrage": ""}), encoding="utf-8")
    assert world.run() == [broken("unknown text 'chrage'")]


def test_the_broken_texts_message_is_retried_while_telegram_is_down(world, monkeypatch):
    use_texts(monkeypatch, toml(GERMAN | {"chrage": ""}))
    assert world.run(telegram_down=True) == []
    assert world.run(telegram_down=False) == [broken("unknown text 'chrage'")]
    assert world.run() == []


def test_a_broken_texts_file_and_a_broken_config_are_both_said(world, monkeypatch):
    use_texts(monkeypatch, toml(GERMAN | {"chrage": ""}))
    b.CONFIG_FILE.write_text("[[plugs]\n", encoding="utf-8")
    texts_said, config_said = world.run()
    assert texts_said == broken("unknown text 'chrage'")
    assert config_said.startswith("⚠️ config.toml is broken, so I don't check the plugs until it is fixed:\n")
