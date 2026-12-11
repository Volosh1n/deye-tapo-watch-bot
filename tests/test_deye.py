"""Deye: the read-only guard, reading the registers and finding the logger on the fake home network."""
import asyncio
import importlib.metadata
import logging
import time

import pytest
from umodbus.client.serial import rtu
from umodbus.exceptions import IllegalDataAddressError

import deye_tapo_watch_bot as b
from home import ENV, LOGGER_IP, DeyeLogger, OpenPort, Silent, TapoPlug

LOGGER = LOGGER_IP


@pytest.fixture
def modbus(home):
    """A ReadOnlySolarman connected to the logger, which has 7 in every register."""
    home.logger.registers = dict.fromkeys(range(1000), 7)
    modbus = b.ReadOnlySolarman(LOGGER, int(ENV["DEYE_LOGGER_SN"]), port=b.LOGGER_PORT, mb_slave_id=1, socket_timeout=1)
    yield modbus
    modbus.disconnect()


def sent_to_logger(home, modbus):
    modbus.disconnect()
    return home.logger.requests()


# --- read-only guard ----------------------------------------------------------------------------

def test_guard_is_written_for_pysolarmanv5_3_0_6():
    # ReadOnlySolarman overrides a private method: re-check the guard before changing this version.
    assert importlib.metadata.version("pysolarmanv5") == "3.0.6"


REFUSED = [
    ("write_holding_register", lambda m: m.write_holding_register(150, 1), 0x06),
    ("write_multiple_holding_registers", lambda m: m.write_multiple_holding_registers(150, [1, 2]), 0x10),
    ("write_single_coil", lambda m: m.write_single_coil(0, 1), 0x05),
    ("write_multiple_coils", lambda m: m.write_multiple_coils(0, [1, 0]), 0x0F),
    ("masked_write_holding_register", lambda m: m.masked_write_holding_register(150, or_mask=1), 0x06),
    ("read_input_registers", lambda m: m.read_input_registers(150, 1), 0x04),
    ("read_input_register_formatted", lambda m: m.read_input_register_formatted(150, 1), 0x04),
    ("read_coils", lambda m: m.read_coils(0, 1), 0x01),
    ("read_discrete_inputs", lambda m: m.read_discrete_inputs(0, 1), 0x02),
    ("send_raw_modbus_frame", lambda m: m.send_raw_modbus_frame(rtu.write_single_register(1, 150, 1)), 0x06),
    ("send_raw_modbus_frame_parsed",
     lambda m: m.send_raw_modbus_frame_parsed(rtu.write_multiple_registers(1, 150, [1])), 0x10),
]


@pytest.mark.parametrize("call, function_code", [r[1:] for r in REFUSED], ids=[r[0] for r in REFUSED])
def test_every_request_but_read_holding_registers_is_refused_before_it_is_sent(home, modbus, call, function_code):
    with pytest.raises(PermissionError, match=f"Modbus function {function_code:#04x} refused"):
        call(modbus)
    assert all(request[1] == b.MODBUS_READ_HOLDING_REGISTERS for request in sent_to_logger(home, modbus))


def test_masked_write_is_stopped_after_its_read(home, modbus):
    with pytest.raises(PermissionError):
        modbus.masked_write_holding_register(150, or_mask=1)
    assert sent_to_logger(home, modbus) == [rtu.read_holding_registers(1, 150, 1)]


def test_masked_write_without_masks_is_only_a_read(home, modbus):
    assert modbus.masked_write_holding_register(150) == 7
    assert sent_to_logger(home, modbus) == [rtu.read_holding_registers(1, 150, 1)]


def test_read_holding_registers_passes_the_guard(home, modbus):
    assert modbus.read_holding_registers(150, 45) == [7] * 45
    assert sent_to_logger(home, modbus) == [rtu.read_holding_registers(1, 150, 45)]


def test_read_holding_register_formatted_passes_the_guard(home, modbus):
    assert modbus.read_holding_register_formatted(184, 1) == 7
    assert sent_to_logger(home, modbus) == [rtu.read_holding_registers(1, 184, 1)]


# --- reading the registers ----------------------------------------------------------------------

def test_read_deye_takes_voltage_status_soc_load_and_battery_power_from_one_read(home):
    home.logger.registers = {address: 1000 + address for address in range(150, 195)}
    home.logger.registers.update({150: 2153, 178: 1882, 184: 87, 190: 65492, 194: 1})

    assert b.read_deye(LOGGER) == (215.3, 1, 87, 1882, -44)

    # one read of 45 registers from 150, from Modbus slave 1, through the logger with our serial at its port
    assert home.logger.requests() == [rtu.read_holding_registers(1, 150, 45)]
    (connection,) = home.logger.connections
    assert (connection.host, connection.port, connection.closed_by_bot) == (LOGGER, 8899, True)


def test_read_deye_disconnects_when_the_read_fails(home):
    home.logger.modbus_error = 0x02  # illegal data address
    with pytest.raises(IllegalDataAddressError):
        b.read_deye(LOGGER)
    (connection,) = home.logger.connections
    assert connection.wait_closed().closed_by_bot


def test_read_deye_fails_when_nothing_answers_at_the_ip(home):
    del home.hosts[LOGGER]
    with pytest.raises(Exception, match="No socket available"):
        b.read_deye(LOGGER)


def test_read_deye_needs_the_logger_serial(home, monkeypatch):
    monkeypatch.delenv("DEYE_LOGGER_SN")
    with pytest.raises(RuntimeError, match="DEYE_LOGGER_SN is not set"):
        b.read_deye(LOGGER)
    assert home.attempts == []


@pytest.mark.parametrize("register, watts", [
    (0, 0), (700, 700), (0x7FFF, 32767),  # the battery gives power: it discharges
    (0x8000, -32768), (65492, -44), (0xFFFF, -1),  # it takes power: it charges
])
def test_battery_power_is_a_signed_register(home, register, watts):
    home.logger.registers = {190: register}
    assert b.read_deye(LOGGER)[4] == watts


def test_registers_and_grid_status_meaning():
    assert (b.REG_GRID_VOLTAGE, b.REG_LOAD_POWER, b.REG_BATTERY_SOC, b.REG_BATTERY_POWER, b.REG_GRID_STATUS) == (
        150, 178, 184, 190, 194)
    assert b.GRID_STATUS_OFF_GRID == 0


# --- port scan ----------------------------------------------------------------------------------

def scanned(home, subnet):
    return sorted(host for host, port in home.loop_attempts if port == 8899 and host.startswith(subnet + "."))


def test_port_scan_returns_open_hosts_in_address_order(home):
    home.add("10.0.0.200", OpenPort())
    home.add("10.0.0.7", OpenPort())
    home.add("10.0.0.13", TapoPlug("Lamp"))  # there, with the port closed
    assert asyncio.run(b.hosts_with_open_port("10.0.0", 8899)) == ["10.0.0.7", "10.0.0.200"]
    assert scanned(home, "10.0.0") == sorted(f"10.0.0.{i}" for i in range(1, 255))
    for connection in home.connections:  # opened and closed, nothing sent
        assert connection.wait_closed().closed_by_bot and connection.received == b""


def test_port_scan_gives_up_on_a_silent_host_after_a_second(home):
    home.add("10.0.0.5", Silent())
    started = time.monotonic()
    assert asyncio.run(b.hosts_with_open_port("10.0.0", 8899)) == []
    assert time.monotonic() - started < 5


def test_port_scan_keeps_at_most_64_connections_open(home):
    home.connect_delay = 0.01
    asyncio.run(b.hosts_with_open_port("10.0.0", 8899))
    assert home.most_connecting == 64


# --- finding the logger -------------------------------------------------------------------------

def asked_for_registers(home):
    return [c.host for c in home.connections_to(8899) if c.received]


def test_search_finds_the_logger_that_answers(home):
    del home.hosts[LOGGER]
    home.add("192.168.0.20", OpenPort())
    home.add("192.168.0.150", DeyeLogger(voltage=215.0, grid_status=1, soc=90))
    assert b.search_deye(tried=[]) == ("192.168.0.150", (215.0, 1, 90, 0, 0))
    assert set(scanned(home, "192.168.0")) == {f"192.168.0.{i}" for i in range(1, 255)}
    assert asked_for_registers(home) == ["192.168.0.20", "192.168.0.150"]


def test_search_skips_hosts_already_tried(home):
    home.add("192.168.0.150", DeyeLogger(voltage=215.0, grid_status=1, soc=90))
    assert b.search_deye(tried=[LOGGER]) == ("192.168.0.150", (215.0, 1, 90, 0, 0))
    assert asked_for_registers(home) == ["192.168.0.150"]


def test_search_logs_hosts_with_the_port_open_that_do_not_answer(home, caplog):
    del home.hosts[LOGGER]
    home.add("192.168.0.20", OpenPort())
    with caplog.at_level(logging.WARNING), pytest.raises(RuntimeError, match=r"logger not found in 192\.168\.0\.0/24"):
        b.search_deye(tried=[])
    assert "192.168.0.20 has port 8899 open but did not answer" in caplog.text


def test_search_fails_when_no_host_has_the_port_open(home):
    del home.hosts[LOGGER]
    with pytest.raises(RuntimeError, match="logger not found"):
        b.search_deye(tried=[])
    assert home.connections == []


def test_search_scans_the_subnet_of_the_pis_own_address(home):
    home.own_ip = "10.1.2.3"
    with pytest.raises(RuntimeError, match=r"logger not found in 10\.1\.2\.0/24"):
        b.search_deye(tried=[])
    assert scanned(home, "10.1.2") == sorted(f"10.1.2.{i}" for i in range(1, 255))
    assert scanned(home, "192.168.0") == []
    # The Pi's address comes from a UDP socket "connected" outside the network: nothing is sent.
    assert home.route_probes == [b.ROUTE_PROBE] and home.datagrams == []


def test_search_without_a_network_fails_without_a_scan(home):
    home.own_ip = None
    with pytest.raises(OSError, match="Network is unreachable"):
        b.search_deye(tried=[])
    assert home.loop_attempts == []
