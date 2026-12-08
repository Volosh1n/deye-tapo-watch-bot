"""Tapo plugs on the fake home network: reading a plug by IP with the name check, and searching for it by name."""
import logging

import pytest
from kasa import AuthenticationError, Credentials

import deye_tapo_watch_bot as b
from home import ACCOUNT, BOILER_IP, BROADCAST, DRYER_IP, ENV, P100_READS, TapoPlug

OTHER_ACCOUNT = Credentials("other@example.com", "another password")


def channels(home):
    return [channel for device in home.hosts.values() if isinstance(device, TapoPlug) for channel in device.channels]


# --- reading a plug by IP -----------------------------------------------------------------------

@pytest.mark.parametrize("is_on", [True, False])
def test_read_plug_returns_its_state(home, is_on):
    home.boiler.is_on = is_on
    assert b.read_plug(BOILER_IP, "Water heater") is is_on
    (channel,) = home.boiler.channels
    assert channel.requests == P100_READS and channel.closed  # one update, then disconnected
    assert home.discoveries == [BOILER_IP]


def test_read_plug_logs_in_with_the_account_from_env(home):
    b.read_plug(BOILER_IP, "Water heater")
    (channel,) = home.boiler.channels
    assert channel.credentials == ACCOUNT == Credentials("user@example.com", "secret")


def test_read_plug_uses_the_name_of_the_plug_it_is_asked_about(home):
    home.dryer.is_on = True
    assert b.read_plug(DRYER_IP, "Laundry dryer") is True
    with pytest.raises(RuntimeError, match="not 'Water heater'"):
        b.read_plug(DRYER_IP, "Water heater")


@pytest.mark.parametrize("alias", [
    "Wаter heаter",  # Cyrillic а: looks the same, is a different name
    "Water heater 2",
    "water heater",
    "Laundry dryer",
])
def test_read_plug_rejects_a_plug_with_another_name(home, alias):
    home.boiler.alias, home.boiler.is_on = alias, True
    with pytest.raises(RuntimeError, match="not 'Water heater'"):
        b.read_plug(BOILER_IP, "Water heater")
    (channel,) = home.boiler.channels
    assert channel.closed


def test_read_plug_fails_when_nothing_answers(home):
    del home.hosts[BOILER_IP]
    with pytest.raises(TimeoutError, match=f"Timed out getting discovery response for {BOILER_IP}"):
        b.read_plug(BOILER_IP, "Water heater")


def test_read_plug_of_another_account_fails_and_disconnects(home):
    home.boiler.account = OTHER_ACCOUNT
    with pytest.raises(AuthenticationError):
        b.read_plug(BOILER_IP, "Water heater")
    (channel,) = home.boiler.channels
    assert channel.requests == [] and channel.closed


@pytest.mark.parametrize("missing", ["TAPO_USERNAME", "TAPO_PASSWORD"])
def test_read_plug_needs_its_settings(home, monkeypatch, missing):
    monkeypatch.delenv(missing)
    with pytest.raises(RuntimeError, match=f"{missing} is not set"):
        b.read_plug(BOILER_IP, "Water heater")
    assert home.datagrams == []


# --- searching for a plug by name ---------------------------------------------------------------

def test_search_finds_the_plug_by_name_and_disconnects_every_device(home):
    boiler = home.hosts.pop(BOILER_IP)
    home.add("192.168.0.100", TapoPlug("Another account's lamp"))
    home.add("192.168.0.150", boiler)
    boiler.is_on = True
    assert b.search_plug([], "Water heater") == ("192.168.0.150", True)
    assert home.discoveries == [BROADCAST]
    assert len(channels(home)) == 3 and all(c.closed and c.credentials == ACCOUNT for c in channels(home))


def test_search_does_not_log_in_to_hosts_already_tried(home):
    home.boiler.is_on = True
    home.add("192.168.0.150", TapoPlug("Water heater"))
    assert b.search_plug([BOILER_IP], "Water heater") == ("192.168.0.150", False)
    assert home.boiler.requests == []


def test_search_skips_plugs_of_another_account(home, caplog):
    dryer = home.hosts.pop(DRYER_IP)
    home.add("192.168.0.100", TapoPlug("?", account=OTHER_ACCOUNT))
    home.add(DRYER_IP, dryer)  # answers after the plug of the other account
    dryer.is_on = True
    with caplog.at_level(logging.WARNING):
        assert b.search_plug([], "Laundry dryer") == (DRYER_IP, True)
    assert "plug search: can't read 192.168.0.100" in caplog.text


def test_search_fails_when_no_plug_has_the_name(home):
    home.boiler.alias = "Wаter heаter"
    with pytest.raises(RuntimeError, match="no plug named 'Water heater'"):
        b.search_plug([], "Water heater")
    assert channels(home) and all(c.closed for c in channels(home))


def test_search_fails_when_the_broadcast_finds_nothing(home):
    del home.hosts[BOILER_IP], home.hosts[DRYER_IP]
    with pytest.raises(RuntimeError, match="no plug named 'Laundry dryer'"):
        b.search_plug([], "Laundry dryer")
    assert home.discoveries == [BROADCAST]
