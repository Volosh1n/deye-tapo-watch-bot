"""Every language that comes with the bot says the same: each file in locales/ against locales/en.toml.

The bot itself takes a file that lacks a text (that text stays English, test_texts.py), so without this check a text
added to one file and forgotten in another would show only in a message, in the wrong language.
"""
import tomllib
import unicodedata
from pathlib import Path

import pytest

import deye_tapo_watch_bot as b

LOCALES = sorted(Path(b.__file__).with_name("locales").glob("*.toml"))


def read(path):
    return tomllib.loads(path.read_text(encoding="utf-8"))


ENGLISH = read(b.ENGLISH_TEXTS)


def signs(text):
    """Its pictures, in their order: 🔌, ⚠, 💡…"""
    return [char for char in text if unicodedata.category(char) == "So"]


def words(text):
    """Its letters outside the {fields}."""
    return "".join(char for part, *_ in b.string.Formatter().parse(text) for char in part if char.isalpha())


def differences(texts, english=ENGLISH):
    """What is not in these texts as it is in the English ones: a line for each thing."""
    found = [f"{key}: missing" for key in english if key not in texts]
    found += [f"{key}: not in the English texts" for key in texts if key not in english]
    if not found and list(texts) != list(english):
        first = next(key for key, there in zip(texts, english) if key != there)
        found.append(f"{first}: not in the order of the English texts")
    for key in (key for key in english if key in texts):
        text, there = texts[key], english[key]
        if not isinstance(text, str) or not text.strip():
            found.append(f"{key}: empty")
            continue
        if b.text_fields(text) != b.text_fields(there):
            found.append(f"{key}: other {{fields}}")
        if signs(text) != signs(there):
            found.append(f"{key}: other signs")
        if text.count("\n") != there.count("\n"):
            found.append(f"{key}: another number of lines")
        if english is not texts and words(there) and text == there:
            found.append(f"{key}: left in English")
    return found


def test_there_are_languages_to_check():
    assert b.ENGLISH_TEXTS in LOCALES and len(LOCALES) > 1  # or the check below would check nothing


@pytest.mark.parametrize("path", [path for path in LOCALES if path != b.ENGLISH_TEXTS], ids=lambda path: path.name)
def test_every_language_has_the_same_texts_as_english(path):
    assert differences(read(path)) == []


def test_the_english_texts_are_whole():
    assert differences(ENGLISH) == []


# --- the check itself: it names what is wrong -----------------------------------------------------

SOME = {"power_off": "🔌 Power is off", "charge": "Charge: {soc}%", "notice": "⚠️ One\nTwo", "bare": "{soc}%"}
GERMAN = {"power_off": "🔌 Strom ist weg", "charge": "Ladung: {soc}%", "notice": "⚠️ Eins\nZwei", "bare": "{soc}%"}


@pytest.mark.parametrize("texts, found", [
    (GERMAN, []),
    ({key: text for key, text in GERMAN.items() if key != "charge"}, ["charge: missing"]),
    (GERMAN | {"chrage": "Ladung"}, ["chrage: not in the English texts"]),
    (dict(reversed(GERMAN.items())), ["bare: not in the order of the English texts"]),
    (GERMAN | {"charge": " "}, ["charge: empty"]),
    (GERMAN | {"charge": 97}, ["charge: empty"]),
    (GERMAN | {"charge": "Ladung"}, ["charge: other {fields}"]),
    (GERMAN | {"power_off": "Strom ist weg"}, ["power_off: other signs"]),
    (GERMAN | {"power_off": "💡 Strom ist weg"}, ["power_off: other signs"]),
    (GERMAN | {"notice": "⚠️ Eins und zwei"}, ["notice: another number of lines"]),
    (GERMAN | {"power_off": "🔌 Power is off"}, ["power_off: left in English"]),
])
def test_the_check_names_every_difference(texts, found):
    assert differences(texts, SOME) == found
