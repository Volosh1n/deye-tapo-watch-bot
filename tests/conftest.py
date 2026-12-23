"""Shared fixtures. No test may reach past the fake home network of home.py.

A Python audit hook watches every test from below any substitution: it stops and records any real network
access (connections, packets, DNS), any other program, reading the project's real .env / state.json / logs
or anything else in the home folder outside Python itself, and any writing outside the test's temporary
folder. A stopped attempt fails the test, even if the bot caught the error.
"""
import os
import sys
import time
import tomllib
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import deye_tapo_watch_bot  # noqa: E402
from home import CONFIG, ENV, Home  # noqa: E402

START = 1_800_000_000.0
ENGLISH = tomllib.loads((ROOT / "locales" / "en.toml").read_text(encoding="utf-8"))


# --- the watch on the outside world -------------------------------------------------------------

class OutsideWorld(PermissionError):
    """Raised where a test reaches past the fake home network."""


NETWORK = {"socket.connect", "socket.sendto", "socket.sendmsg", "socket.bind", "socket.getaddrinfo",
           "socket.gethostbyname", "socket.gethostbyaddr", "socket.getnameinfo", "socket.sethostname",
           "ftplib.connect", "imaplib.open", "nntplib.connect", "poplib.connect", "smtplib.connect",
           "telnetlib.Telnet.open", "webbrowser.open"}
PROGRAMS = ("subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.spawn", "os.fork", "os.forkpty",
            "os.startfile", "pty.spawn")
FILE_CHANGES = {"os.remove", "os.rename", "os.rmdir", "os.mkdir", "os.chmod", "os.chown", "os.chflags",
                "os.lchflags", "os.utime", "os.truncate", "os.symlink", "os.link", "shutil.rmtree",
                "shutil.copyfile", "shutil.copymode", "shutil.copystat", "shutil.copytree", "shutil.move"}
WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
HOME_FOLDER = Path.home().resolve()
PYTHON = {Path(path).resolve() for path in (sys.prefix, sys.base_prefix, sys.exec_prefix)}
PROJECT_CODE = (ROOT / "tests", ROOT / "venv", ROOT / "locales")  # locales: the texts that come with the bot


class Watch:
    """What the running test tried past the fake network, and where it may write."""

    def __init__(self, writable):
        self.attempts, self.writable = [], writable


watch = None


def real_path(path):
    return Path(os.path.realpath(os.fsdecode(path)))


def is_pseudo_file(path):  # e.g. "<unknown>", the file name of generated code
    return path.name.startswith("<") and path.name.endswith(">")


def may_write(path):
    return (any(path.is_relative_to(root) for root in watch.writable) or "__pycache__" in path.parts
            or path == Path("/dev/null") or is_pseudo_file(path))


def may_read(path):
    if path.is_relative_to(ROOT):  # the code, not the real .env, state.json or logs
        return (path.suffix in (".py", ".pyc") or "__pycache__" in path.parts
                or any(path.is_relative_to(folder) for folder in PROJECT_CODE) or is_pseudo_file(path))
    if path.is_relative_to(HOME_FOLDER):
        return any(path.is_relative_to(python) for python in PYTHON) or may_write(path)
    return True  # the system's own files: time zones, certificates


def outside(event, args):
    """What this event would reach outside the fake network, or None."""
    if event in NETWORK or event.startswith(PROGRAMS):
        return f"{event} {args!r:.200}"
    if event in ("os.kill", "os.killpg") and args[0] != os.getpid():
        return f"{event} {args!r}"
    if event == "open":
        path, mode, flags = args
        if not isinstance(path, (str, bytes, os.PathLike)):  # a file descriptor
            return None
        path = real_path(path)
        writes = (isinstance(mode, str) and any(c in mode for c in "wax+")) or bool((flags or 0) & WRITE_FLAGS)
        if not (may_write(path) if writes else may_read(path)):
            return f"{'writing' if writes else 'reading'} {path}"
    elif event in FILE_CHANGES:
        paths = [real_path(arg) for arg in args if isinstance(arg, (str, bytes, os.PathLike))]
        if not all(may_write(path) for path in paths):
            return f"{event} {[str(path) for path in paths]}"
    return None


def audit(event, args):
    current = watch
    if current is None:
        return
    reason = outside(event, args)
    if reason:
        current.attempts.append(reason)
        raise OutsideWorld(f"a test reached past the fake home network: {reason}")


sys.addaudithook(audit)


# --- fixtures -----------------------------------------------------------------------------------

@pytest.fixture(scope="session")
def temporary_folder(tmp_path_factory):
    return real_path(tmp_path_factory.getbasetemp())


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path, temporary_folder):
    """Settings from a test .env and config.toml, a temporary state.json and the watch on the outside world."""
    global watch
    for name in [name for name in os.environ if name.lower().endswith("_proxy")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("no_proxy", "*")  # or urllib would ask macOS for its proxy settings
    monkeypatch.setattr(urllib.request, "_opener", None)  # an opener built in a test is dropped after it
    for name in [*ENV, "TEXTS_FILE"]:  # TEXTS_FILE: English unless a test sets it
        monkeypatch.setenv(name, "")  # so what load_dotenv sets in a test is undone after it too
        monkeypatch.delenv(name)
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)
    env_file = tmp_path / "settings" / ".env"
    env_file.parent.mkdir()
    env_file.write_text("".join(f'{name}="{value}"\n' for name, value in ENV.items()), encoding="utf-8")
    monkeypatch.setattr(deye_tapo_watch_bot, "ENV_FILE", env_file)
    config_file = env_file.with_name("config.toml")
    config_file.write_text(CONFIG, encoding="utf-8")
    monkeypatch.setattr(deye_tapo_watch_bot, "CONFIG_FILE", config_file)
    monkeypatch.setattr(deye_tapo_watch_bot, "config_problem", None)  # set by each check
    monkeypatch.setattr(deye_tapo_watch_bot, "notifications", deye_tapo_watch_bot.DEFAULT_NOTIFICATIONS)  # and this
    monkeypatch.setattr(deye_tapo_watch_bot, "reconnect_voltage", deye_tapo_watch_bot.DEFAULT_RECONNECT_VOLTAGE)  # and this
    # Each check loads the texts anew; these are for the tests that build a message without a check.
    monkeypatch.setattr(deye_tapo_watch_bot, "texts", ENGLISH)
    monkeypatch.setattr(deye_tapo_watch_bot, "texts_problem", None)
    monkeypatch.setattr(deye_tapo_watch_bot, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(deye_tapo_watch_bot, "LOG_FILE", tmp_path / "deye_tapo_watch_bot.log")
    monkeypatch.setattr(deye_tapo_watch_bot, "unsaved_state", None)  # what the service keeps between checks
    clock_synced = tmp_path / "run" / "synchronized"  # the clock is set, unless a test removes it
    clock_synced.parent.mkdir()
    clock_synced.touch()
    monkeypatch.setattr(deye_tapo_watch_bot, "CLOCK_SYNCED", clock_synced)
    old_tz = os.environ.get("TZ")
    os.environ["TZ"] = "Europe/Kyiv"  # local time as on the Pi: the day's summary goes by its midnight
    time.tzset()

    watch = current = Watch([temporary_folder])
    try:
        yield current
    finally:
        watch = None
        if old_tz is None:
            del os.environ["TZ"]
        else:
            os.environ["TZ"] = old_tz
        time.tzset()
    # The bot catches device errors, so an attempt stopped inside it would not fail the test by itself.
    assert not current.attempts, f"the test reached past the fake home network: {current.attempts}"


@pytest.fixture
def outside_world(isolated):
    """The watch: .attempts lists what was stopped; a test that expects them clears the list."""
    return isolated


@pytest.fixture
def home(monkeypatch):
    """The fake home network with the logger and both plugs at their IPs from .env, and Telegram."""
    return Home().install(monkeypatch).furnish()


@pytest.fixture
def clock(monkeypatch):
    """time.time() under the test's control: set clock.now or call clock.advance(seconds). The log takes its
    times from time.time_ns(), so that one follows too."""

    class Clock:
        now = START

        def advance(self, seconds):
            self.now += seconds

    fake = Clock()
    monkeypatch.setattr(deye_tapo_watch_bot.time, "time", lambda: fake.now)
    monkeypatch.setattr(deye_tapo_watch_bot.time, "time_ns", lambda: round(fake.now * 1e9))
    return fake
