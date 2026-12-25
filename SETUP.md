# Setup

What the bot does: [README.md](README.md).
Changing the code: [DEVELOPMENT.md](DEVELOPMENT.md).

## Installing

On a Linux computer with systemd, git and Python 3.11+ (required by `python-kasa`), as the user the bot is to run as
(not root: the script asks for sudo where it needs it):

```bash
git clone https://github.com/Volosh1n/deye-tapo-watch-bot.git deye_tapo_watch_bot
cd deye_tapo_watch_bot
./install.sh
```

The first run makes `.env` from `.env.example`, readable by you only, and stops: fill in the settings and secrets
there, and if you use Tapo plugs (they are optional) make `config.toml` (copy `config.example.toml`, see below;
without it the bot watches the station only). The next run:

- puts the libraries of `requirements.txt` into `venv/`;
- puts the service `deye_tapo_watch_bot` into `/etc/systemd/system/` (from `deye_tapo_watch_bot.service`, for this
  folder and user), so that it starts with the computer, and the weekly rotation of its log into
  `/etc/logrotate.d/` (from `logrotate.conf`, see [Logs](#logs));
- restarts the service and shows its first check from the log; a problem in it (say, a setting missing in `.env`)
  is said.

An update of the bot:

```bash
git pull
./install.sh
```

`install.sh` changes only what has changed (new libraries, if any; the service) and restarts the service; run it
after a move of the folder too. The folder's path may have only Latin letters, digits and `. _ - /`.
`./install.sh --print` only shows the two files it would put into `/etc`.

Without the service, by hand:

```bash
./venv/bin/python deye_tapo_watch_bot.py            # one check
./venv/bin/python deye_tapo_watch_bot.py --serve    # a check at the start of every minute, until stopped
```

## Settings: .env and config.toml

The settings are in two files next to `deye_tapo_watch_bot.py`. Both are in `.gitignore`, so git never shows or
changes them, and an update of the bot leaves them as they are.

- `.env`, required: the secrets and the accounts. The serial number of the Deye logger, the Tapo account (only
  with plugs), the Telegram bot's token and the chats it writes to, and, optionally, the language of the messages
  (`TEXTS_FILE`). The first `./install.sh` makes it from `.env.example`, readable by you only: keep it so, it
  holds a password and the token. A change takes effect after `sudo systemctl restart deye_tapo_watch_bot`.
- `config.toml`, optional: the Tapo plugs to watch, any number, each with its name in the Tapo app and in the
  messages ([below](#the-plugs-configtoml)), and how the messages come: with a sound or not, the quiet hours
  ([below](#sound-and-quiet-hours-configtoml)). No secrets in it. Make it by copying `config.example.toml`; without
  it the bot watches the station only. A change takes effect at the next check, no restart needed.

Why two files: `.env` holds single values (`KEY=value`), while the plugs are a list with several settings for each
plug, which `.env` can't express. And with the secrets in a file of their own, `config.toml` can be shown to anyone.

## The plugs: config.toml

The plugs are optional. `config.toml` lists the Tapo plugs whose appliances must not stay on while the home runs on
the battery: any number of them, or none. With none (or without the file) the bot watches the station only, and
`.env` needs no Tapo account. The file is read at every check, so a change needs no restart. What the bot does with
a broken one: [README.md](README.md#the-plugs).

Each plug is a `[[plugs]]` table:

| Key | Required | What |
|---|---|---|
| `key` | yes | A short name for `state.json` and the log: lowercase Latin letters, digits and `_`, from a letter on (`water_heater`). Not `power`, `battery`, `day`, `deye`, `config`, `notifications`, `grid` or `texts`: those are the bot's own. |
| `tapo_name` | yes | The plug's name in the Tapo app, exactly: the same capitals and spaces, and no look-alike letters (a Cyrillic «а» is not a Latin "a"). |
| `name` | yes | How the messages call the appliance: "*The water heater* is on". |
| `name_to_turn_off` | no | The form after "turn off", where the language changes the word: "вимкни *сушарку*". By default, `name`. |
| `is_on` | no | The word for "is on" that agrees with `name`: "сушарка *увімкнена*". By default, `is_on` of the [texts](#the-language-of-the-messages). |
| `on_battery` | no | What the bot does about the plug while the home runs on the battery: `"notify"`, only say that it is on (by default), or `"turn_off"`, turn it off and say so. |

Two plugs can't share a `key` or a `tapo_name`. With several plugs on at once the messages name them together and
say "are on" in their own words, so `is_on` is only for one plug alone.

With `on_battery = "turn_off"` the bot turns the plug off as soon as it finds the home on the battery. It never turns
one on: after the power is back that is up to you. If you turn the plug on again during the outage, it stays on, and
the bot only reminds you. More: [README.md](README.md#turning-the-plugs-off).

In English the words don't change, so `name` is enough:

```toml
[[plugs]]
key = "water_heater"
tapo_name = "Water heater"
name = "the water heater"           # The water heater is on — turn off the water heater!
on_battery = "turn_off"             # Turned off the water heater

[[plugs]]
key = "washer"
tapo_name = "Washing machine"
name = "the washing machine"
```

In Ukrainian (with Ukrainian [texts](#the-language-of-the-messages)) a name changes after "вимкни" and "увімкнений"
changes with it, so give the forms:

```toml
[[plugs]]
key = "boiler"
tapo_name = "Бойлер"
name = "бойлер"
is_on = "увімкнений"                 # бойлер увімкнений — вимкни бойлер

[[plugs]]
key = "dryer"
tapo_name = "Сушарка"
name = "сушарка"
name_to_turn_off = "сушарку"
is_on = "увімкнена"                  # сушарка увімкнена — вимкни сушарку

[[plugs]]
key = "washer"
tapo_name = "Пральна машина"
name = "пральна машина"
name_to_turn_off = "пральну машину"
is_on = "увімкнена"                  # пральна машина увімкнена — вимкни пральну машину
```

## Sound and quiet hours: config.toml

Optional too. Without `[notifications]` in `config.toml` the messages come at their default levels and there are no
quiet hours: the levels, the kinds of messages and their defaults are in
[README.md](README.md#sound-and-quiet-hours). In `[notifications.levels]` give only what you change:

```toml
[notifications]
quiet_hours = { from = "01:00", to = "09:00" }   # "HH:MM", the Pi's local time; 23:00–07:00 works too

[notifications.levels]
day_summary = "off"         # no summary at midnight
battery_low = "critical"    # the battery running down rings at night too
```

The file is read at every check, so a change needs no restart. A mistake in this section doesn't stop the plugs:
the bot says what is wrong, and until it is fixed the messages come as by default, without quiet hours.

## The grid voltage: config.toml

Optional too. The messages mark a grid voltage outside the range the station takes the grid back in after it left
it, and when the light comes back while the station is still on the battery, the bot promises the station takes the
grid in a minute or two only at a voltage in that range. Without `[grid]` it is 186–253 V. For your station's own,
look on its screen: the System Setup button of the main screen → Grid Setting, then the down arrow to the page Grid
Set2 ("Grid Setting/Connect"), the block "Reconnect after trip", Low voltage and High voltage:

```toml
[grid]
reconnect_voltage = { low = 186.0, high = 253.0 }   # volts, as on that page
```

Only these two are needed: the other voltages there ("Normal connect", and those of the next pages) are not read.
If you change them on the station, change them here too. A mistake in this section doesn't stop the plugs: the bot
says what is wrong, and until it is fixed the range is 186–253 V.

## The language of the messages

The messages are in English, from `locales/en.toml`. Ukrainian comes with the bot too; to have it, add to `.env`:

```bash
TEXTS_FILE=locales/uk.toml
```

For texts of your own, in other words or another language, copy one of these files, change its texts and set the
path to the copy in `.env` (a relative path is counted from the bot's folder):

```bash
mkdir -p private && cp locales/en.toml private/my_texts.toml   # then edit private/my_texts.toml
echo 'TEXTS_FILE=private/my_texts.toml' >> .env
```

`private/` is in `.gitignore`: git leaves your texts alone, and an update of the bot doesn't touch them.
Editing `locales/en.toml` itself works too, but it is what everything falls back to, so a mistake there fails
every check, and an update of the bot brings its own `en.toml` (git won't update over your changes until you put
them aside).

Keep each `{field}` of a text, and add none: the bot fills them in. The file is read at every check, so an edit
needs no restart. What it lacks or gets wrong (a missing or unknown text, other `{fields}`, broken TOML, no file
at the path) stays English and doesn't stop the bot: it writes a warning to the log at every check and says at
once in Telegram, in English, what is wrong; once per problem, and again if the problem changes or comes back
after a fix. State: `state.json` → `texts`.

## The service

The bot runs as the systemd service `deye_tapo_watch_bot`. The libraries are loaded once: when it ran from cron,
each check spent 10–11 s of the Pi Zero's CPU on that.

```bash
sudo systemctl status deye_tapo_watch_bot
sudo systemctl restart deye_tapo_watch_bot   # after editing .env or deye_tapo_watch_bot.py (config.toml needs none)
```

Stopping (`stop`/`restart`) waits for the current check to finish. If the bot crashed, systemd restarts it
after 10 s. Removing the service:

```bash
sudo systemctl disable --now deye_tapo_watch_bot
sudo rm /etc/systemd/system/deye_tapo_watch_bot.service /etc/logrotate.d/deye_tapo_watch_bot
sudo systemctl daemon-reload
```

## Logs

The log is `deye_tapo_watch_bot.log`. The system's logrotate (run daily; on Debian and Raspberry Pi OS by
`logrotate.timer`) rotates it once a week by `/etc/logrotate.d/deye_tapo_watch_bot` and keeps every compressed copy
(`rotate -1`), so all the readings stay for the history (~10 MB a year). The day's summary reads the copies by their
names, `deye_tapo_watch_bot.log.1.gz`, `.2.gz`, …, next to the log.
