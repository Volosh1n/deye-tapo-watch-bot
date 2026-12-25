"""Every minute: warn in Telegram while the home runs on the Deye battery and a Tapo plug from config.toml
is on, naming what to turn off, or, for a plug set to on_battery = "turn_off" there, turn it off and say so.
Without plugs in config.toml, only the station is watched.

Runs as a long-lived service (`--serve`), so the libraries are loaded once; without it, checks once.

Deye is only read (Modbus function 0x03 through the Solarman logger), never written to. A plug is only read too, but
for that one command, "off"; the bot never turns anything on.
Device IPs can't be pinned in the router, so a device that can't be read at its IP is searched for
on the network in the same check (the logger by its serial number, a plug by its name) and its new IP
is kept in state.json. Errors are logged and the job stays silent, except for a daily notice about
a device that has been unreachable for hours and for a broken config.toml, said at once and then on the last
line of every message until it is fixed. Which messages come with a sound, which silently and which not at all,
and the quiet hours, are in [notifications] of config.toml (DEFAULT_LEVELS without it).

The messages are in English (locales/en.toml) unless TEXTS_FILE in .env names a file of other texts; what that
file lacks or gets wrong stays English, and that is said at once, in English.
"""
import asyncio
import contextlib
import gzip
import json
import logging
import math
import os
import re
import signal
import string
import sys
import threading
import time
import tomllib
import urllib.parse
import urllib.request
import zlib
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import partial
from pathlib import Path

from dotenv import load_dotenv
from kasa import Credentials, Discover
from pysolarmanv5 import PySolarmanV5

# Deye single-phase hybrid holding registers
REG_GRID_VOLTAGE = 150  # 0.1 V
REG_LOAD_POWER = 178  # W: what the home takes
REG_BATTERY_SOC = 184  # %
REG_BATTERY_POWER = 190  # W, signed: above 0 the battery gives power (discharges), below 0 it takes it (charges)
REG_GRID_STATUS = 194  # 0 = off-grid, i.e. the home runs on the battery; 1 = on-grid
GRID_STATUS_OFF_GRID = 0
LOGGER_PORT = 8899
MODBUS_READ_HOLDING_REGISTERS = 0x03

MINUTE = 60  # seconds
HOUR = 60 * MINUTE

UNREACHABLE_NOTICE_AFTER = 3 * HOUR
UNREACHABLE_NOTICE_EVERY = 24 * HOUR

FULL_SOC = 100
LOW_SOC_LEVELS = (50, 40, 30, 20, 10, 5)  # on the battery, running down to each is announced once per outage
# The grid voltage is read on the grid side: ~5 V with the grid gone, 180 V and more with it live.
LIVE_GRID_VOLTAGE = 50
# After an outage the station takes the grid back only at a voltage between these, unless [grid] in config.toml
# says otherwise: on the Deye's screen, System Setup → Grid Setting, page Grid Set2 ("Grid Setting/Connect"), the
# block "Reconnect after trip", Low voltage and High voltage. A voltage outside them is marked in the messages.
DEFAULT_RECONNECT_VOLTAGE = (186, 253)
LIVE_GRID_REMINDER_EVERY = 15 * MINUTE  # on the battery while the grid has voltage, a silent reminder this often
DAY_GAP = 5 * MINUTE  # longer between two readings of the Deye, what the light did meanwhile is unknown


@dataclass(frozen=True)
class Plug:
    """A plug from config.toml: none of them may stay on while the home runs on the battery."""
    key: str  # its section in state.json and its name in the log
    tapo_name: str  # its name in the Tapo app
    name: str  # what the messages call it: the "water heater" is on
    name_to_turn_off: str  # its form after "turn off", where a language changes the word
    is_on_word: str | None  # "is on" in the form that agrees with name; None: is_on of the texts
    on_battery: str = "notify"  # what the bot does about it then, one of ON_BATTERY


PLUG_SETTINGS = ("key", "tapo_name", "name", "name_to_turn_off", "is_on", "on_battery")
REQUIRED_PLUG_SETTINGS = ("key", "tapo_name", "name")
ON_BATTERY = ("notify", "turn_off")  # only say that the plug is on; turn it off and say so (turn_off_plugs)
PLUG_KEY = re.compile(r"[a-z][a-z0-9_]*")

# How a message comes, from the highest level down: critical always with a sound; normal with a sound, but silently
# in the quiet hours; quiet always silently; off not at all (it counts as sent all the same).
LEVELS = ("critical", "normal", "quiet", "off")
# The kinds of messages and their levels, unless [notifications.levels] in config.toml says otherwise.
DEFAULT_LEVELS = {
    "plugs_on": "critical",  # a plug on while the home runs on the battery; can't be off
    "plugs_turned_off": "normal",  # the plugs the bot has turned off itself
    "power_off": "normal",  # the power is off, or off again
    "power_back": "normal",  # the power is back, or back while the station still waits
    "battery_low": "normal",  # the battery running down to a level of LOW_SOC_LEVELS
    "unreachable": "normal",  # the Deye or a plug unreachable for hours
    "grid_voltage": "normal",  # the station on the battery though the grid has voltage: the switch and the return
    "grid_voltage_reminder": "quiet",  # the reminders while it stays so
    "charged": "quiet",  # charged to 100%
    "day_summary": "quiet",  # the summary of the day
}
QUIET_HOURS_TIME = re.compile(r"([01]\d|2[0-3]):([0-5]\d)")  # "HH:MM"


@dataclass(frozen=True)
class Notifications:
    """[notifications] of config.toml: the level of each kind of message (DEFAULT_LEVELS), and the quiet hours as
    (from, to) in minutes after the local midnight, from in them and to not; None: no quiet hours."""
    levels: dict
    quiet_hours: tuple | None = None


DEFAULT_NOTIFICATIONS = Notifications(DEFAULT_LEVELS)

ENV_FILE = Path(__file__).with_name(".env")
CONFIG_FILE = Path(__file__).with_name("config.toml")
ENGLISH_TEXTS = Path(__file__).with_name("locales") / "en.toml"
# In English whatever TEXTS_FILE says: it is that file that is broken.
TEXTS_BROKEN = (
    "⚠️ The texts file (TEXTS_FILE in .env) is broken:\n{problem}\n"
    "Until it is fixed, English stands in for what it lacks or gets wrong; everything else works as usual."
)
STATE_FILE = Path(__file__).with_name("state.json")
# Created by systemd-timesyncd once the clock is set from the internet; gone after a reboot.
CLOCK_SYNCED = Path("/run/systemd/timesync/synchronized")
CLOCK_POLL = 5
CLOCK_WAIT = 10 * MINUTE

log = logging.getLogger("deye_tapo_watch_bot")


def require_env(name):
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"{name} is not set in .env")
    return value


# The texts of the messages (key -> a template for str.format) and what is wrong with the texts file, or None;
# both set by main() at every check.
texts = {}
texts_problem = None


def text_fields(text):
    """The names of the {fields} of a text; ValueError if its braces are broken."""
    return {name for _, name, _, _ in string.Formatter().parse(text) if name is not None}


def load_texts():
    """(texts, problem): the English texts of locales/en.toml, each replaced by its counterpart from the file at
    TEXTS_FILE in .env, if that is set (a relative path is counted from the folder of .env). What the file lacks
    or gets wrong (an unknown text, other {fields}) stays English, and problem says what it is; None if nothing.
    Read at every check, so an edit takes effect without a restart."""
    english = tomllib.loads(ENGLISH_TEXTS.read_text(encoding="utf-8"))
    path = os.environ.get("TEXTS_FILE")
    if not path:
        return english, None
    try:
        # parents[0] rather than .parent: test_read_only would take that for python-kasa's Device.parent.
        own = tomllib.loads((ENV_FILE.parents[0] / path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        return english, f"can't read it: {exc}"
    except tomllib.TOMLDecodeError as exc:
        return english, f"not valid TOML: {exc}"
    texts, problems = dict(english), []
    for key, text in own.items():
        if key not in english:
            problems.append(f"unknown text {key!r}")
        elif not isinstance(text, str):
            problems.append(f"{key} must be text")
        else:
            try:
                fields = text_fields(text)
            except ValueError as exc:
                problems.append(f"{key}: {exc}")
                continue
            needed = text_fields(english[key])
            if fields == needed:
                texts[key] = text
            elif needed:
                problems.append(f"{key} must have the fields {', '.join(f'{{{name}}}' for name in sorted(needed))}"
                                " and no others")
            else:
                problems.append(f"{key} must have no fields")
    missing = [key for key in english if key not in own]
    if missing:
        problems.append(f"missing: {', '.join(missing)}")
    return texts, "; ".join(problems) or None


def t(key, **fields):
    """The text under this key with its {fields} filled in."""
    return texts[key].format(**fields)


class ConfigError(Exception):
    """config.toml can't be used; the message says what is wrong in it."""


def parse_config(text):
    """(plugs, notifications, reconnect voltage, {a broken section: what is wrong with it}) from config.toml.

    Anything not as described in parse_plugs, parse_notifications and parse_grid is an error rather than ignored: a
    typo would otherwise drop a plug or a word without a sign. A broken file or [[plugs]] raises ConfigError. A
    broken [notifications] or [grid] leaves the plugs be, so a mistake in the hours doesn't stop the alerts: that
    section is then as by default (the messages at their default levels, without quiet hours; the voltages of
    DEFAULT_RECONNECT_VOLTAGE).
    """
    try:
        config = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"not valid TOML: {exc}") from None
    unknown = sorted(config.keys() - {"plugs", "notifications", "grid"})
    if unknown:
        raise ConfigError(f"unknown setting {unknown[0]!r}")
    plugs, problems = parse_plugs(config.get("plugs", [])), {}
    try:
        notifications = parse_notifications(config.get("notifications", {}))
    except ConfigError as exc:
        notifications, problems["notifications"] = DEFAULT_NOTIFICATIONS, str(exc)
    try:
        voltage = parse_grid(config.get("grid", {}))
    except ConfigError as exc:
        voltage, problems["grid"] = DEFAULT_RECONNECT_VOLTAGE, str(exc)
    return plugs, notifications, voltage, problems


def parse_notifications(table):
    """[notifications]: quiet_hours = { from = "HH:MM", to = "HH:MM" }, across midnight or not, and
    [notifications.levels]: a kind of message of DEFAULT_LEVELS = its level of LEVELS. Both optional."""
    if not isinstance(table, dict):
        raise ConfigError("notifications must be a [notifications] table")
    unknown = sorted(table.keys() - {"quiet_hours", "levels"})
    if unknown:
        raise ConfigError(f"[notifications]: unknown setting {unknown[0]!r}")
    quiet_hours = None
    if "quiet_hours" in table:
        hours = table["quiet_hours"]
        if not isinstance(hours, dict):
            raise ConfigError('[notifications] quiet_hours must be like { from = "01:00", to = "09:00" }')
        unknown = sorted(hours.keys() - {"from", "to"})
        if unknown:
            raise ConfigError(f"[notifications] quiet_hours: unknown setting {unknown[0]!r}")
        minutes = []
        for end in ("from", "to"):
            if end not in hours:
                raise ConfigError(f"[notifications] quiet_hours: no {end}")
            match = isinstance(hours[end], str) and QUIET_HOURS_TIME.fullmatch(hours[end])
            if not match:
                raise ConfigError(f'[notifications] quiet_hours: {end} must be "HH:MM", like "01:00"')
            minutes.append(int(match[1]) * 60 + int(match[2]))
        if minutes[0] == minutes[1]:
            raise ConfigError("[notifications] quiet_hours: from and to are the same time")
        quiet_hours = tuple(minutes)
    levels = table.get("levels", {})
    if not isinstance(levels, dict):
        raise ConfigError("[notifications] levels must be a [notifications.levels] table")
    for kind, level in levels.items():
        if kind not in DEFAULT_LEVELS:
            raise ConfigError(f"[notifications.levels]: unknown kind of message {kind!r}")
        if level not in LEVELS:
            raise ConfigError(f'[notifications.levels] {kind} must be "critical", "normal", "quiet" or "off"')
        if kind == "plugs_on" and level == "off":
            raise ConfigError('[notifications.levels] plugs_on can\'t be "off": '
                              "for no alerts about the plugs, remove the [[plugs]]")
    return Notifications(DEFAULT_LEVELS | levels, quiet_hours)


def parse_grid(table):
    """[grid]: reconnect_voltage = { low = 186.0, high = 253.0 }, in volts, as in the station's settings
    (DEFAULT_RECONNECT_VOLTAGE says where); optional. (low, high)."""
    if not isinstance(table, dict):
        raise ConfigError("grid must be a [grid] table")
    unknown = sorted(table.keys() - {"reconnect_voltage"})
    if unknown:
        raise ConfigError(f"[grid]: unknown setting {unknown[0]!r}")
    if "reconnect_voltage" not in table:
        return DEFAULT_RECONNECT_VOLTAGE
    voltage = table["reconnect_voltage"]
    if not isinstance(voltage, dict):
        raise ConfigError("[grid] reconnect_voltage must be like { low = 186.0, high = 253.0 }")
    unknown = sorted(voltage.keys() - {"low", "high"})
    if unknown:
        raise ConfigError(f"[grid] reconnect_voltage: unknown setting {unknown[0]!r}")
    for end in ("low", "high"):
        if end not in voltage:
            raise ConfigError(f"[grid] reconnect_voltage: no {end}")
        value = voltage[end]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ConfigError(f"[grid] reconnect_voltage: {end} must be a number of volts, like 186.0")
    low, high = voltage["low"], voltage["high"]
    if low <= LIVE_GRID_VOLTAGE:
        raise ConfigError(f"[grid] reconnect_voltage: low must be above {LIVE_GRID_VOLTAGE} V: "
                          "up to that the grid counts as gone")
    if high <= low:
        raise ConfigError("[grid] reconnect_voltage: high must be above low")
    return low, high


def parse_plugs(tables):
    """The [[plugs]] tables, in their order. Each has key, tapo_name and name; where the words differ from name and
    is_on of the texts, name_to_turn_off and is_on; and on_battery, one of ON_BATTERY, "notify" without it. No plugs
    at all is fine."""
    if not isinstance(tables, list) or not all(isinstance(table, dict) for table in tables):
        raise ConfigError("plugs must be [[plugs]] tables")
    plugs, used = [], {}
    for number, table in enumerate(tables, 1):
        where = f"[[plugs]] #{number}"
        unknown = sorted(table.keys() - set(PLUG_SETTINGS))
        if unknown:
            raise ConfigError(f"{where}: unknown setting {unknown[0]!r}")
        for setting in PLUG_SETTINGS:
            if setting not in table:
                if setting in REQUIRED_PLUG_SETTINGS:
                    raise ConfigError(f"{where}: no {setting}")
            elif not isinstance(table[setting], str):
                raise ConfigError(f"{where}: {setting} must be text")
            elif not table[setting].strip():
                raise ConfigError(f"{where}: {setting} is empty")
        key, tapo_name, name = table["key"], table["tapo_name"], table["name"]
        if not PLUG_KEY.fullmatch(key):
            raise ConfigError(f"{where}: key must be lowercase Latin letters, digits and _, from a letter on "
                              "(like water_heater)")
        if key in STATE_SHAPE:
            raise ConfigError(f"{where}: key {key!r} is taken by the bot itself")
        on_battery = table.get("on_battery", "notify")
        if on_battery not in ON_BATTERY:
            raise ConfigError(f'{where}: on_battery must be "notify" or "turn_off"')
        for setting in ("key", "tapo_name"):
            value = table[setting]
            if (setting, value) in used:
                raise ConfigError(f"{where}: {setting} {value!r} is already used by #{used[setting, value]}")
            used[setting, value] = number
        plugs.append(Plug(key, tapo_name, name, table.get("name_to_turn_off", name), table.get("is_on"), on_battery))
    return plugs


def load_config():
    """(plugs, notifications, reconnect voltage, problem, {a broken section: its problem}) from config.toml: without
    the file, no plugs and the defaults; with a broken one, the same and what is wrong; with a broken
    [notifications] or [grid], the plugs, that section's defaults and what is wrong with it. Read at every check,
    so an edit takes effect without a restart."""
    try:
        text = CONFIG_FILE.read_text(encoding="utf-8")
    except FileNotFoundError:
        return [], DEFAULT_NOTIFICATIONS, DEFAULT_RECONNECT_VOLTAGE, None, {}
    except (OSError, UnicodeDecodeError) as exc:
        return [], DEFAULT_NOTIFICATIONS, DEFAULT_RECONNECT_VOLTAGE, f"can't read it: {exc}", {}
    try:
        plugs, notifications, voltage, problems = parse_config(text)
    except ConfigError as exc:
        return [], DEFAULT_NOTIFICATIONS, DEFAULT_RECONNECT_VOLTAGE, str(exc), {}
    return plugs, notifications, voltage, None, problems


# What is wrong with config.toml at this check, or None; every message then says the config is broken.
config_problem = None
# How the messages come at this check: [notifications] of config.toml, or the defaults.
notifications = DEFAULT_NOTIFICATIONS
# (low, high): the voltages the station takes the grid back between, at this check: [grid] of config.toml, or the
# default.
reconnect_voltage = DEFAULT_RECONNECT_VOLTAGE


def report_problem(state, section, problem, message):
    """Say a broken file (config.toml, the texts) in Telegram at once, once per problem: state[section] keeps the
    problem said. A fixed file is forgotten, so the same problem coming back is said again."""
    if problem is None:
        state.pop(section, None)
        return
    if state.get(section, {}).get("problem") != problem and sent(message.format(problem=problem), config_note=False):
        state[section] = {"problem": problem}


# --- Deye ---------------------------------------------------------------------------------------

class ReadOnlySolarman(PySolarmanV5):
    """Refuses to send anything to the inverter except "read holding registers".

    In pysolarmanv5 3.0.6 every Modbus request, raw ones included, goes through this method.
    """

    def _send_receive_modbus_frame(self, mb_request_frame):
        function_code = mb_request_frame[1]
        if function_code != MODBUS_READ_HOLDING_REGISTERS:
            raise PermissionError(f"Modbus function {function_code:#04x} refused: Deye is read-only")
        return super()._send_receive_modbus_frame(mb_request_frame)


def read_deye(host):
    """Return (grid_voltage, grid_status, battery_soc, load_power, battery_power)."""
    modbus = ReadOnlySolarman(host, int(require_env("DEYE_LOGGER_SN")), port=LOGGER_PORT, mb_slave_id=1, socket_timeout=10)
    try:
        block = modbus.read_holding_registers(REG_GRID_VOLTAGE, REG_GRID_STATUS - REG_GRID_VOLTAGE + 1)
    finally:
        modbus.disconnect()

    def reg(address):
        return block[address - REG_GRID_VOLTAGE]

    def signed(address):  # a 16-bit two's complement value
        value = reg(address)
        return value - 0x10000 if value >= 0x8000 else value

    return (reg(REG_GRID_VOLTAGE) / 10, reg(REG_GRID_STATUS), reg(REG_BATTERY_SOC), reg(REG_LOAD_POWER),
            signed(REG_BATTERY_POWER))


# A UDP socket "connected" to an address outside the home network gets the Pi's address its packets would go out
# from; a UDP connect sends nothing. 192.0.2.1 is reserved for documentation (RFC 5737): it is nobody's.
ROUTE_PROBE = ("192.0.2.1", 9)


async def own_address():
    """The Pi's address in the home network; an OSError if it has no network."""
    transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
        asyncio.DatagramProtocol, remote_addr=ROUTE_PROBE)
    try:
        return transport.get_extra_info("sockname")[0]
    finally:
        transport.close()


async def hosts_with_open_port(subnet, port):
    limit = asyncio.Semaphore(64)

    async def is_open(host):
        async with limit:
            try:
                _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=1)
            except OSError:
                return False
            writer.close()
            return True

    hosts = [f"{subnet}.{i}" for i in range(1, 255)]
    found = await asyncio.gather(*(is_open(host) for host in hosts))
    return [host for host, is_found in zip(hosts, found) if is_found]


def search_deye(tried):
    """Find the logger in the /24 of the Pi's own address: only our logger answers a request with our serial."""
    subnet = asyncio.run(own_address()).rsplit(".", 1)[0]
    for host in asyncio.run(hosts_with_open_port(subnet, LOGGER_PORT)):
        if host in tried:
            continue
        try:
            return host, read_deye(host)
        except Exception as exc:
            log.warning("deye: %s has port %s open but did not answer: %s", host, LOGGER_PORT, exc)
    raise RuntimeError(f"logger not found in {subnet}.0/24")


# --- Tapo plugs ---------------------------------------------------------------------------------

def plug_credentials():
    return Credentials(require_env("TAPO_USERNAME"), require_env("TAPO_PASSWORD"))


@contextlib.asynccontextmanager
async def plug_at(host, credentials, alias):
    """The plug at this IP, read, if it is the one with this name in the Tapo app."""
    device = await Discover.discover_single(host, credentials=credentials)  # raises if nothing answers there
    try:
        await device.update()
        if device.alias != alias:
            raise RuntimeError(f"this is {device.alias!r}, not {alias!r}")
        yield device
    finally:
        await device.disconnect()


async def _read_plug(host, credentials, alias):
    async with plug_at(host, credentials, alias) as device:
        return device.is_on


def read_plug(host, tapo_name):
    return asyncio.run(_read_plug(host, plug_credentials(), tapo_name))


async def _turn_off_plug(host, credentials, alias):
    async with plug_at(host, credentials, alias) as device:
        await device.turn_off()  # the only command the bot ever gives a device
        await device.update()
        if device.is_on:
            raise RuntimeError("it is still on after the command")


def turn_off_plug(host, tapo_name):
    """Turn the plug at this IP off; fails unless it has this name and then reads as off."""
    asyncio.run(_turn_off_plug(host, plug_credentials(), tapo_name))


async def _search_plug(credentials, alias, tried):
    devices = await Discover.discover(credentials=credentials)
    try:
        for host, device in devices.items():
            if host in tried:
                continue
            try:
                await device.update()
            except Exception as exc:
                log.warning("plug search: can't read %s: %s", host, exc)
                continue
            if device.alias == alias:
                return host, device.is_on
    finally:
        for device in devices.values():
            await device.disconnect()
    raise RuntimeError(f"no plug named {alias!r} answered the network search")


def search_plug(tried, tapo_name):
    return asyncio.run(_search_plug(plug_credentials(), tapo_name, tried))


# --- Locating devices and tracking how long they are unreachable --------------------------------

def locate(name, entry, read, search):
    """Read the device at its last known IP; if there's none or it can't be read there, search the network for it
    at once. .env has no IPs: the bot finds the devices itself and remembers where (state.json).

    A wrong password counts too: once the router hands out the IPs anew, the old IP may belong to a plug
    of another Tapo account (it has happened).
    The search runs in every check that misses the device, so one that comes back to the network late
    is found in the first check after that.
    """
    tried = []
    host = entry.get("host")
    if host:
        tried.append(host)
        try:
            return host, read(host)
        except Exception as exc:
            log.warning("%s: no answer at %s: %s", name, host, exc)
    return search(tried)


def notify_if_long_unreachable(entry, text, **text_fields):
    now = time.time()
    since = entry.setdefault("failing_since", now)
    if now - since < UNREACHABLE_NOTICE_AFTER or now - entry.get("notified_at", 0) < UNREACHABLE_NOTICE_EVERY:
        return
    try:
        delivered = deliver(text.format(since=time.strftime("%d.%m %H:%M", time.localtime(since)), **text_fields),
                            ["unreachable"])
    except Exception as exc:
        log.error("telegram: %s", exc)
        return
    log.info("unreachable notice sent" if delivered else "unreachable notice not sent: off in config.toml")
    entry["notified_at"] = now


def check(state, name, read, search, unreachable_text, **text_fields):
    """Return the device reading, or None if the device can't be reached."""
    entry = state.setdefault(name, {})
    try:
        host, result = locate(name, entry, read, search)
    except Exception as exc:
        log.error("%s: %s", name, exc)
        notify_if_long_unreachable(entry, unreachable_text, **text_fields)
        return None

    if host != entry.get("host"):
        log.info("%s: found at %s", name, host)
    entry["host"] = host
    entry.pop("failing_since", None)
    entry.pop("notified_at", None)
    return result


# --- Telegram and state -------------------------------------------------------------------------

def listed(words):
    """"a", "a and b", "a, b and c", in the words of list_last."""
    return t("list_last", list=", ".join(words[:-1]), last=words[-1]) if len(words) > 1 else "".join(words)


def plugs_on_phrases(plugs_on):
    """(what is on, what to turn off), e.g. ("Water heater and dryer are on", "water heater and dryer").
    A name keeps its own capitals ("LG washer")."""
    names = listed([plug.name for plug in plugs_on])
    is_on = (plugs_on[0].is_on_word or t("is_on")) if len(plugs_on) == 1 else t("are_on")
    return f"{names[:1].upper()}{names[1:]} {is_on}", listed([plug.name_to_turn_off for plug in plugs_on])


def unwatched_plugs(plugs):
    """What the Deye notice says about the plugs it can't warn about; nothing without plugs."""
    return t("deye_unreachable_plugs", plugs=listed([plug.name_to_turn_off for plug in plugs])) if plugs else ""


def alert_text(plugs_on, soc):
    """The plugs to turn off while the home is on the battery, and the charge."""
    plugs_are_on, to_turn_off = plugs_on_phrases(plugs_on)
    return "\n".join([t("plugs_on_on_battery", plugs_on=plugs_are_on, to_turn_off=to_turn_off), t("charge", soc=soc)])


def turned_off_line(plugs):
    return t("plugs_turned_off", plugs=listed([plug.name_to_turn_off for plug in plugs]))


def turned_off_text(plugs, soc):
    """What the bot has turned off, when the power-off message hasn't said it."""
    return "\n".join([turned_off_line(plugs), t("charge", soc=soc)])


def grid_voltage_phrase(voltage):
    """The voltage, and against the norm (the station's reconnect voltage) if outside it."""
    low, high = reconnect_voltage
    norm = {"low": f"{low:g}", "high": f"{high:g}"}  # 186.0 as 186, 287.5 as is
    if voltage > high:
        return t("volts_above_norm", voltage=voltage, **norm)
    if voltage < low:
        return t("volts_below_norm", voltage=voltage, **norm)
    return t("volts", voltage=voltage)


def left_live_grid(voltage):
    """Whether the switch to the battery at this grid voltage was the station's own: the grid still had voltage."""
    return voltage is not None and voltage > LIVE_GRID_VOLTAGE


def power_off_text(soc, plugs_on, grid_seconds, voltage=None, turned_off=()):
    """A line each: what happened, what to turn off, what the bot has turned off itself, the grid voltage, the
    charge, how long the power was on."""
    live = left_live_grid(voltage)
    lines = [t("station_left_live_grid") if live else t("power_off")]
    if plugs_on:
        plugs_are_on, to_turn_off = plugs_on_phrases(plugs_on)
        lines.append(t("plugs_on_turn_off", plugs_on=plugs_are_on, to_turn_off=to_turn_off))
    if turned_off:
        lines.append(turned_off_line(turned_off))
    if live:
        lines.append(t("voltage", voltage=grid_voltage_phrase(voltage)))
    lines.append(t("charge", soc=soc))
    if grid_seconds is not None:
        lines.append(t("light_was_on_for", duration=format_duration(grid_seconds)))
    return "\n".join(lines)


def send_telegram(text, silent=False, at=None, config_note=True):
    """Send to every chat in TELEGRAM_CHAT_IDS, a time on the first line; fails only if nobody got the message.

    silent: the message comes without a sound (Telegram's disable_notification).
    at: the time on the first line, if not the time of sending.
    config_note: while config.toml is broken, say so on the last line.
    """
    url = f"https://api.telegram.org/bot{require_env('TELEGRAM_BOT_TOKEN')}/sendMessage"
    chat_ids = [chat_id.strip() for chat_id in require_env("TELEGRAM_CHAT_IDS").split(",") if chat_id.strip()]
    if config_note and config_problem is not None:
        text = f"{text}\n{t('config_broken_note')}"
    text = f"{time.strftime('%H:%M', time.localtime(time.time() if at is None else at))}\n{text}"
    delivered = 0
    for chat_id in chat_ids:
        fields = {"chat_id": chat_id, "text": text}
        if silent:
            fields["disable_notification"] = "true"
        data = urllib.parse.urlencode(fields).encode()
        try:
            with urllib.request.urlopen(url, data=data, timeout=15) as response:
                response.read()
            delivered += 1
        except Exception as exc:
            log.error("telegram: chat %s: %s", chat_id, exc)
    if not delivered:
        raise RuntimeError("the message reached no chat")


def level_of(kinds):
    """The level of a message about these kinds of things (DEFAULT_LEVELS): the highest of theirs in config.toml;
    normal for a message of no kind (a broken file)."""
    return min((notifications.levels[kind] for kind in kinds), key=LEVELS.index, default="normal")


def in_quiet_hours(seconds):
    """Whether this moment falls in the quiet hours of config.toml, in local time."""
    if notifications.quiet_hours is None:
        return False
    start, end = notifications.quiet_hours
    local = time.localtime(seconds)
    minute = local.tm_hour * 60 + local.tm_min
    return start <= minute < end if start < end else start <= minute or minute < end


def deliver(text, kinds, at=None, config_note=True):
    """send_telegram at the level of these kinds of message (level_of): with a sound or without it, or not at all
    when the level is off; return whether it was sent. The quiet hours go by the time of sending, not by at."""
    level = level_of(kinds)
    if level == "off":
        return False
    silent = level == "quiet" or (level == "normal" and in_quiet_hours(time.time()))
    send_telegram(text, silent, at, config_note)
    return True


def sent(text, *kinds, at=None, config_note=True):
    """deliver() that logs instead of raising; return whether the message is done with: anybody got it, or its
    level is off, so it isn't tried again."""
    try:
        delivered = deliver(text, kinds, at, config_note)
    except Exception as exc:
        log.error("telegram: %s", exc)
        return False
    log.info("sent: %s" if delivered else "not sent, off in config.toml: %s", text.replace("\n", " | "))
    return True


def format_duration(seconds):
    hours, minutes = divmod(round(seconds / MINUTE), HOUR // MINUTE)
    if hours and minutes:
        return t("hours_minutes", hours=hours, minutes=minutes)
    return t("hours", hours=hours) if hours else t("minutes", minutes=minutes)


def power_back_text(soc, lasted_seconds, voltage=None, grid_stayed_live=False):
    if grid_stayed_live:
        # The grid never went dead, so the light was there all along.
        lines, lasted = [t("station_back_on_grid")], "was_on_battery_for"
        if voltage is not None:
            lines.append(t("voltage", voltage=t("volts", voltage=voltage)))
    else:
        lines, lasted = [t("power_back")], "light_was_off_for"
        if voltage is not None:
            lines.append(t("voltage", voltage=grid_voltage_phrase(voltage)))  # at the check that saw the switch
    lines.append(t("charge", soc=soc))
    if lasted_seconds is not None:
        lines.append(t(lasted, duration=format_duration(lasted_seconds)))
    return "\n".join(lines)


def update_power(state, on_battery, grid_voltage=None):
    """Remember when the home switches between the grid and the battery; return state["power"].

    A switch starts state["power"] afresh, so whatever was counted in the period just over (the levels the
    battery ran down to, the reminders sent) goes with it; but not the plugs the bot turned off and hasn't yet said
    so (turn_off_plugs): the home has to know why they are off.
    power["grid_live"]: on the battery, whether the grid has had voltage all along so far; back on the grid,
    whether it had all along the battery period just over.
    power["light_off_since"]: on the battery after the station left a live grid, when the grid went dead: the
    power is off from then on, not from the switch.
    power["grid_change"]: on the battery once the grid has gone dead, its voltage coming back or going again
    (see note_grid_change).
    """
    power = state.get("power", {})
    live = grid_voltage is not None and grid_voltage > LIVE_GRID_VOLTAGE
    if power.get("on_battery") != on_battery:
        first_run = "on_battery" not in power
        now = time.time()
        # Back on the grid after a live grid went dead, the power was off from then, not from the switch.
        start = power.get("light_off_since", power.get("since"))
        state["power"] = {
            "on_battery": on_battery,
            # A switch that happened before the bot's first run has no known start and isn't announced.
            "since": None if first_run else now,
            "announced": first_run,
            # How long the grid, the battery or the outage lasted before this switch, if the bot saw it start.
            "lasted_seconds": None if start is None else now - start,
            # The grid voltage at the switch: the fact behind the switch message.
            "voltage": None if grid_voltage is None else round(grid_voltage),
            "grid_live": live if on_battery else power.get("grid_live", False),
        }
        if power.get("turned_off"):
            state["power"]["turned_off"] = power["turned_off"]
    elif on_battery and grid_voltage is not None:
        if power["grid_live"] and not live:
            # The station left a live grid, and now the grid has gone dead too: the power is off, and that is
            # announced as a change of the grid (see grid_change_text_due).
            power["grid_live"] = False
            power["light_off_since"] = time.time()
            power["grid_change"] = {"live": False, "since": power["light_off_since"], "voltage": round(grid_voltage),
                                    "announced": False}
        if not power["grid_live"]:
            note_grid_change(power, live, grid_voltage)
    return state["power"]


def turn_off_plugs(state, power, found):
    """On the battery, turn off the plugs that are to be off then (on_battery = "turn_off"); return the plugs left on.

    found: (plug, whether it is on) of each plug read at this check.
    The bot turns off what was on when the home went to the battery, and that once: a plug seen off since then, by
    whoever's hand, is its owner's to turn on, and is then only warned about, as any plug is. One that didn't answer
    or didn't obey is tried again at the next check.
    power["seen_off"]: the keys of the plugs seen off since the switch to the battery.
    power["turned_off"]: the keys of those the bot has turned off and not yet told the chats about.
    """
    seen_off, left_on = power.setdefault("seen_off", []), []
    for plug, is_on in found:
        if is_on and plug.on_battery == "turn_off" and plug.key not in seen_off:
            try:
                turn_off_plug(state[plug.key]["host"], plug.tapo_name)
            except Exception as exc:
                log.error("%s: can't turn it off: %s", plug.key, exc)
            else:
                log.info("%s: turned off, the home is on the battery", plug.key)
                is_on = False
                power["turned_off"] = [key for key in power.get("turned_off", []) if key != plug.key] + [plug.key]
        if not is_on:
            if plug.key not in seen_off:
                seen_off.append(plug.key)
            continue
        left_on.append(plug)
        if plug.key in power.get("turned_off", []):  # on again before the chats were told: nothing to tell
            power["turned_off"].remove(plug.key)
    return left_on


def note_grid_change(power, live, grid_voltage):
    """On the battery after the grid went dead: remember its voltage coming back or going away again.

    The station takes the grid back only a minute or two after its voltage returns, so the light is back
    before the switch. Each change waits in power["grid_change"] until it is announced. Going dead first is
    no change: the power-off message has said so, or (the station left a live grid) update_power has noted it.
    A change that undoes one not yet announced leaves the chats with what they already know.
    """
    change = power.get("grid_change")
    if live == (change["live"] if change else False):
        return
    power["grid_change"] = {"live": live, "since": time.time(), "voltage": round(grid_voltage),
                            "announced": not change["announced"] if change else False}


def grid_back_text(voltage):
    """The grid has voltage again while the home is still on the battery."""
    low, high = reconnect_voltage
    if low <= voltage <= high:
        # In the real logs the station took the grid back 1–2 checks after its voltage came
        # back, all 37 times.
        first_line = t("light_back_station_connects")
    else:
        first_line = t("light_back_station_waits")  # outside the norm it may not take the grid
    return "\n".join([first_line, t("voltage", voltage=grid_voltage_phrase(voltage))])


def grid_gone_again_text(soc):
    return "\n".join([t("light_gone_again"), t("charge", soc=soc)])


def grid_lost_text(soc, on_battery_seconds):
    """The grid has gone dead while the station, having left it live, is on the battery: the power is off."""
    lines = [t("power_off"), t("charge", soc=soc)]
    if on_battery_seconds is not None:
        lines.append(t("on_battery_for", duration=format_duration(on_battery_seconds)))
    return "\n".join(lines)


def grid_change_text_due(power, soc):
    """(text, kind) of the grid change to announce now, or (None, None); it waits for the switch to the battery
    itself."""
    change = power.get("grid_change")
    if not change or change["announced"] or not power["announced"]:
        return None, None
    if change["live"]:
        return grid_back_text(change["voltage"]), "power_back"
    if change["since"] == power.get("light_off_since"):  # the grid went dead after the station left it live
        since = power["since"]
        return grid_lost_text(soc, None if since is None else change["since"] - since), "power_off"
    return grid_gone_again_text(soc), "power_off"


def update_low_battery(power, soc):
    """On the battery, the charge running down to a level of LOW_SOC_LEVELS, each level once per outage.

    A level counts only after a reading above it in the same outage, so an outage that begins at 45% says
    nothing about 50%: the power-off message already gives the charge. Several levels passed at once give
    one message. The latest one is left in power["low"] until announced.
    """
    if not power["on_battery"]:
        return
    power["max_soc"] = max(power.get("max_soc", soc), soc)
    lowest_so_far = power.get("level_reached")
    reached = [level for level in LOW_SOC_LEVELS
               if soc <= level < power["max_soc"] and (lowest_so_far is None or level < lowest_so_far)]
    if reached:
        since = power.get("light_off_since", power["since"])  # the power is off from then, the battery longer
        power["level_reached"] = min(reached)
        power["low"] = {"soc": soc, "seconds": None if since is None else time.time() - since,
                        "grid_live": power["grid_live"], "announced": False}


def low_battery_text(low):
    lines = [t("battery_low"), t("charge", soc=low["soc"])]
    if low["seconds"] is not None:
        on_battery_for = "on_battery_for" if low["grid_live"] else "light_off_for"
        lines.append(t(on_battery_for, duration=format_duration(low["seconds"])))
    return "\n".join(lines)


def live_grid_reminder_due(power):
    """On the battery while the grid has had voltage all along, the number of the reminder now due, or None.

    After the switch is announced, a reminder is due every LIVE_GRID_REMINDER_EVERY since the switch.
    After a gap in the checks only the latest one is sent.
    """
    if not (power["on_battery"] and power["grid_live"] and power["announced"]) or power["since"] is None:
        return None
    # In whole minutes: a check runs a fraction of a second earlier or later than the one that saw the switch.
    due = round((time.time() - power["since"]) / MINUTE) * MINUTE // LIVE_GRID_REMINDER_EVERY
    return due if due > power.get("reminded", 0) else None


def still_on_battery_text(soc, voltage, seconds):
    return "\n".join([t("still_on_battery"), t("voltage", voltage=grid_voltage_phrase(voltage)), t("charge", soc=soc),
                      t("on_battery_for", duration=format_duration(seconds))])


def message_for(power, soc, plugs_on, turned_off=()):
    """Return (text, its kinds, announces_switch): the power switch first, then plugs left on while on the battery.

    The switch to the battery with plugs on, or turned off by the bot, is about both, so it comes at the higher level
    of the two; if that switch is off in config.toml, the message says only what to turn off, as the later alerts do,
    and what the bot has turned off goes in a message of its own.
    """
    if not power["announced"]:
        if power["on_battery"]:
            kind = "grid_voltage" if left_live_grid(power["voltage"]) else "power_off"
            if level_of([kind]) == "off":
                if plugs_on:
                    return alert_text(plugs_on, soc), ["plugs_on"], True
                turned_off = ()
            kinds = [kind, *(["plugs_on"] if plugs_on else []), *(["plugs_turned_off"] if turned_off else [])]
            return (power_off_text(soc, plugs_on, power["lasted_seconds"], power["voltage"], turned_off), kinds, True)
        kind = "grid_voltage" if power["grid_live"] else "power_back"
        return power_back_text(soc, power["lasted_seconds"], power["voltage"], power["grid_live"]), [kind], True
    if power["on_battery"] and plugs_on:
        return alert_text(plugs_on, soc), ["plugs_on"], False
    return None, [], False


def update_battery(state, soc):
    """Follow the latest charge of the battery; return state["battery"].

    The charge begins at the last reading of its lowest SOC, so a charge cut short by an outage starts
    again from the new low. On reaching full from any lower reading, the charge is left in battery["charged"]
    until it is announced; full already at the first reading is not a charge.
    """
    battery = state.setdefault("battery", {})
    previous = battery.get("soc")
    now = time.time()
    if previous is None:
        # The charge may have begun before the bot's first run, so its start is unknown.
        battery.update(charge_from=soc, charge_since=None)
    elif soc < previous or (soc == previous == battery["charge_from"] and battery["charge_since"] is not None):
        battery.update(charge_from=soc, charge_since=now)
    battery["soc"] = soc
    if previous is not None and previous < FULL_SOC == soc:
        since = battery["charge_since"]
        battery["charged"] = {"from": battery["charge_from"], "seconds": None if since is None else now - since}
    return battery


def charged_text(charged):
    if charged["seconds"] is None:
        return t("charged")
    return "\n".join([t("charged"), t("charged_from", soc=charged["from"], duration=format_duration(charged["seconds"]))])


# --- the day's summary, from the log: how long the light was on and off, and how many outages ---------

LOG_FILE = Path(__file__).with_name("deye_tapo_watch_bot.log")  # where the service writes the log
LOG_FORMAT = "%(asctime)s %(levelname)s %(message)s"
# A Deye reading as check_and_notify logs it: "2027-01-14 16:59:00,123 INFO deye: grid 234.5 V, grid status 0, ..."
LOGGED_READING = re.compile(
    r"(\d{4})-(\d\d)-(\d\d) (\d\d):(\d\d):(\d\d),(\d{3}) INFO deye: grid ([\d.]+) V, grid status (\d+),")


@dataclass(frozen=True)
class Reading:
    at: float
    live: bool  # the grid has voltage: the light is on
    on_battery: bool


def logged_readings(text, since=None):
    """The Deye readings in a log text, in order: all, or from an hour before `since` (seconds) on.

    The lines before that are skipped unread: on the Pi Zero reading a whole week of log takes seconds. A power
    cut can leave NUL bytes in the log. A time earlier than the reading before it is the hour repeated when the
    clocks go back (hence the hour before `since`), or else a clock still behind after a boot: that reading is
    skipped.
    """
    skip_before = "" if since is None else time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(since - HOUR))
    previous = None
    for line in text.replace("\0", "").splitlines():
        if " INFO deye: grid " not in line or line[:19] < skip_before:
            continue
        match = LOGGED_READING.match(line)
        if not match:
            continue
        *stamp, msec, voltage, status = match.groups()
        local = datetime(*map(int, stamp))
        at = local.timestamp() + int(msec) / 1000
        if previous and at < previous.at:
            at = local.replace(fold=1).timestamp() + int(msec) / 1000  # the second time round that hour
            if at < previous.at:
                continue
        previous = Reading(at, float(voltage) > LIVE_GRID_VOLTAGE, int(status) == GRID_STATUS_OFF_GRID)
        yield previous


def read_log_since(since):
    """The readings of the log, with as many rotated copies (deye_tapo_watch_bot.log.1.gz, .2.gz, …) before it as
    it takes to reach back to `since`; a copy that can't be read ends the search."""
    texts, number = [], 0
    while True:
        path = LOG_FILE if number == 0 else LOG_FILE.with_name(f"{LOG_FILE.name}.{number}.gz")
        try:
            data = path.read_bytes()
            texts.insert(0, (gzip.decompress(data) if number else data).decode(errors="replace"))
        except (OSError, EOFError, zlib.error):
            break
        first = next(logged_readings(texts[0]), None)
        if first and first.at <= since:
            break
        number += 1
    return list(logged_readings("\n".join(texts), since))


def midnight_after(day):
    after = day + timedelta(days=1)
    return datetime(after.year, after.month, after.day).timestamp()  # local time, as the Pi's clock shows it


def local_date(seconds):
    return datetime.fromtimestamp(seconds).date()


def day_totals(readings, day):
    """That day's seconds with the light on and off, of the light those on the battery after the station
    left a live grid ("unstable"), the outages and the unknown rest of the day; None if no reading covers it.

    The light is the grid voltage at the home's input. The time between two readings goes as the earlier
    one found it, if they are no more than DAY_GAP apart. On the battery with the light on, the station has
    left a live grid if it went there from the grid with the light on; the minute or two it waits after the
    light is back is plain light. An outage is a run of readings without the light, a gap inside it included,
    and counts in every day it touches.
    """
    start, end = midnight_after(day - timedelta(days=1)), midnight_after(day)
    totals = {"date": day.isoformat(), "light": 0, "dark": 0, "unstable": 0, "outages": 0}
    seen, previous, kind, outage, counted = False, None, None, 0, 0
    for reading in readings:
        known = previous is not None and reading.at - previous.at <= DAY_GAP
        overlap = min(reading.at, end) - max(previous.at, start) if known else 0
        if overlap > 0:
            seen = True
            totals["dark" if kind == "dark" else "light"] += overlap
            if kind == "unstable":
                totals["unstable"] += overlap
            if kind == "dark" and counted != outage:
                totals["outages"], counted = totals["outages"] + 1, outage
        if not reading.live:
            if kind != "dark":
                outage += 1
            kind = "dark"
            if start <= reading.at < end and counted != outage:
                totals["outages"], counted = totals["outages"] + 1, outage
        elif reading.on_battery and known and previous.live and (not previous.on_battery or kind == "unstable"):
            kind = "unstable"
        else:
            kind = "light"
        seen = seen or start <= reading.at < end
        previous = reading
    if not seen:
        return None
    totals["unknown"] = end - start - totals["light"] - totals["dark"]
    return totals


def whole_minutes(parts):
    """The parts (seconds) in whole minutes that add up to their total in whole minutes: the largest remainders
    are rounded up."""
    exact = [part / MINUTE for part in parts]
    minutes = [int(value) for value in exact]
    by_remainder = sorted(range(len(parts)), key=lambda i: exact[i] - minutes[i], reverse=True)
    for i in by_remainder[:round(sum(exact)) - sum(minutes)]:
        minutes[i] += 1
    return minutes


def day_summary_text(totals):
    title = t("day_summary", date=f"{date.fromisoformat(totals['date']):%d.%m}")
    light, dark, unknown = whole_minutes([totals["light"], totals["dark"], totals["unknown"]])
    all_day = not totals["outages"] and not unknown
    lines = [title, t("day_light_all_day") if all_day else t("day_light_on", duration=format_duration(light * MINUTE))]
    unstable = min(round(totals["unstable"] / MINUTE), light)
    if unstable:
        lines.append(t("day_unstable", duration=format_duration(unstable * MINUTE)))
    if not all_day:
        lines += [t("day_light_off", duration=format_duration(dark * MINUTE)), t("day_outages", count=totals["outages"])]
    if unknown:
        lines.append(t("day_no_data", duration=format_duration(unknown * MINUTE)))  # the bot didn't see the station then
    return "\n".join(lines)


def send_day_summaries(state, now, deye_answered):
    """At the first check after midnight, the summary of each day not yet summed up (state["day"]["next"]
    on), counted from the log; one that doesn't get through is tried again on the next run.

    With no reading of the Deye after midnight, the summary waits DAY_GAP for one: until then the reading
    before midnight may still count up to it.
    """
    summary = state.setdefault("day", {"next": local_date(now).isoformat()})
    readings = None
    while True:
        day = date.fromisoformat(summary["next"])
        end = midnight_after(day)
        if now < end or (not deye_answered and now < end + DAY_GAP):
            return
        if readings is None:
            readings = read_log_since(midnight_after(day - timedelta(days=1)) - DAY_GAP)
        totals = day_totals(readings, day)
        if totals and not sent(day_summary_text(totals), "day_summary"):
            return
        summary["next"] = (day + timedelta(days=1)).isoformat()


# --- state.json ---------------------------------------------------------------------------------

def iso_date(value):
    try:
        date.fromisoformat(value)
    except (TypeError, ValueError):
        return False
    return True


MAYBE_NUMBER = (int, float, type(None))
DEVICE_SHAPE = {"host?": str, "failing_since?": (int, float), "notified_at?": (int, float)}
# The fields of state.json the code reads, with their types; "?" marks a field that may be missing.
STATE_SHAPE = {
    "power": {
        "on_battery": bool, "since": MAYBE_NUMBER, "announced": bool, "lasted_seconds": MAYBE_NUMBER,
        "voltage": (int, type(None)), "grid_live": bool, "light_off_since?": (int, float), "max_soc?": int,
        "level_reached?": int, "reminded?": int, "seen_off?": list, "turned_off?": list,
        "low?": {"soc": int, "seconds": MAYBE_NUMBER, "grid_live": bool, "announced": bool},
        "grid_change?": {"live": bool, "since": (int, float), "voltage": int, "announced": bool},
    },
    "battery": {"soc": int, "charge_from": int, "charge_since": MAYBE_NUMBER,
                "charged?": {"from": int, "seconds": MAYBE_NUMBER}},
    "day": {"next": iso_date},  # the first day whose summary is not yet sent
    "deye": DEVICE_SHAPE,
    "config": {"problem": str},  # the broken config.toml already said in Telegram
    "notifications": {"problem": str},  # the broken [notifications] of config.toml already said in Telegram
    "grid": {"problem": str},  # the broken [grid] of config.toml already said in Telegram
    "texts": {"problem": str},  # the broken texts file already said in Telegram
}  # and a DEVICE_SHAPE section for each plug in config.toml


def fits(value, shape):
    """Whether value has the shape: a type or a tuple of types; a function that tells; a dict of the shapes
    of its fields."""
    if isinstance(shape, dict):
        return isinstance(value, dict) and all(
            fits(value[key.rstrip("?")], field) if key.rstrip("?") in value else key.endswith("?")
            for key, field in shape.items())
    if callable(shape) and not isinstance(shape, type):
        return shape(value)
    return isinstance(value, shape)


def load_state():
    """state.json without the sections that don't have the shape the code reads (an older format, a hand edit).

    Such a section starts afresh, as at the bot's first run, instead of failing every check: say, the power
    source is then taken as it is at the next check, with no switch announced.
    """
    try:
        state = json.loads(STATE_FILE.read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(state, dict):
        log.warning("state.json is not a JSON object, starting afresh")
        return {}
    plugs = load_config()[0]
    for section, shape in (STATE_SHAPE | {plug.key: DEVICE_SHAPE for plug in plugs}).items():
        if section in state and not fits(state[section], shape):
            log.warning("state.json: %s is not as expected, starting it afresh: %s", section, state[section])
            del state[section]
    return state


def save_state(state):
    """Write state.json aside, flush it to the card and swap it in, so a reboot or a power cut halfway
    through can't leave a broken or empty state.json."""
    written = STATE_FILE.with_suffix(".tmp")
    written.write_text(json.dumps(state, indent=2))
    fd = os.open(written, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    written.replace(STATE_FILE)


# The state a check could not write to state.json (say, the card went read-only): the service's next check goes
# on from it, so the messages already sent aren't sent again every minute.
unsaved_state = None


def state_saved(state):
    try:
        save_state(state)
    except Exception as exc:
        log.error("state.json: can't write it, the next check goes on from memory: %s", exc)
        return False
    return True


def main():
    global unsaved_state, texts, texts_problem
    load_dotenv(ENV_FILE)
    texts, texts_problem = load_texts()

    from_memory = unsaved_state is not None
    state = unsaved_state if from_memory else load_state()
    saved = json.dumps(state, sort_keys=True)
    try:
        check_and_notify(state)
    finally:
        # Even after a failure halfway, what was sent is kept, so the next check doesn't send it again.
        if from_memory or json.dumps(state, sort_keys=True) != saved:
            unsaved_state = None if state_saved(state) else state


def check_and_notify(state):
    global config_problem, notifications, reconnect_voltage
    plugs, notifications, reconnect_voltage, config_problem, section_problems = load_config()
    # Logged at every check; said in Telegram once per problem.
    if texts_problem is not None:
        log.warning("texts: %s", texts_problem)
    report_problem(state, "texts", texts_problem, TEXTS_BROKEN)
    if config_problem is not None:
        log.error("config.toml: %s", config_problem)
    report_problem(state, "config", config_problem, texts["config_broken"])
    for section in ("notifications", "grid"):
        problem = section_problems.get(section)
        if problem is not None:
            log.error("config.toml: %s", problem)
        report_problem(state, section, problem, texts[f"{section}_broken"])
    # All devices are checked every run, so an unreachable plug is noticed between outages too.
    deye = check(state, "deye", read_deye, search_deye, texts["deye_unreachable"], unwatched=unwatched_plugs(plugs))
    read_at = time.time()
    if deye is not None:
        grid_voltage, grid_status, soc, load_power, battery_power = deye
        # The load and the battery's power are only logged, for a chart of them, say; no message uses them.
        log.info("deye: grid %.1f V, grid status %s, SOC %s%%, load %s W, battery %s W -> %s",
                 grid_voltage, grid_status, soc, load_power, battery_power,
                 "battery" if grid_status == GRID_STATUS_OFF_GRID else "grid")

    found = []  # (plug, whether it is on) of those that answered
    for plug in plugs:
        is_on = check(
            state, plug.key,
            partial(read_plug, tapo_name=plug.tapo_name), partial(search_plug, tapo_name=plug.tapo_name),
            texts["plug_unreachable"], alias=plug.tapo_name,
        )
        if is_on is not None:
            log.info("%s: %s", plug.key, "on" if is_on else "off")
            found.append((plug, is_on))

    if deye is not None:
        power = update_power(state, grid_status == GRID_STATUS_OFF_GRID, grid_voltage)
        plugs_on = turn_off_plugs(state, power, found) if power["on_battery"] else []
        turned_off = [plug for plug in plugs if plug.key in power.get("turned_off", [])]
        # An unannounced switch, grid change, low battery, reminder or full charge is retried on the next run.
        # A switch or grid change message shows the time of the check that saw it, however late it goes out.
        grid_change_text, grid_change_kind = grid_change_text_due(power, soc)
        if grid_change_text and sent(grid_change_text, grid_change_kind, at=power["grid_change"]["since"]):
            power["grid_change"]["announced"] = True
        text, kinds, announces_switch = message_for(power, soc, plugs_on, turned_off)
        if text and sent(text, *kinds, at=power["since"] if announces_switch else None) and announces_switch:
            power["announced"] = True
            if "plugs_turned_off" in kinds:
                del power["turned_off"]
        if (turned_off and "turned_off" in power and power["announced"]
                and sent(turned_off_text(turned_off, soc), "plugs_turned_off")):
            del power["turned_off"]
        update_low_battery(power, soc)
        low = power.get("low")
        if low and not low["announced"] and sent(low_battery_text(low), "battery_low"):
            low["announced"] = True
        reminder = live_grid_reminder_due(power)
        if reminder and sent(still_on_battery_text(soc, round(grid_voltage), time.time() - power["since"]),
                             "grid_voltage_reminder"):
            power["reminded"] = reminder
        battery = update_battery(state, soc)
        if "charged" in battery and sent(charged_text(battery["charged"]), "charged"):
            del battery["charged"]

    send_day_summaries(state, read_at, deye is not None)


def wait_for_clock(stop):
    """Wait until the clock is set from the internet, but at most CLOCK_WAIT.

    The Pi has no clock battery: after a power cut it starts with the time it last saved, minutes or hours
    behind, and switch times taken from it would skew every "the light was off / on for", "charged in".
    A time sync that never comes must not silence the bot, hence the limit.
    """
    if CLOCK_SYNCED.exists():
        return
    log.info("waiting for the clock to be set from the internet")
    for _ in range(CLOCK_WAIT // CLOCK_POLL):
        if stop.wait(CLOCK_POLL):
            return
        if CLOCK_SYNCED.exists():
            log.info("the clock is set")
            return
    log.warning("the clock is still not set after %d min, checking anyway", CLOCK_WAIT // MINUTE)


def serve(stop):
    """Check at the start of every minute until `stop` is set; a check in progress is finished first."""
    wait_for_clock(stop)
    while not stop.is_set():
        try:
            main()
        except Exception:
            log.exception("check failed")
        stop.wait(MINUTE - time.time() % MINUTE)  # till the next whole minute


def run(argv):
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)
    if argv == ["--serve"]:
        stop = threading.Event()
        signal.signal(signal.SIGTERM, lambda signum, frame: stop.set())  # systemctl stop / restart
        serve(stop)
    else:
        main()


if __name__ == "__main__":
    run(sys.argv[1:])
