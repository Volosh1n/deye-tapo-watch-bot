# Development

What the bot does: [README.md](README.md).
Installing and running it: [SETUP.md](SETUP.md).

## Tests and checks

### Running them

```bash
./venv/bin/pip install -r requirements-dev.txt
./venv/bin/python -m pytest tests -n 4   # in 4 processes (pytest-xdist), ~8 s; without -n ~13 s
```

GitHub Actions runs them too, on every push and pull request (`.github/workflows/tests.yml`): the tests on
Python 3.11 and 3.13, and `tests/mutants.py` (see [below](#coverage-and-deliberate-breakages)) at the same time.

### The fake home network

The tests run the real code of the bot and the libraries (`pysolarmanv5`, `python-kasa`, `urllib`) on a fake home
network, `tests/home.py`. Only the last step, the network itself, is replaced: a TCP connection gets one end of
a socket pair, and a device of that network answers on the other end:

- the Deye logger, with Solarman V5 frames carrying Modbus registers;
- the plugs: to python-kasa's UDP discovery the way the real P100s answered (the answer was recorded from them),
  and to requests like a P100. The encrypted KLAP channel is replaced by a channel that passes requests to the plug
  as JSON, so the encryption itself isn't tested;
- Telegram, as the Bot API over HTTP, without TLS.

The clock is replaced. Waits that only set the pace are shortened: the pauses between python-kasa discovery packets
and the wake-up of pysolarmanv5's reader thread (every 0.5 s). The Deye logger answers not instantly but after 2 ms
(`LOGGER_LATENCY`): pysolarmanv5 first sends the request and only then starts waiting for the answer, and on a busy
computer an instant answer sometimes slipped in between, got lost, and the test failed after a 10 s wait.
The tests take their settings from their own `.env` and `config.toml` in a temporary folder, read by the real
`load_dotenv` and `tomllib`. The messages are those of `locales/en.toml`, checked word for word; a test of another
language writes its own texts file.

### The languages

`tests/test_locales.py` checks every file in `locales/` against `en.toml`, in a step of its own in GitHub Actions: the
same texts in the same order, with the same `{fields}`, signs (🔌, ⚠️…) and number of lines, none empty and none left in
English. A new text goes into every file at once, or the check fails and names what is missing where.

### Nothing reaches outside

The tests don't reach outside. A Python audit hook in `tests/conftest.py` watches each test below any replacement.
It stops the attempt and fails the test on any reach outside:

- a network call (a connection, a packet, DNS);
- starting a program;
- reading the real `.env`, `config.toml`, `state.json`, logs or anything in the home folder but Python itself and
  the bot's code and `locales/`;
- writing outside the test's temporary folder.

The test fails even if the bot caught the error. `tests/test_isolation.py` checks with real attempts what exactly
is stopped. The bot itself needs neither the tests nor `pytest`.
The live behaviour of the devices (the real Deye registers, Tapo encryption, the real network) isn't covered by
the tests; it is checked live. Nor is `install.sh`, as the tests start no programs: it is checked on a real
computer; `./install.sh --print` shows the service and the log rotation it would put into `/etc`.

### Only reads, and one optional command

`tests/test_read_only.py` checks that the bot only reads Deye, and that all it can change of a plug is to turn it off,
which is optional: without `on_battery = "turn_off"` in `config.toml` it only reads the plugs too.
The devices of the fake network record everything that reached them: bytes to the Deye logger, requests and UDP packets
to the plugs. Only reads are let through, and that "off" from the one place in the code that gives it;
`tests/test_turn_off.py` checks when it does. The list of plug requests was recorded from the real P100s (firmware 1.4.6). The tests are tied to
`pysolarmanv5` 3.0.6 and `python-kasa` 0.12.0; after an upgrade of either library they fail on the version check,
and the guard has to be re-checked.

### How much to check

How much to check depends on what changed:

- message texts, the docs: the tests;
- logic: also coverage and deliberate breakages:

```bash
./venv/bin/python -m coverage run -m pytest tests -q && ./venv/bin/python -m coverage report
./venv/bin/python tests/mutants.py            # all breakages, ~3 min
./venv/bin/python tests/mutants.py reminder   # only those with this word in the name
```

### Coverage and deliberate breakages

One line is uncovered: the `run()` call when the file is run.

Coverage shows only that a line ran in some test, not that a test would notice if the line were wrong. That is what
`tests/mutants.py` checks (mutation testing, as it is usually called): it breaks the bot one rule at a time in a
copy of the project and expects the tests to fail on each breakage. A breakage the tests miss is a rule no test
checks: a test is missing, or one checks too little. For example, "a broken file said every minute" drops the
condition that the message about a broken `config.toml` comes once per problem, and a test must then see it come
again the next minute. The first breakages are of the guards themselves, "Deye written to" and "a plug switched on":
the tests must catch a bot that writes, too.

The list is `MUTANTS`: what breaks, the text in `deye_tapo_watch_bot.py` and what it is changed to. A breakage whose
text is no longer in the code is an error: after a code change, update its text. A new rule means a new breakage.
