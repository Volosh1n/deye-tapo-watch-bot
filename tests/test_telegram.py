"""Sending to every recipient in TELEGRAM_CHAT_IDS, through urllib to the Bot API on the fake home network."""
import logging
import os
import time

import pytest

import deye_tapo_watch_bot as b
from home import TELEGRAM


@pytest.fixture
def telegram(home):
    """.requests: every sendMessage that reached the Bot API; chats in .failing get "chat not found"."""
    return home.telegram


@pytest.fixture
def kyiv(clock):
    """Local time as on the Pi (Europe/Kyiv), on the test clock: it starts at 15.01.2027 10:00."""
    old = os.environ.get("TZ")
    os.environ["TZ"] = "Europe/Kyiv"
    time.tzset()
    yield clock
    if old is None:
        del os.environ["TZ"]
    else:
        os.environ["TZ"] = old
    time.tzset()


def test_message_goes_to_every_chat_with_the_time_on_the_first_line(home, telegram, kyiv):
    b.send_telegram("⚠️ The laundry dryer is running while the home runs on the battery — turn off the dryer!\nCharge: 83%")
    assert [r.chat_id for r in telegram.requests] == ["111", "222"]
    assert all(r.url == "https://api.telegram.org/bot123:test-token/sendMessage" for r in telegram.requests)
    assert all(r.text == "10:00\n⚠️ The laundry dryer is running while the home runs on the battery — turn off the dryer!\nCharge: 83%"
               for r in telegram.requests)
    assert all(r.timeout == 15 for r in telegram.requests)
    assert not any(r.silent for r in telegram.requests)
    assert home.tls_server_names == ["api.telegram.org"] * 2  # over HTTPS


def test_a_silent_message_comes_to_every_chat_without_a_sound(telegram, kyiv):
    b.send_telegram("text", silent=True)
    assert [(r.chat_id, r.text, r.silent) for r in telegram.requests] == [("111", "10:00\ntext", True),
                                                                          ("222", "10:00\ntext", True)]


def test_fails_when_telegram_cannot_be_reached(home, caplog):
    del home.hosts[TELEGRAM]
    with caplog.at_level(logging.ERROR), pytest.raises(RuntimeError, match="reached no chat"):
        b.send_telegram("text")
    assert caplog.text.count("telegram: chat") == 2


@pytest.mark.parametrize("now, shown", [
    (1_800_000_000, "10:00"),                          # winter, UTC+2
    (1_800_000_000 + 5 * 3600 + 7 * 60 + 59, "15:07"),  # minutes, not rounded up
    (1_814_000_000, "11:53"),                          # summer, UTC+3
], ids=["winter", "seconds dropped", "summer"])
def test_the_time_is_the_local_time_of_sending(telegram, kyiv, now, shown):
    kyiv.now = now
    b.send_telegram("text")
    assert [r.text for r in telegram.requests] == [f"{shown}\ntext"] * 2


def test_the_first_line_can_show_another_time(telegram, kyiv):
    b.send_telegram("text", at=kyiv.now - 7 * 60)
    assert [r.text for r in telegram.requests] == ["09:53\ntext"] * 2


def test_multiline_text_gets_the_time_only_on_its_own_first_line(telegram, kyiv):
    b.send_telegram("🔌 Power is off, the home runs on the battery\nCharge: 97%")
    assert telegram.requests[0].text == "10:00\n🔌 Power is off, the home runs on the battery\nCharge: 97%"


def test_a_sent_message_is_logged_on_one_line_with_its_lines_apart(telegram, caplog):
    with caplog.at_level(logging.INFO):
        assert b.sent("🔌 Power is off, the home runs on the battery\nCharge: 97%\nPower was on for 2 h")
    assert "sent: 🔌 Power is off, the home runs on the battery | Charge: 97% | Power was on for 2 h\n" in caplog.text


def test_chat_list_tolerates_spaces_and_empty_items(telegram, monkeypatch):
    monkeypatch.setenv("TELEGRAM_CHAT_IDS", " 111 , ,222,")
    b.send_telegram("text")
    assert [r.chat_id for r in telegram.requests] == ["111", "222"]


def test_single_recipient(telegram, monkeypatch):
    monkeypatch.setenv("TELEGRAM_CHAT_IDS", "111")
    b.send_telegram("text")
    assert [r.chat_id for r in telegram.requests] == ["111"]


def test_one_failed_chat_does_not_stop_the_others(telegram, caplog):
    telegram.failing = {"111"}
    with caplog.at_level(logging.ERROR):
        b.send_telegram("text")
    assert [r.chat_id for r in telegram.requests] == ["111", "222"]
    assert "telegram: chat 111: HTTP Error 400: Bad Request" in caplog.text


def test_fails_when_no_chat_got_the_message(telegram):
    telegram.failing = {"111", "222"}
    with pytest.raises(RuntimeError, match="reached no chat"):
        b.send_telegram("text")


@pytest.mark.parametrize("chat_ids", ["", " , "])
def test_fails_without_recipients(telegram, monkeypatch, chat_ids):
    monkeypatch.setenv("TELEGRAM_CHAT_IDS", chat_ids)
    with pytest.raises(RuntimeError):
        b.send_telegram("text")
    assert telegram.requests == []


def test_needs_the_bot_token(telegram, monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN")
    with pytest.raises(RuntimeError, match="TELEGRAM_BOT_TOKEN is not set"):
        b.send_telegram("text")
    assert telegram.requests == []


def test_require_env(monkeypatch):
    monkeypatch.setenv("SOME_SETTING", "value")
    assert b.require_env("SOME_SETTING") == "value"
    monkeypatch.setenv("SOME_SETTING", "")
    with pytest.raises(RuntimeError, match="SOME_SETTING is not set in .env"):
        b.require_env("SOME_SETTING")
    monkeypatch.delenv("SOME_SETTING")
    with pytest.raises(RuntimeError, match="SOME_SETTING is not set in .env"):
        b.require_env("SOME_SETTING")
