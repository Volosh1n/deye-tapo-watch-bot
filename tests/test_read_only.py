"""Nothing the bot does can change Deye: everything it sends it is a read. All it can change of a plug is to turn it
off, and only a plug with on_battery = "turn_off" in config.toml while the home is on the battery (when exactly:
test_turn_off.py); the rest it sends the plugs are reads.

Checked three ways:
- on the wire of the fake home network (home.py): the real pysolarmanv5 and python-kasa code runs, and the
  devices record everything that reaches them: bytes to the logger, requests and UDP packets to the plugs;
- at the bot's edge: the real Discover and devices behind wrappers that let the bot use only what reading
  needs and record what it touches;
- in the source of deye_tapo_watch_bot.py: which parts of the device libraries it mentions at all.
"""
import ast
import asyncio
import contextlib
import importlib.metadata
import json
import logging
import struct
import types
from pathlib import Path

import pytest
from kasa import Device, Discover, KasaException
from kasa.iot import IotDevice, IotPlug
from kasa.smart import SmartDevice
from kasa.smart.smartmodule import SmartModule
from kasa.transports.xortransport import XorEncryption
from pysolarmanv5 import PySolarmanV5
from umodbus.client.serial import rtu

import deye_tapo_watch_bot as b
from home import ACCOUNT, BOILER, BOILER_IP, BROADCAST, DRYER_IP, ENV, LOGGER_IP, P100_READS, OpenPort, TapoPlug
from test_deye import REFUSED

SOURCE = ast.parse(Path(b.__file__).read_text())
READ_REGISTERS = rtu.read_holding_registers(1, b.REG_GRID_VOLTAGE, b.REG_GRID_STATUS - b.REG_GRID_VOLTAGE + 1)
LOGGER = LOGGER_IP


def test_checked_for_python_kasa_0_12_0():
    # What python-kasa sends to a plug was checked for this version (pysolarmanv5: see test_deye.py).
    assert importlib.metadata.version("python-kasa") == "0.12.0"


# --- Deye on the wire ---------------------------------------------------------------------------

def test_reading_deye_sends_one_register_read_and_nothing_else(home):
    home.logger.show(223.1, 1, 100)
    assert b.read_deye(LOGGER) == (223.1, 1, 100, 0, 0)
    assert home.logger.requests() == [READ_REGISTERS]


@pytest.mark.parametrize("call, function_code", [r[1:] for r in REFUSED], ids=[r[0] for r in REFUSED])
def test_a_refused_request_never_reaches_the_logger(home, call, function_code):
    modbus = b.ReadOnlySolarman(LOGGER, int(ENV["DEYE_LOGGER_SN"]), port=b.LOGGER_PORT, mb_slave_id=1, socket_timeout=1)
    try:
        with pytest.raises(PermissionError, match=f"{function_code:#04x}"):
            call(modbus)
    finally:
        modbus.disconnect()
    # Only the read of a masked write gets through.
    assert all(request[1] == b.MODBUS_READ_HOLDING_REGISTERS for request in home.logger.requests())


def test_every_public_method_of_pysolarmanv5_is_refused_or_harmless():
    # A method that another version of the library adds shows up here.
    public = {name for name in dir(PySolarmanV5) if not name.startswith("_") and callable(getattr(PySolarmanV5, name))}
    harmless = {"read_holding_registers", "read_holding_register_formatted", "disconnect", "twos_complement"}
    assert public == harmless | {name for name, *_ in REFUSED}


def test_the_port_scan_only_opens_and_closes_connections(home):
    for i in range(1, 255):
        home.add(f"192.168.0.{i}", OpenPort())
    assert len(asyncio.run(b.hosts_with_open_port("192.168.0", b.LOGGER_PORT))) == 254
    assert len(home.connections) == 254
    assert all(c.wait_closed().closed_by_bot and c.received == b"" for c in home.connections)


# --- plugs on the wire --------------------------------------------------------------------------

def is_read(method):
    return method == "component_nego" or method.startswith("get")


def plug_requests(home):
    return {host: device.requests for host, device in home.hosts.items() if isinstance(device, TapoPlug)}


@pytest.mark.parametrize("host, tapo_name, is_on", [
    (BOILER_IP, "Water heater", True),
    (DRYER_IP, "Laundry dryer", False),
])
def test_reading_a_plug_sends_it_the_reads_the_real_plugs_got(home, caplog, host, tapo_name, is_on):
    home.hosts[host].is_on = is_on
    assert b.read_plug(host, tapo_name) is is_on
    (channel,) = home.hosts[host].channels
    assert channel.requests == P100_READS and channel.closed
    # The answers are close enough to the real ones: no python-kasa module gave up on them.
    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING] == []


def test_a_plug_with_another_name_is_only_read_too(home):
    home.boiler.alias = "Another account's lamp"
    with pytest.raises(RuntimeError, match="not 'Water heater'"):
        b.read_plug(BOILER_IP, "Water heater")
    (channel,) = home.boiler.channels
    assert channel.requests == P100_READS and channel.closed


def test_searching_for_a_plug_only_reads_the_plugs_it_finds(home):
    home.boiler.is_on = True
    home.add("192.168.0.100", TapoPlug("Another account's lamp", is_on=True))
    home.add("192.168.0.150", TapoPlug("Water heater"))
    assert b.search_plug([BOILER_IP], "Water heater") == ("192.168.0.150", False)
    assert plug_requests(home) == {BOILER_IP: [], DRYER_IP: P100_READS, "192.168.0.100": P100_READS,
                                   "192.168.0.150": P100_READS}
    assert all(c.closed for plug in home.hosts.values() if isinstance(plug, TapoPlug) for c in plug.channels)


def test_whatever_a_plug_says_it_can_do_reading_it_sends_only_reads(home):
    # After a firmware update a plug may report more components; python-kasa then asks more, but only asks.
    every = sorted({m.REQUIRED_COMPONENT for m in SmartModule.REGISTERED_MODULES.values() if m.REQUIRED_COMPONENT})
    home.boiler.components = [(component, 1) for component in every]
    with contextlib.suppress(KasaException):  # no real device has all of them; python-kasa may give up after asking
        b.read_plug(BOILER_IP, "Water heater")
    assert len(home.boiler.requests) > len(P100_READS)
    assert [method for method in home.boiler.requests if not is_read(method)] == []


WRITES = [
    ("turn_on", lambda device: device.turn_on()),
    ("turn_off", lambda device: device.turn_off()),
    ("set_alias", lambda device: device.set_alias("x")),
    ("reboot", lambda device: device.reboot()),
    ("factory_reset", lambda device: device.factory_reset()),
    ("update_credentials", lambda device: device.update_credentials("a", "b")),
    ("led", lambda device: device.modules["Led"].set_led(False)),
    ("auto_off", lambda device: device.modules["AutoOff"].set_enabled(True)),
    ("firmware_auto_update", lambda device: device.modules["Firmware"].set_auto_update_enabled(True)),
]


@pytest.mark.parametrize("write", [w[1] for w in WRITES], ids=[w[0] for w in WRITES])
def test_the_recorder_tells_a_change_from_a_read(home, write):
    # So the checks above can't pass just because the recorder or is_read miss a change.
    async def read_then_change():
        device = await Discover.discover_single(BOILER_IP, credentials=ACCOUNT)
        await device.update()
        with contextlib.suppress(KasaException):
            await write(device)
        await device.disconnect()

    asyncio.run(read_then_change())
    assert home.boiler.requests[:len(P100_READS)] == P100_READS
    changes = home.boiler.requests[len(P100_READS):]
    assert changes and not any(is_read(method) for method in changes)


def test_turning_a_plug_off_sends_it_that_one_command_between_reads(home):
    home.boiler.is_on = home.dryer.is_on = True
    b.turn_off_plug(BOILER_IP, "Water heater")
    (channel,) = home.boiler.channels
    before, after = channel.requests[:len(P100_READS)], channel.requests[len(P100_READS):]
    assert before == P100_READS and after[0] == "set_device_info" and "get_device_info" in after[1:]
    assert all(is_read(method) for method in after[1:]) and channel.closed
    assert home.boiler.changes == [{"device_on": False}] and home.boiler.is_on is False
    assert home.dryer.requests == [] and home.dryer.is_on is True


def test_a_plug_with_another_name_is_never_turned_off(home):
    home.boiler.alias, home.boiler.is_on = "Another account's lamp", True
    with pytest.raises(RuntimeError, match="not 'Water heater'"):
        b.turn_off_plug(BOILER_IP, "Water heater")
    (channel,) = home.boiler.channels
    assert channel.requests == P100_READS and channel.closed and home.boiler.is_on is True


def what_discovery_asks(datagram, port):
    if port == Discover.DISCOVERY_PORT:  # older Kasa devices: XOR-scrambled JSON
        return json.loads(XorEncryption.decrypt(datagram))
    _, msg_type, op_code, size = struct.unpack(">BBHH", datagram[:6])
    return {"msg_type": msg_type, "op_code": op_code, "payload": json.loads(datagram[16:16 + size])}


@pytest.mark.parametrize("find, target", [
    (lambda: b.read_plug(BOILER_IP, "Water heater"), BOILER_IP),
    (lambda: b.search_plug([], "Water heater"), BROADCAST),
], ids=["by IP", "by broadcast"])
def test_finding_a_plug_sends_only_discovery_questions(home, find, target):
    del home.hosts[BOILER_IP], home.hosts[DRYER_IP]  # nobody answers, so discovery asks all it can
    with pytest.raises((TimeoutError, RuntimeError)):
        find()
    assert {address for _, address in home.datagrams} == {(target, 9999), (target, 20002), (target, 20004)}
    for datagram, (_, port) in home.datagrams:
        asked = what_discovery_asks(datagram, port)
        if port == Discover.DISCOVERY_PORT:
            assert asked == {"system": {"get_sysinfo": {}}}
        else:  # a probe carrying only the key the plug encrypts its answer with
            assert (asked["msg_type"], asked["op_code"]) == (0, 1)
            assert list(asked["payload"]) == ["params"] and list(asked["payload"]["params"]) == ["rsa_key"]


def test_whole_runs_of_the_bot_send_every_device_only_reads(home, clock):
    home.logger.show(4.8, 0, 80)  # on the battery
    home.boiler.is_on = True
    b.main()  # the first start: every device found by a search
    clock.advance(60)
    b.main()  # at the IPs found
    assert [text.split("\n", 1)[1] for text in home.telegram.delivered("111")] == [b.alert_text([BOILER], 80)] * 2
    assert home.logger.requests() == [READ_REGISTERS] * 2
    channels = [channel for plug in (home.boiler, home.dryer) for channel in plug.channels]
    # A plug the search found but didn't need is not even read.
    assert all(channel.requests in ([], P100_READS) for channel in channels)
    assert [channel.requests for channel in (home.boiler.channels[-1], home.dryer.channels[-1])] == [P100_READS] * 2
    assert all(channel.closed for channel in channels)


# --- plugs at the bot's edge --------------------------------------------------------------------

READING_A_DEVICE = {"update", "alias", "is_on", "disconnect"}
READING_A_PLUG = {"discover_single", "discover"} | READING_A_DEVICE


class ReadOnly:
    """Lets the bot use only the allowed attributes of the object behind it; every attribute it touches
    is recorded, others are refused."""

    def __init__(self, touched, behind, allowed):
        object.__setattr__(self, "_read_only", (touched, behind, allowed))

    def __getattribute__(self, name):
        if name.startswith("__"):
            return object.__getattribute__(self, name)
        touched, behind, allowed = object.__getattribute__(self, "_read_only")
        touched.append(name)
        if name not in allowed:
            raise AssertionError(f"the bot touched {name!r}")
        return getattr(behind, name)

    def __setattr__(self, name, value):
        object.__getattribute__(self, "_read_only")[0].append(name)
        raise AssertionError(f"the bot set {name!r}")


@pytest.fixture
def touched(monkeypatch, home):
    """The real Discover, and the real devices it finds, behind ReadOnly; returns what the bot touched."""
    touched = []

    async def discover_single(host, **kwargs):
        return ReadOnly(touched, await Discover.discover_single(host, **kwargs), READING_A_DEVICE)

    async def discover(**kwargs):
        found = await Discover.discover(**kwargs)
        return {host: ReadOnly(touched, device, READING_A_DEVICE) for host, device in found.items()}

    finding = types.SimpleNamespace(discover_single=discover_single, discover=discover)
    monkeypatch.setattr(b, "Discover", ReadOnly(touched, finding, {"discover_single", "discover"}))
    return touched


def test_reading_and_searching_touch_only_reads(home, touched):
    home.boiler.is_on = True
    home.dryer.alias = "Lamp"
    home.add("192.168.0.100", TapoPlug("Lamp", is_on=True))
    home.add("192.168.0.150", TapoPlug("Laundry dryer"))
    assert b.read_plug(BOILER_IP, "Water heater") is True
    with pytest.raises(RuntimeError):
        b.read_plug(DRYER_IP, "Laundry dryer")
    assert b.search_plug([DRYER_IP], "Laundry dryer") == ("192.168.0.150", False)
    assert set(touched) == READING_A_PLUG


def test_whole_runs_of_the_bot_touch_the_plugs_only_to_read(home, touched, clock):
    # Errors inside a run are caught by the bot, so a refused attribute shows up only in `touched`.
    home.boiler.is_on = True
    b.main()
    home.logger.show(4.8, 0, 80)  # on the battery
    clock.advance(60)
    b.main()
    home.add("192.168.0.150", home.hosts.pop(BOILER_IP))  # the boiler plug moved
    clock.advance(60)
    b.main()
    delivered = home.telegram.delivered("111")
    assert len(delivered) == 2 and delivered[-1].endswith(b.alert_text([BOILER], 80))
    assert b.load_state()["boiler"]["host"] == "192.168.0.150"
    assert set(touched) == READING_A_PLUG


# --- the source of deye_tapo_watch_bot.py --------------------------------------------------------------

IMPORTED_MODULES = {alias.asname or alias.name.split(".")[0]
                    for node in ast.walk(SOURCE) if isinstance(node, ast.Import) for alias in node.names}


def attributes_used():
    """Attribute names the bot's code mentions, apart from those of imported modules such as time.time."""
    return {node.attr for node in ast.walk(SOURCE) if isinstance(node, ast.Attribute)
            and not (isinstance(node.value, ast.Name) and node.value.id in IMPORTED_MODULES)}


def test_the_bot_imports_only_these_parts_of_the_device_libraries():
    imported = set()
    for node in ast.walk(SOURCE):
        if isinstance(node, ast.ImportFrom):
            imported |= {(node.module, alias.name) for alias in node.names}
        elif isinstance(node, ast.Import):
            imported |= {(alias.name, None) for alias in node.names}
    assert {item for item in imported if item[0].split(".")[0] in ("kasa", "pysolarmanv5", "umodbus")} == {
        ("kasa", "Credentials"), ("kasa", "Discover"), ("pysolarmanv5", "PySolarmanV5")}


def test_the_bot_never_creates_an_unguarded_deye_client():
    mentions = [node for node in ast.walk(SOURCE) if isinstance(node, ast.Name) and node.id == "PySolarmanV5"]
    guard = next(node for node in ast.walk(SOURCE) if isinstance(node, ast.ClassDef) and node.name == "ReadOnlySolarman")
    assert mentions == guard.bases  # the library class is mentioned only as the base of the guard


def test_of_what_pysolarmanv5_offers_the_bot_uses_only_reading_and_disconnecting():
    library = {name for name in dir(PySolarmanV5) if not name.startswith("__")}
    # _send_receive_modbus_frame: the guard handing a checked request on to the library
    assert attributes_used() & library == {"read_holding_registers", "disconnect", "_send_receive_modbus_frame"}


def test_of_what_python_kasa_offers_the_bot_uses_only_finding_reading_turning_off_and_disconnecting():
    library = {name for cls in (Discover, Device, SmartDevice, IotDevice, IotPlug) for name in dir(cls)
               if not name.startswith("__")}
    assert attributes_used() & library == READING_A_PLUG | {"turn_off"}


def test_the_bot_turns_a_plug_off_in_one_place_and_only_through_turn_off_plugs():
    functions = [node for node in ast.walk(SOURCE) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
    commands = [f.name for f in functions for n in ast.walk(f) if isinstance(n, ast.Attribute) and n.attr == "turn_off"]
    callers = {called: [f.name for f in functions for n in ast.walk(f) if isinstance(n, ast.Name) and n.id == called]
               for called in ("_turn_off_plug", "turn_off_plug", "turn_off_plugs")}
    assert commands == ["_turn_off_plug"]
    assert callers == {"_turn_off_plug": ["turn_off_plug"], "turn_off_plug": ["turn_off_plugs"],
                       "turn_off_plugs": ["check_and_notify"]}


def test_the_bot_never_looks_code_up_by_name():
    # The checks above could be dodged with getattr(device, "turn_" + "off"); the bot uses none of these.
    names = {node.id for node in ast.walk(SOURCE) if isinstance(node, ast.Name)}
    assert names & {"getattr", "setattr", "delattr", "vars", "globals", "eval", "exec", "compile", "__import__",
                    "importlib"} == set()
