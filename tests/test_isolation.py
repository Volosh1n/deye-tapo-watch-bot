"""The tests can't reach the outside world: what the watch in conftest stops, tried for real.

Each test does something a test must never do and checks that the watch stopped it before it happened. Without
the fake home network the bot's own reading and sending are stopped the same way.
"""
import asyncio
import os
import socket
import subprocess
import urllib.request
from pathlib import Path

import pytest

import deye_tapo_watch_bot as b
from conftest import ROOT, OutsideWorld


def stopped(outside_world):
    """What the watch stopped; the test then goes on as if nothing had been tried."""
    attempts = list(outside_world.attempts)
    outside_world.attempts.clear()
    return attempts


def test_a_tcp_connection(outside_world):
    with socket.socket() as sock, pytest.raises(OutsideWorld):
        sock.connect(("192.0.2.1", 80))  # an address reserved for documentation
    assert [attempt.split()[0] for attempt in stopped(outside_world)] == ["socket.connect"]


def test_a_udp_packet(outside_world):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock, pytest.raises(OutsideWorld):
        sock.sendto(b"hello", ("192.0.2.1", 9999))
    assert [attempt.split()[0] for attempt in stopped(outside_world)] == ["socket.sendto"]


def test_the_pis_own_address_is_a_udp_connect_that_sends_nothing(outside_world):
    # How the bot learns which network to search the logger in, for real: a connect, no packet.
    with pytest.raises(OutsideWorld):
        asyncio.run(b.own_address())
    assert [attempt.split()[0] for attempt in stopped(outside_world)] == ["socket.connect"]


def test_a_dns_lookup(outside_world):
    with pytest.raises(OutsideWorld):
        socket.getaddrinfo("example.com", 443)
    assert [attempt.split()[0] for attempt in stopped(outside_world)] == ["socket.getaddrinfo"]


def test_listening_on_a_port(outside_world):
    with socket.socket() as sock, pytest.raises(OutsideWorld):
        sock.bind(("127.0.0.1", 0))
    assert [attempt.split()[0] for attempt in stopped(outside_world)] == ["socket.bind"]


def test_an_https_request(outside_world):
    with pytest.raises(OSError):  # urllib wraps what the watch raised
        urllib.request.urlopen("https://api.telegram.org", timeout=1)
    assert [attempt.split()[0] for attempt in stopped(outside_world)] == ["socket.getaddrinfo"]


@pytest.mark.parametrize("run", [
    lambda: subprocess.run(["true"]),
    lambda: os.system("true"),
], ids=["subprocess", "os.system"])
def test_another_program(outside_world, run):
    with pytest.raises(OutsideWorld):
        run()
    assert len(stopped(outside_world)) == 1


@pytest.mark.parametrize("name", [".env", "state.json", "deye_tapo_watch_bot.log"])
def test_reading_the_real_files_of_the_bot(outside_world, name):
    with pytest.raises(OutsideWorld):
        (ROOT / name).read_text()
    assert stopped(outside_world) == [f"reading {ROOT / name}"]


def test_reading_the_home_folder(outside_world):
    with pytest.raises(OutsideWorld):
        (Path.home() / ".ssh" / "known_hosts").read_text()
    assert len(stopped(outside_world)) == 1


@pytest.mark.parametrize("path", [ROOT / "written_by_a_test", Path.home() / "written_by_a_test"],
                         ids=["the project", "the home folder"])
def test_writing_outside_the_temporary_folder(outside_world, path):
    with pytest.raises(OutsideWorld):
        path.write_text("x")
    assert not path.exists()
    assert stopped(outside_world) == [f"writing {path.resolve()}"]


def test_the_temporary_folder_and_the_test_settings_are_the_tests_own(outside_world, tmp_path):
    (tmp_path / "note").write_text("x")
    assert 'TELEGRAM_BOT_TOKEN="123:test-token"' in b.ENV_FILE.read_text()
    assert outside_world.attempts == []


# --- the bot without the fake home network --------------------------------------------------------

def test_reading_deye(outside_world):
    with pytest.raises(Exception, match="No socket available"):  # pysolarmanv5 swallows the cause
        b.read_deye("192.168.0.103")
    assert [attempt.split()[0] for attempt in stopped(outside_world)] == ["socket.getaddrinfo"]


def test_reading_a_plug(outside_world):
    with pytest.raises(OSError):
        b.read_plug("192.168.0.101", "Water heater")
    assert stopped(outside_world)


def test_sending_to_telegram(outside_world):
    with pytest.raises(RuntimeError, match="reached no chat"):
        b.send_telegram("text")
    assert [attempt.split()[0] for attempt in stopped(outside_world)] == ["socket.getaddrinfo"] * 2


def test_a_whole_run_reaches_nothing_and_says_nothing(outside_world, clock):
    b.main()
    assert stopped(outside_world)
    assert b.load_state()["deye"]["failing_since"] == clock.now


def test_with_the_fake_home_network_nothing_is_stopped(outside_world, home, clock):
    b.main()
    clock.advance(60)
    home.logger.show(4.8, 0, 90)
    b.main()
    assert len(home.telegram.requests) == 2  # the power-off message, to both chats
    assert outside_world.attempts == []
